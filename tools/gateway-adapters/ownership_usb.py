"""Offline C3 ownership and per-reader grants. Access files contain secrets."""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time

from terminal_usb import SetupError, check, matches, open_port, unique

C3 = r"c3-bh1750-[0-9a-f]{12}"
HEX32 = r"[0-9a-f]{32}"
HEX64 = r"[0-9a-f]{64}"

def setup_name(device, name_index=0):
    """Derive the board's public label, never a password or authorization."""
    check(matches(device, C3), "Invalid C3 board ID")
    check(type(name_index) is int and 0 <= name_index <= 65535, "Invalid label index")
    seed = device if not name_index else device + "\n" + str(name_index)
    digest = hashlib.sha256(seed.encode("ascii")).digest()
    first, last = digest[0] & 63, digest[4] & 63
    if last == first:
        last = (last + 1) & 63
    def pair(n):
        return "BCDFGHJKMNPRSTWY"[n >> 2] + "AEOU"[n & 3]
    middle = "".join("23456789ABCDEFGHJKLMNPQRSTUVWXYZ"[b & 31] for b in digest[1:4])
    return "FC-" + pair(first) + "-" + middle + "-" + pair(last)


def valid_setup_name(device, name, name_index=0):
    return (matches(device, C3) and type(name_index) is int and 0 <= name_index <= 65535 and
            (name == setup_name(device, name_index) or name_index == 0 and name == "FCS-" + device[-6:]))


def directory():
    env = os.getenv("FCS_DATA")
    if env:
        return Path(env) / "access"
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "FluentControl" / "FcsGateway" / "access"
    return Path.home() / ".fcs" / "access"


def private(path, folder=False):
    check(not path.is_symlink() and (path.is_dir() if folder else path.is_file()), "Expected a private file or directory")
    if os.name != "nt":
        info = path.stat()
        check(info.st_uid == os.getuid() and not info.st_mode & 0o077, "Use private directories (0700) and files (0600)")


def validate(g, target, admin=False):
    keys = {"version","deviceId","ownershipId","readerId","readKey","upload"}
    if admin:
        keys.add("ownerKey")
    check(isinstance(g,dict) and set(g)==keys and type(g["version"]) is int and g["version"]==1 and
          matches(target,C3) and g["deviceId"]==target and matches(g["ownershipId"],HEX32)
          and matches(g["readerId"],HEX32) and matches(g["readKey"],HEX64) and type(g["upload"]) is bool
          and (not admin or (matches(g["ownerKey"],HEX64) and g["ownerKey"]!=g["readKey"])), "Invalid grant")
    return g


def read_file(path, target, admin=True):
    private(path.parent, True)
    private(path)
    check(path.stat().st_size<=1024, "Oversized credential")
    return validate(json.loads(path.read_text("utf-8"),object_pairs_hook=unique), target, admin)


def prepare(path, replace=False):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(path.parent, True)
    check(not path.is_symlink() and (replace or not path.exists()), "Credential exists. Use a new output path or explicitly replace it")
    if path.exists():
        private(path)


