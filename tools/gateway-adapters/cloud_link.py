"""Opt-in outbound FCS link. Only locally pinned, user-verified commands may act."""
import argparse
import base64
from collections import deque
import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import time
from urllib.parse import urlsplit
import uuid

from common import fields, load, is_c3, require_access, may_export
from gateway_mount import post, rpc, subscriptions

PERMISSIONS = {"wol.send", "sampling.set"}
PERIODS = ("1000", "5000", "10000", "60000")
COOLDOWN = 30
ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError,
          RecursionError, http.client.HTTPException)


def require(condition):
    if not condition:
        raise ValueError("Invalid FCS link configuration or response")


def canonical_id(value):
    require(isinstance(value, str) and str(uuid.UUID(value, version=4)) == value)
    return value


def origin_host(origin):
    # Require the exact serialized HTTPS origin used by the browser. No userinfo,
    # path, query, fragment, implicit alternate RP, proxy or redirect.
    require(isinstance(origin, str) and origin.isascii() and len(origin) <= 270)
    url = urlsplit(origin)
    host = url.hostname
    require(host and len(host) <= 253 and all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")))
    require(url.port != 0 and origin == "https://" + host + (f":{url.port}" if url.port not in (None, 443) else ""))
    return host


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def decode(value, limit):
    require(isinstance(value, str) and 0 < len(value) <= limit and re.fullmatch("[a-zA-Z0-9_-]+", value))
    data = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    require(b64(data) == value)
    return data


def sha(data):
    return hashlib.sha256(data).digest()


def read_public(value):
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    raw = decode(value, 256)
    try:
        key = serialization.load_der_public_key(raw)
    except UnsupportedAlgorithm as exc:
        raise ValueError("Unsupported owner key") from exc
    require(isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1))
    require(key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) == raw)
    return key


def command_challenge(link_id, owner_id, nonce, action, value, command_id):
    # A second preparation of the same action within a nonce window is a new intent.
    body = "\n".join(("fcs-control/1", link_id, owner_id, nonce, action, value, canonical_id(command_id)))
    return b64(sha(body.encode("utf-8")))


def unique(pairs):
    result = {}
    for k, v in pairs:
        require(k not in result)
        result[k] = v
    return result


def verify(command, key, origin, expected):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    raw = decode(command["clientDataJSON"], 8192)
    client = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    require(isinstance(client, dict) and client["type"] == "webauthn.get" and client["origin"] == origin)
    require(client.get("crossOrigin", False) is False and "topOrigin" not in client)
    require(client["challenge"] == expected)
    auth = decode(command["authenticatorData"], 128)
    # Plain assertion only. UP + UV required, backup state allowed only with eligibility.
    require(len(auth) == 37 and auth[32] in (0x05, 0x0d, 0x1d))
    require(hmac.compare_digest(auth[:32], sha(origin_host(origin).encode("ascii"))))
    try:
        key.verify(decode(command["signature"], 128), auth + sha(raw), ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as exc:
        raise ValueError("Invalid owner signature") from exc


def private_write(path, content):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def private_file(path, *, directory=False):
    require(not path.is_symlink() and (path.is_dir() if directory else path.is_file()))
    if os.name != "nt":
        info = path.stat()
        require(info.st_uid == os.getuid() and not info.st_mode & 0o077)


def pin_access(spec, args):
    if is_c3(spec["deviceId"]):
        spec.update(ownershipId=getattr(args,"ownership_id",None),readerId=getattr(args,"reader_id",None))
    require_access(spec)


def authorize(spec, row, upload):
    if is_c3(spec["deviceId"]):
        require_access(spec)
        require(may_export(spec, row, upload=upload))


def init(directory, origin, device, args=None):
    origin_host(origin)
    validate_device(device)
    secret = secrets.token_hex(32).encode("ascii")
    link_id = str(uuid.uuid4())
    data = dict(id=link_id, origin=origin, deviceId=device, tokenFile="link.token",
                gateway={"pipe": True} if os.name == "nt" else None, telemetry=False, allow=[])
    pin_access(data,args)
    directory.mkdir(mode=0o700)
    private_write(directory / "link.token", secret)
    private_write(directory / "link.json", json.dumps(data, indent=2).encode())
    print(link_id + "." + sha(secret).hex())


def validate_device(device):
    require(isinstance(device, str) and re.fullmatch("[a-zA-Z0-9_-]{1,100}", device)
            and not device.startswith("ext-"))


def validate_owner(owner):
    require(isinstance(owner, str) and re.fullmatch("[1-9][0-9]{0,9}", owner) and int(owner) <= 2147483647)


def desktop(target):
    fields(target, ("mac", "subnet"))
    require(isinstance(target["mac"], str) and re.fullmatch(r"(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}", target["mac"]))
    mac = bytes.fromhex(target["mac"].replace(":", ""))
    require(any(mac) and not mac[0] & 1 and isinstance(target["subnet"], str))
    network = ipaddress.IPv4Network(target["subnet"], strict=True)
    require(network.prefixlen <= 30 and any(network.subnet_of(ipaddress.IPv4Network(cidr))
                                            for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
    return mac, str(network.broadcast_address)


def send_wol(target):
    mac, broadcast = desktop(target)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        require(sock.sendto(b"\xff" * 6 + mac * 16, (broadcast, 9)) == 102)
    return "sent"


def set_sampling(gateway, device, value, entry=None):
    require(os.name == "nt" and gateway == {"pipe": True} and value in PERIODS)
    validate_device(device)
    pins = {}
    if is_c3(device):
        require(entry and entry.get("deviceId") == device)
        sensor = dict(deviceId=device, sensorId="ambient-01", signalId="illuminance")
        row, = subscriptions(gateway, [sensor])
        authorize(entry,row,False)
        require(row.get("controlAllowed") is True)
        require(row["valid"] is True and row["fresh"] is True and row["status"]=="ready")
        pins = dict(expectedOwnershipId=entry["ownershipId"],expectedReaderId=entry["readerId"])
    settings = dict(sensorId="ambient-01", enabled=True, intervalMs=int(value))
    result = rpc(gateway, dict(operation="node.request", deviceId=device, port="AUTO",**pins,
                               command="sampling.set", arguments=settings))
    require(result["protocol"] == "fcs-gateway/1" and result["transport"] == "usb")
    response = result["result"]
    require(response["protocol"] == "fcs-node/2" and response["ok"] is True and response["deviceId"] == device)
    applied, = response["sampling"]
    require(applied["sensorId"] == "ambient-01" and applied["enabled"] is True
            and applied["intervalMs"] == settings["intervalMs"])
    return "applied"


def validate(config):
    fields(config, ("id", "origin", "deviceId", "tokenFile", "gateway", "telemetry", "allow"), ("desktop", "archive", "ownershipId", "readerId"))
    require(type(config.get("archive", False)) is bool)
    canonical_id(config["id"])
    origin_host(config["origin"])
    validate_device(config["deviceId"])
    require_access(config)
    require(config["tokenFile"] == "link.token" and type(config["telemetry"]) is bool)
    allowed = config["allow"]
    require(isinstance(allowed, list) and len(allowed) <= 2 and len(allowed) == len(set(allowed))
            and set(allowed) <= PERMISSIONS)
    if "wol.send" in allowed or "desktop" in config:
        desktop(config["desktop"])
    source = config["gateway"]
    if "sampling.set" in allowed:
        require(os.name == "nt" and source == {"pipe": True})
    if source is None:
        require(not config["telemetry"])
    elif source == {"pipe": True}:
        require(os.name == "nt" and source["pipe"] is True)
    else:
        fields(source, ("url", "tokenFile"))
        require(re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/rpc", source["url"]))
        require(Path(source["tokenFile"]).is_absolute())


class Link:
    def __init__(self, directory):
        private_file(directory, directory=True)
        self.pin = directory / "owner.json"
        private_file(directory / "link.json")
        self.cfg = load(directory / "link.json")
        validate(self.cfg)
        self.id = self.cfg["id"]
        self.origin = self.cfg["origin"]
        self.device = self.cfg["deviceId"]
        token = directory / self.cfg["tokenFile"]
        private_file(token)
        require(token.stat().st_size == 64)
        self.token = token.read_text("ascii")
        require(re.fullmatch("[0-9a-f]{64}", self.token))
        self.context = dict(id=self.id, origin=self.origin, deviceId=self.device, tokenHash=sha(self.token.encode()).hex())
        if is_c3(self.device):
            self.context.update(ownershipId=self.cfg["ownershipId"], readerId=self.cfg["readerId"])
        self.owner = self.key = self.key_hash = self.last_sample = self.last_poll = None
        self.cooldowns = {}
        self.consumed = deque(maxlen=128)
        self.rotate()

    def request(self, op, **kwargs):
        return post(self.origin + "/api/fcs/link", self.token, dict(op=op, id=self.id, **kwargs), timeout=5)

    def pair(self):
        require(not self.pin.exists())
        owner = self.request("pair")
        fields(owner, ("publicKey", "ownerId"))
        validate_owner(owner["ownerId"])
        read_public(owner["publicKey"])
        fingerprint = sha(decode(owner["publicKey"], 256)).hex()
        print("Owner account ID:", owner["ownerId"])
        print("Owner public key SHA-256:", fingerprint)
        check = input("Compare with your trusted account page and enter its full fingerprint to pin: ")
        require(hmac.compare_digest(check.strip().lower(), fingerprint))
        confirmed = self.request("confirm", ownerId=owner["ownerId"], keyHash=fingerprint)
        fields(confirmed, ("ok",))
        require(confirmed["ok"] is True)
        private_write(self.pin, json.dumps(dict(**self.context, **owner)).encode())
        print("Owner public key pinned. No actions enabled by pairing.")

    def activate(self, *, archive=False):
        private_file(self.pin)
        pin = load(self.pin)
        fields(pin, (*self.context.keys(), "publicKey", "ownerId"))
        require(all(pin[k] == v for k, v in self.context.items()))
        validate_owner(pin["ownerId"])
        require(self.cfg.get("archive") is True if archive else self.cfg["telemetry"] or self.cfg["allow"])
        self.key = read_public(pin["publicKey"])
        self.key_hash = sha(decode(pin["publicKey"], 256)).hex()
        self.owner = pin["ownerId"]

    def rotate(self):
        self.nonce = secrets.token_hex(16)
        self.started = (time.monotonic(), time.time())

    @staticmethod
    def recent(started, seconds):
        return (0 <= time.monotonic() - started[0] < seconds and
                0 <= time.time() - started[1] < seconds)

    def live_authority(self):
        if is_c3(self.device):
            require(self.cfg["gateway"] is not None)
            sensor = dict(deviceId=self.device, sensorId="ambient-01", signalId="illuminance")
            row, = subscriptions(self.cfg["gateway"], [sensor])
            authorize(self.cfg,row,False)
            if self.cfg["allow"]:
                require(row.get("controlAllowed") is True)
            require(row["valid"] is True and row["fresh"] is True and row["status"]=="ready")

    def sample(self):
        started = time.monotonic()
        sensor = dict(deviceId=self.device, sensorId="ambient-01", signalId="illuminance")
        row, = subscriptions(self.cfg["gateway"], [sensor])
        authorize(self.cfg,row,True)
        require(all(row[k] == v for k, v in sensor.items()))
        require(row["valid"] is True and row["fresh"] is True and row["status"] == "ready"
                and row["unit"] == "lx" and row["valueType"] == "number")
        value, sequence, uptime = row["value"], row["sequence"], row["uptimeMs"]
        require(type(value) in (float, int) and math.isfinite(value) and 0 <= value <= 200000)
        require(type(sequence) is int and 0 <= sequence < 2**53 and type(uptime) is int and uptime >= 0)
        age = row["sampleAgeMilliseconds"]
        require(type(age) in (float, int) and 0 <= age <= 60000)
        age = math.ceil(age + max(0, time.monotonic() - started) * 1000)
        require(type(row["maxAgeMilliseconds"]) is int and age <= min(row["maxAgeMilliseconds"], 60000))
        if self.last_sample:
            previous, previous_uptime = self.last_sample
            if sequence == previous or (sequence < previous and uptime >= previous_uptime):
                return None
        self.last_sample = (sequence, uptime)
        return dict(value=value, sequence=sequence, ageMs=age)

    def execute(self, command, nonce, started):
        try:
            fields(command, ("id", "action", "value", "nonce", "authenticatorData", "clientDataJSON", "signature"))
            action, value = command["action"], command["value"]
            require(command["nonce"] == nonce and action in self.cfg["allow"])
            require((action == "wol.send" and value == "desktop") or
                    (action == "sampling.set" and value in PERIODS))
            challenge = command_challenge(self.id, self.owner, nonce, action, value, command["id"])
            verify(command, self.key, self.origin, challenge)
            require(self.recent(started, 60) and time.monotonic() >= self.cooldowns.get(action, 0))
        except ERRORS:
            return "rejected"
        self.cooldowns[action] = time.monotonic() + COOLDOWN
        try:
            self.live_authority()
            if action == "wol.send":
                return send_wol(self.cfg["desktop"])
            if is_c3(self.device):
                return set_sampling(self.cfg["gateway"],self.device,value,self.cfg)
            return set_sampling(self.cfg["gateway"], self.device, value)
        except ERRORS:
            return "unknown"  # Never repeat a command if dispatch may have succeeded.

    def poll(self):
        require(self.owner and self.key and self.key_hash)
        try:
            self.live_authority()
            if self.last_poll is not None and not self.recent(self.last_poll, 10):
                self.rotate()
                self.last_poll = None
            body = {}
            if self.cfg["telemetry"] and self.last_poll is not None:
                try:
                    sample = self.sample()
                    if sample:
                        body["sample"] = sample
                except ERRORS:
                    pass  # An unavailable source never contributes cached data to a poll.
            # Ignore an old session after suspend or a slow local IPC request.
            if self.last_poll is not None and not self.recent(self.last_poll, 10):
                self.rotate()
                self.last_poll = None
                body.clear()
            if not self.recent(self.started, 60):
                self.rotate()
            # The relay checks the pinned identity before accepting even one sample.
            response = self.request("poll", nonce=self.nonce, ownerId=self.owner, keyHash=self.key_hash, **body)
            fields(response, ("ownerId", "command"))
            require(response["ownerId"] == self.owner)
            if self.last_poll is not None:
                require(self.recent(self.last_poll, 10))
            self.last_poll = (time.monotonic(), time.time())
            command = response["command"]
            if command is None:
                return
            nonce, started = self.nonce, self.started
            self.rotate()  # Invalidate before parsing, signature verification, dispatch or ACK.
            command_id = canonical_id(command["id"])
            if command_id in self.consumed:
                status = "rejected"
            else:
                self.consumed.append(command_id)
                status = self.execute(command, nonce, started)
            require(self.request("ack", commandId=command_id, status=status)["ok"] is True)
            print("Command result:", status, flush=True)
        except ERRORS:
            self.rotate()
            self.last_poll = None
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("init", "pair", "run"):
        sub = actions.add_parser(name)
        sub.add_argument("directory", type=Path)
        if name == "init":
            sub.add_argument("--origin", required=True)
            sub.add_argument("--device", required=True)
            sub.add_argument("--ownership-id")
            sub.add_argument("--reader-id")
    args = parser.parse_args()
    if args.action == "init":
        init(args.directory, args.origin, args.device, args)
        return
    link = Link(args.directory)
    if args.action == "pair":
        link.pair()
        return
    link.activate()
    delay = 5
    while True:
        started = time.monotonic()
        try:
            link.poll()
            delay = 5
        except ERRORS:
            delay = min(delay * 2, 120)
            print("Link unavailable or response rejected. Session challenge discarded.", file=sys.stderr, flush=True)
        time.sleep(max(0, delay - (time.monotonic() - started)))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except ImportError:
        sys.exit("Install cryptography in the trusted Python environment before pairing or running.")
    except (*ERRORS, EOFError):
        sys.exit("Link operation refused. Check private files, ownership, consent and HTTPS origin.")