def persist(path, g, replace=False):
    prepare(path, replace)
    tmp = path.with_name("."+secrets.token_hex(16)+".tmp")
    with os.fdopen(os.open(tmp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"wb") as f:
        f.write(json.dumps(g,separators=(",",":")).encode())
        f.flush()
        os.fsync(f.fileno())
    try:
        if replace:
            os.replace(tmp,path)
        else:
            os.link(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


def sign(key, msg):
    return hmac.new(bytes.fromhex(key),msg.encode(),hashlib.sha256).hexdigest()


def wire(port, device, cmd, payload="", grant=None):
    request = secrets.token_hex(16)
    if grant is not None:
        c = challenge(port,device)
        check(c["ownershipId"]==grant["ownershipId"],"Different ownership. Refusing to reuse this credential")
        proof = sign(grant["ownerKey"],"\n".join(("USB",device,grant["ownershipId"],c["challenge"],request,cmd,payload)))
        payload = "@"+c["challenge"]+":"+proof+":"+payload
    data=(cmd+" "+request+(" "+payload if payload else "")+"\n").encode()
    check(len(data)<=2240 and port.write(data)==len(data),"Cannot send USB request")
    until=time.monotonic()+12
    buf=bytearray()
    while time.monotonic()<until:
        buf.extend(port.read_until(b"\n",65537-len(buf)))
        check(len(buf)<=65536,"USB reply too large")
        if not buf.endswith(b"\n"):
            continue
        frame=buf.strip()
        buf.clear()
        if not frame.startswith(b"{"):
            continue
        row=json.loads(frame,object_pairs_hook=unique)
        if not isinstance(row,dict) or row.get("requestId")!=request:
            continue
        identity=row.get("deviceId",row.get("sourceId"))
        check(matches(identity,C3) and (device is None or identity==device) and
              row.get("sourceId",identity)==identity, "Wrong C3 or protocol")
        return row
    raise SetupError("No response from ownership-enabled firmware")


def challenge(port, device):
    c=wire(port,device,"CHALLENGE")
    check(matches(c["challenge"],HEX32) and (c["ownershipId"]=="" or matches(c["ownershipId"],HEX32))
          and type(c["clearRequired"]) is bool, "Invalid challenge")
    return c


def call(port,device,operation,args,grant=None):
    payload=json.dumps(dict(operation=operation,arguments=args),ensure_ascii=False,separators=(",",":"),allow_nan=False)
    check(len(payload.encode())<=2048,"USB operation too large")
    r=wire(port,device,"FC",payload,grant)
    check(r.get("protocol")=="fcs-node/2" or (operation=="factory.reset" and r.get("sourceId")==device),"Invalid response")
    return r


def manage(port,device,action,g=None,**kw):
    if action in ("clear","claim"):
        c=challenge(port,device)
        if action=="claim":
            check(not c["ownershipId"] and not c["clearRequired"], "Board already in use. Pair with an existing owner or clear on the physical board")
        kw["challenge"]=c["challenge"]
    reply=call(port,device,"ownership."+action,dict(deviceId=device,**kw),g)
    check(reply.get("ok") is True,"Denied or storage operation failed. Verify owner and check status before retrying")
    return reply["extensions"]["fcs.access"]


def signed_request(link, op, args):
    path=directory()/(link.device+".json")
    g=read_file(path,link.device)
    r=call(link.connection, link.device,op,args,g)
    if r.get("ok") is not True:
        link.rejected(r)
    return r


def open_setup(port, device, grant):
    check(sys.stdout.isatty(), "Open the temporary AP from a private interactive terminal")
    reply=wire(port,device,"FC",'{"operation":"ap.start","arguments":{}}',grant)
    check(reply.get("ok") is True and reply.get("apActive") is True and
          valid_setup_name(device,reply.get("apSsid"),reply.get("nameIndex",0)) and
          matches(reply.get("setupPassword"),r"[0-9a-f]{16}"),
          "Could not open the protected setup network")
    print("Temporary network",reply["apSsid"],"password",reply["setupPassword"])
    print("Visit http://192.168.4.1 on that network. Keep this terminal private.")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port",required=True)
    parser.add_argument("--device")
    parser.add_argument("--access-dir",type=Path,default=directory())
    commands=parser.add_subparsers(dest="action",required=True)
    commands.add_parser("status")
    commands.add_parser("setup",help="Start the temporary AP and display its new password locally")
    commands.add_parser("list")
    for action in ("claim","grant","upload"):
        sub=commands.add_parser(action)
        sub.add_argument("--allow-upload",action="store_true")
        if action=="grant":
            sub.add_argument("--out",required=True,type=Path)
        if action=="claim":
            sub.add_argument("--replace",action="store_true")
    commands.add_parser("revoke").add_argument("--reader",required=True)
    commands.add_parser("clear").add_argument("--confirm-erase",required=True,metavar="EXACT_DEVICE_ID")
    opt=parser.parse_args()
    target=opt.device
    action=opt.action
    check((action=="status" and target is None) or matches(target,C3),"Select the exact physical C3 ID")
    with open_port(opt.port) as port:
        if action=="status":
            c=challenge(port,target)
            print(c["deviceId"],"owned" if c["ownershipId"] else "clear required" if c["clearRequired"] else "unclaimed")
            return
        path=opt.access_dir/(target+".json")
        if action=="clear":
            check(opt.confirm_erase==target,"Confirm the same device ID to erase all user settings")
            cleared=manage(port,target,action,confirm="ERASE "+target)
            check(cleared.get("cleared") is True,"Wipe not confirmed")
            if any(name in cleared for name in ("apSsid","setupPassword","nameIndex")):
                check(valid_setup_name(target,cleared.get("apSsid"),cleared.get("nameIndex",0)) and
                      matches(cleared.get("setupPassword"),r"(?:[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{10}|[0-9a-f]{32})"),
                      "Unexpected setup reply. Recheck the board by USB.")
            print("Board cleared. Wait for reboot and claim by USB. Hotspot credentials are not printed. "
                  "Old Gateway files and cloud records remain separate.")
            return
        g=None if action=="claim" else read_file(path,target)
        if action=="setup":
            return open_setup(port,target,g)
        if action=="list":
            rows=manage(port,target,action,g)["readers"]
            for r in rows:
                check(matches(r["readerId"],HEX32) and type(r["upload"]) is bool,"Invalid reader")
                print(r["readerId"],"upload" if r["upload"] else "local", "owner" if r["readerId"]==g["readerId"] else "")
            return
        if action=="revoke":
            check(matches(opt.reader,HEX32) and opt.reader!=g["readerId"],"Specify a secondary reader")
            check(manage(port,target,action,g,readerId=opt.reader)["revoked"] is True,"Revocation not confirmed")
            print("Reader revoked")
            return
        output=opt.out if action=="grant" else path
        replace=action=="upload" or (action=="claim" and opt.replace)
        prepare(output,replace)
        grant=validate(manage(port,target,action,g,upload=opt.allow_upload),target,action!="grant")
        check(grant["upload"]==opt.allow_upload and (not g or grant["ownershipId"]==g["ownershipId"]),"Grant mismatch")
        persist(output,grant,replace)
        print("Credential saved privately to",output)
        print("ownershipId",grant["ownershipId"],"readerId",grant["readerId"],"upload",grant["upload"])


if __name__=="__main__":
    try:
        main()
    except SetupError as error:
        sys.exit(str(error))
    except (KeyError, OSError, TypeError, ValueError, AttributeError, RecursionError):
        sys.exit("Could not complete request. Verify firmware, private file permissions and status before retrying.")
