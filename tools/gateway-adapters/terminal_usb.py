"""Local setup and diagnostics for an explicitly selected FCS S3 BOX-3 terminal."""
import argparse
import getpass
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import sys
import time
import warnings

from common import fields, load

MODULES = {
    "display": ("lcd320", "lcd", "out"),
    "touch": ("box-touch", "touch", "in"),
    "microphone": ("box-mic", "adc", "in"),
    "speaker": ("box-speaker", "dac", "out"),
}
SIGNALS = {"illuminance": "lx", "temperature": "Cel", "humidity": "%", "motion": "1", "closed": "1"}
NETWORKS = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
DEVICE = r"s3-[a-f0-9]{12}"
GATEWAY = r"gw-[a-f0-9]{32}"
ALIAS = r"[a-z][a-z0-9-]{0,15}"
WRITE = {"configure", "reset", "mute", "chime", "archive", "unarchive"}
BOOT = r"[a-f0-9]{32}"
MINUTE = 60_000
PAGE_SIZE = 8
HISTORY_RANGES = {"illuminance": (0, 200000), "temperature": (-100, 200), "humidity": (0, 100)}


class SetupError(Exception):
    """Safe to show. No message includes an argument, file contents or board text."""


def check(condition, message="Unexpected terminal response"):
    if not condition:
        raise SetupError(message)


def matches(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value)


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def file_text(path, limit):
    with Path(path).open("rb") as source:
        data = source.read(limit + 1)
    check(len(data) <= limit and b"\0" not in data, "Invalid file encoding or size")
    return data.decode("utf-8").replace("\r\n", "\n").removesuffix("\n")


def io_spec(name):
    driver, port, _ = MODULES[name]
    return {"protocol": "fcs-io/1", "id": name, "driver": driver, "port": port}


def check_rows(rows, local, aliases):
    check(isinstance(rows, list) and len(rows) <= 4, "Maximum four children and four imports")
    devices, bindings = {}, set()
    for row in rows:
        fields(row, ("alias", "signalId") + (("ip", "deviceId", "sensorId", "share", "lan") if local else ()))
        name = row["alias"]
        check(matches(name, ALIAS) and name not in aliases and row["signalId"] in SIGNALS,
              "Invalid or duplicate alias or unsupported signal")
        aliases.add(name)
        if local:
            device = row["deviceId"]
            key = (device, row["sensorId"], row["signalId"])
            check(matches(device, r"c3-[A-Za-z0-9_-]{1,97}") and matches(row["sensorId"], r"[A-Za-z0-9_-]{1,64}")
                  and type(row["share"]) is bool and type(row["lan"]) is bool, "Invalid C3 binding")
            ip = ipaddress.IPv4Address(row["ip"])
            check(str(ip) == row["ip"] and any(ip in network for network in NETWORKS)
                  and 1 <= ip.packed[-1] <= 254 and devices.setdefault(device, ip) == ip
                  and key not in bindings, "Invalid C3 address or duplicate binding")
            bindings.add(key)


def check_private(path, directory=False):
    check(not path.is_symlink() and (path.is_dir() if directory else path.is_file()),
          "Expected a private credential file or directory")
    if os.name != "nt":
        info = path.stat()
        check(info.st_uid == os.getuid() and not info.st_mode & 0o077, "Check credential permissions")


def attach_readers(rows, files):
    expected = {row["deviceId"] for row in rows}
    check(len(files) == len(expected), "Supply one --reader file for each C3")
    readers = {}
    for path in files:
        check_private(path)
        check(path.stat().st_size <= 1024)
        doc = load(path)
        fields(doc, ("version", "deviceId", "ownershipId", "readerId", "readKey", "upload"))
        device = doc.pop("deviceId")
        check(device in expected and device not in readers and type(doc["version"]) is int and
              doc.pop("version") == 1 and matches(doc["readerId"], BOOT) and matches(doc["ownershipId"], BOOT)
              and matches(doc["readKey"], r"[a-f0-9]{64}") and int(doc["readKey"], 16) != 0
              and type(doc["upload"]) is bool, "Invalid, duplicate or unrelated C3 reader grant")
        readers[device] = doc
    for row in rows:
        row["reader"] = readers[row["deviceId"]]
        check(not row["lan"], "Set lan=false. Anonymous HTTP access is disabled")
        check(not row["share"] or row["reader"]["upload"], "C3 reader does not permit sharing")


def manager_path(args, gateway):
    return args.manager_dir / (gateway + ".key")


def new_manager(path):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    check_private(path.parent, directory=True)
    check(not path.exists(), "Manager file exists. Check the board and previous installation before retrying")
    value = secrets.token_hex(32)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "wb") as out:
        out.write(value.encode())
        out.flush()
        os.fsync(out.fileno())
    return value


def configuration(args, gateway, configured):
    cfg = load(args.profile)
    fields(cfg, ("protocol", "ssid", "modules", "children", "parent"))
    check(cfg["protocol"] == "fcs-terminal-config/1" and isinstance(cfg["ssid"], str)
          and 1 <= len(cfg["ssid"].encode()) <= 32, "Check protocol and Wi-Fi SSID")
    if args.module:
        check(len(args.module) <= 4 and all(Path(path).stat().st_size <= 512 for path in args.module),
              "Expected up to four small module manifests")
        cfg["modules"] = [load(path) for path in args.module]
    check(isinstance(cfg["modules"], list) and 1 <= len(cfg["modules"]) <= 4, "Expected 1..4 modules")
    enabled = set()
    for module in cfg["modules"]:
        name = module["id"]
        check(name in MODULES and name not in enabled and module == io_spec(name),
              "Unknown, duplicate or modified fcs-io/1 module")
        enabled.add(name)
    check("display" in enabled and ("microphone" not in enabled or len(enabled) == 4),
          "Display required, microphone requires all four modules")
    aliases = set(MODULES) | {"muted"}
    check_rows(cfg["children"], True, aliases)
    attach_readers(cfg["children"], args.reader)
    parent = cfg["parent"]
    if parent is None:
        check(not args.ca_file and not args.token_file, "Standalone mode takes no parent credentials")
    else:
        fields(parent, ("id", "host", "port", "timeHost", "imports", "voice"))
        check(matches(parent["id"], GATEWAY) and parent["id"] != gateway
              and all(matches(parent[key], r"[A-Za-z0-9.-]{1,127}") for key in ("host", "timeHost"))
              and type(parent["port"]) is int and 1 <= parent["port"] <= 65535
              and type(parent["voice"]) is bool and (not parent["voice"] or len(enabled) == 4),
              "Check parent identity, address and voice requirements")
        check_rows(parent["imports"], False, aliases)
        check(args.ca_file and args.token_file, "Mounted mode requires --ca-file and --token-file")
        ca = file_text(args.ca_file, 3072) + "\n"
        check(64 <= len(ca.encode()) <= 3072 and matches(ca,
              r"-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]+-----END CERTIFICATE-----\n"),
              "Expected one PEM CA certificate without private key")
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=ca)
        token = file_text(args.token_file, 66)
        check(matches(token, r"[a-f0-9]{64}") and int(token, 16) != 0, "Invalid terminal token file")
        parent.update(ca=ca, token=token)
    if args.password_file:
        password = file_text(args.password_file, 65)
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Wi-Fi password: ")
    check(8 <= len(password.encode()) <= 63, "Expected Wi-Fi password of 8..63 bytes")
    cfg["password"] = password
    # The firmware expands "keep" to the full key before checking the stored size.
    cfg["manager"] = "0" * 64
    payload = encode(cfg)
    check(len(payload) <= 7168 and b"\\u0000" not in payload, "Configuration too large or contains a NUL escape")
    cfg["manager"] = "keep" if configured else new_manager(manager_path(args, gateway))
    return cfg


def hostname(host):
    return isinstance(host, str) and len(host) <= 127 and all(
        matches(label, r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?") for label in host.split("."))


def archive_configuration(args, board, status):
    check(args.confirm_upload and matches(args.sensor, ALIAS) and hostname(args.time_host),
          "Select a local alias, time server and confirm upload")
    grant = load(args.grant)
    fields(grant, ("protocol", "origin", "id", "stream", "unit", "period", "token"))
    origin = grant["origin"]
    check(grant["protocol"] == "fcs-archive/1" and matches(origin, r"https://[a-z0-9.-]+\.[a-z]{2,}")
          and hostname(origin[8:]) and matches(grant["id"], r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
          and matches(grant["stream"], r"[a-z][a-z0-9_-]{0,31}")
          and type(grant["period"]) is int and grant["period"] == 60
          and matches(grant["token"], r"[a-f0-9]{64}") and int(grant["token"], 16) != 0,
          "Invalid archive grant")
    sensors = board.request("sensors.list")["sensors"]
    check(isinstance(sensors, list) and status["localCount"] <= len(sensors) <= 8)
    # fcs-s3/1 lists local bindings first. Firmware checks the selection again.
    indices = [i for i, row in enumerate(sensors) if row["id"] == args.sensor]
    check(len(indices) == 1 and indices[0] < status["localCount"], "Choose an existing local C3 alias")
    signals = sensors[indices[0]]["signals"]
    check(isinstance(signals, list) and len(signals) == 1)
    signal = signals[0]
    check(signal["readable"] is True and signal["id"] in SIGNALS
          and SIGNALS[signal["id"]] == signal["unit"] == grant["unit"], "Archive signal unit mismatch")
    return {"sensorId": args.sensor, "timeHost": args.time_host, "grant": grant}


def open_port(port):
    check(matches(port, r"(?i:COM[1-9][0-9]*|/dev/tty(?:ACM|USB)[0-9]+|/dev/cu\.usbmodem[A-Za-z0-9_.-]+)"),
          "Select a local COM, ttyACM, ttyUSB or cu.usbmodem port")
    try:
        import serial
    except ImportError:
        raise SetupError("Install pyserial to use USB diagnostics") from None
    connection = serial.Serial(port=None, baudrate=115200, timeout=.25, write_timeout=3)
    connection.dtr = connection.rts = False
    connection.port = port
    connection.open()
    return connection


def unique(pairs):
    obj = dict(pairs)
    check(len(obj) == len(pairs), "Duplicate JSON key in response")
    return obj


class UsbLink:
    """Correlate FC request IDs and pin the first successful node identity."""
    device_pattern = DEVICE
    reply_limit = 8192

    def rejected(self, reply):
        raise SetupError("Request rejected by terminal")

    def __init__(self, connection, target):
        self.connection = connection
        self.device = target

    def request(self, operation, **arguments):
        request_id = secrets.token_hex(16)
        body = encode({"operation": operation, "arguments": arguments})
        wire = b"FC " + request_id.encode("ascii") + b" " + body + b"\n"
        check(len(wire) <= 8192, "USB frame too large")
        check(self.connection.write(wire) == len(wire), "Incomplete USB write, check status before retrying")
        deadline = time.monotonic() + 4
        frame = bytearray()
        while time.monotonic() < deadline:
            frame.extend(self.connection.read_until(b"\n", self.reply_limit + 1 - len(frame)))
            check(len(frame) <= self.reply_limit, "Oversized USB reply")
            if not frame.endswith(b"\n"):
                continue
            line = frame.strip()
            frame.clear()
            if not line.startswith(b"{"):
                continue  # Ignore ESP-IDF boot diagnostics.
            reply = json.loads(line, object_pairs_hook=unique)
            if reply.get("requestId") != request_id:
                continue
            device = reply.get("deviceId")
            check(reply.get("protocol") == "fcs-node/2" and matches(device, self.device_pattern)
                  and (self.device is None or self.device == device), "Wrong protocol or device ID")
            self.device = device
            if reply.get("ok") is not True:
                self.rejected(reply)
            return reply
        raise SetupError("No matching USB reply, check status before retrying")


def unsigned(value, high=2**32 - 1):
    return type(value) is int and 0 <= value <= high


def history_arguments(args):
    check(matches(args.sensor, ALIAS) and 1 <= args.limit <= PAGE_SIZE,
          "Use a local sensor alias and a page limit from 1 to 8")
    params = {"sensorId": args.sensor, "limit": args.limit}
    if args.before_ms is not None or args.boot_id is not None:
        check(matches(args.boot_id, BOOT) and unsigned(args.before_ms, 2**53 - 1) and args.before_ms % MINUTE == 0,
              "Use bootId and nextBeforeMs from the same previous page")
        params.update(bootId=args.boot_id, beforeMs=args.before_ms)
    return params


def validate_history(page, params):
    # Never interpret USB history as fresh data or print unknown board-supplied fields.
    fields(page, ("protocol", "bootId", "sensorId", "signalId", "unit", "valueType", "timebase",
                  "uptimeMs", "bucketMs", "capacity", "buckets"), ("nextBeforeMs",))
    signal, now, buckets = page["signalId"], page["uptimeMs"], page["buckets"]
    check(page["protocol"] == "fcs-terminal-history/1" and matches(page["bootId"], BOOT)
          and page["bootId"] == params.get("bootId", page["bootId"])
          and page["sensorId"] == params["sensorId"] and signal in SIGNALS and page["unit"] == SIGNALS[signal]
          and page["timebase"] == "uptime_ms" and unsigned(now, 2**53 - 1)
          and page["bucketMs"] == MINUTE and page["capacity"] == 60
          and isinstance(buckets, list) and len(buckets) <= params["limit"])
    boolean = signal in ("motion", "closed")
    check(page["valueType"] == ("boolean" if boolean else "number"))
    before = params.get("beforeMs", now + 1)
    for row in buckets:
        fields(row, ("startMs", "closed", "count", "firstSequence", "lastSequence", "last")
               + (("trueCount",) if boolean else ("min", "max", "avg")))
        start, count = row["startMs"], row["count"]
        check(unsigned(start, now) and start % MINUTE == 0 and start < before
              and now // MINUTE - start // MINUTE < 60 and row["closed"] is (now >= start + MINUTE)
              and unsigned(count) and count > 0 and unsigned(row["firstSequence"]) and unsigned(row["lastSequence"]))
        if boolean:
            check(unsigned(row["trueCount"], count) and type(row["last"]) is bool)
        else:
            low, high = HISTORY_RANGES[signal]
            check(all(type(row[k]) in (int, float) and low <= row[k] <= high
                      for k in ("min", "max", "avg", "last")))
            check(row["min"] <= row["last"] <= row["max"]
                  and row["min"] - 1e-8 <= row["avg"] <= row["max"] + 1e-8)
        before = start
    if "nextBeforeMs" in page:
        check(len(buckets) == params["limit"] and unsigned(page["nextBeforeMs"], now)
              and 0 < page["nextBeforeMs"] == before)


class SignedPort:
    """One operation. The proof covers the USB request ID and exact JSON bytes."""
    def __init__(self, port, key, gateway, challenge):
        self.port = port
        self.key = key
        self.prefix = ("S3\n" + gateway + "\n" + challenge + "\n").encode("ascii")

    def write(self, wire):
        header, request, body = wire.split(b" ", 2)
        proof = hmac.digest(self.key, self.prefix + request + b"\n" + body[:-1], "sha256").hex().encode("ascii")
        packet = b" ".join((header, request, b"@" + proof + b":" + body))
        check(len(packet) <= 8192, "Signed USB frame too large")
        return len(wire) if self.port.write(packet) == len(packet) else 0

    def read_until(self, *args):
        return self.port.read_until(*args)


class Terminal(UsbLink):
    manager = None

    def request(self, operation, **arguments):
        if self.manager is None:
            return super().request(operation, **arguments)
        info = super().request("terminal.info")["extensions"]["fcs.terminal"]
        gateway, key = self.manager
        check(info["gatewayId"] == gateway and info["managerRequired"] is True and
              info["resetRequired"] is False and matches(info["managerChallenge"], BOOT),
              "Terminal changed. Check status and previous owner")
        port = self.connection
        try:
            self.connection = SignedPort(port, key, gateway, info["managerChallenge"])
            return super().request(operation, **arguments)
        finally:
            self.connection = port

    def authorize(self, args, status):
        if args.action in ("reset", "status", "chime", "mute"):
            return
        check(status.get("resetRequired") is False, "Check firmware or USB reset before use")
        if status.get("managerRequired") is False:
            check(args.action == "configure", "Configure the S3 before reading or archiving")
            return
        check(status.get("managerRequired") is True, "Update terminal firmware before use")
        path = manager_path(args, status["gatewayId"])
        check_private(path.parent, directory=True)
        check_private(path)
        key = file_text(path, 65)
        check(matches(key, r"[a-f0-9]{64}") and int(key, 16) != 0, "Invalid manager key")
        self.manager = (status["gatewayId"], bytes.fromhex(key))

    def rejected(self, reply):
        if reply.get("error", {}).get("code") == "boot_changed":
            raise SetupError("Terminal restarted. Read history again without the previous cursor.")
        super().rejected(reply)

    def identify(self, action):
        operations = self.request("operations.list")["operations"]
        needed = {"node.info", "operations.list", "terminal.info"}
        if action == "read":
            needed.add("gateway.snapshot")
        if action == "archive":
            needed.add("sensors.list")
        if action in WRITE or action == "history":
            needed.add("terminal." + action)
        for name in needed:
            items = [item for item in operations if item["id"] == name]
            if name == "terminal.history" and not items:
                raise SetupError("No USB history. Check firmware, local child bindings and historyReady.")
            check(len(items) == 1, "Missing or duplicate USB operation")
            item = items[0]
            write = name.removeprefix("terminal.") in WRITE
            check(item["state"] == "available" and item["scope"] == "device"
                  and item["access"] == ("write" if write else "read")
                  and isinstance(item["transports"], list) and "usb" in item["transports"]
                  and (not name.startswith("terminal.") or item["transports"] == ["usb"]),
                  "USB operation unavailable")
            expected = {"deviceId": "string"} if write else {}
            if name in ("terminal.configure", "terminal.archive"):
                expected["configuration"] = "object"
            if name == "terminal.reset":
                expected["confirm"] = "string"
            if name == "terminal.history":
                expected = {"sensorId": "string", "limit": "integer", "beforeMs": "integer", "bootId": "string"}
            params = item["parameters"]
            check(len(params) == len(expected)
                  and all(p["required"] is (name != "terminal.history" or p["name"] == "sensorId") for p in params)
                  and {p["name"]: p["type"] for p in params} == expected, "Incompatible USB operation")

        node = self.request("node.info")
        check(node["device"]["id"] == self.device
              and node["device"]["model"] == node["hardware"]["model"] == "esp32-s3-box-3"
              and node["hardware"]["revision"] == "box3" and node["software"]["version"] == "fcs-s3/1"
              and node["software"]["nodeApiVersion"] == 2, "Unsupported board or firmware")
        profile = self.request("terminal.info")["extensions"]["fcs.terminal"]
        peer = node["extensions"]["fcs.terminal"]
        check(profile["protocol"] == peer["protocol"] == "fcs-terminal/1"
              and (matches(profile["gatewayId"], GATEWAY) or
                   (profile["storageReady"] is False and profile["gatewayId"] == ""))
              and profile["gatewayId"] == peer["gatewayId"]
              and profile["role"] in ("mounted", "standalone")
              and all(type(profile[k]) is bool for k in ("online", "muted", "storageReady", "wifi"))
              and type(profile["localCount"]) is int and 0 <= profile["localCount"] <= 4)
        check(profile["storageReady"] or action not in ("configure", "reset", "archive", "unarchive"),
              "Terminal storage unavailable")
        modules = {}
        for module in profile["modules"]:
            name = module["id"]
            check(name in MODULES and name not in modules and module["direction"] == MODULES[name][2]
                  and all(module[k] == v for k, v in io_spec(name).items())
                  and type(module["enabled"]) is bool and type(module["ready"]) is bool)
            modules[name] = {"enabled": module["enabled"], "ready": module["ready"]}
        check(len(modules) == len(MODULES))
        status = dict(deviceId=self.device, modules=modules, **{k: profile[k] for k in (
            "gatewayId", "role", "online", "muted", "localCount", "storageReady", "wifi")})
        optional = {
            "resetRequired": lambda value: type(value) is bool,
            "managerRequired": lambda value: type(value) is bool,
            "historyReady": lambda value: type(value) is bool,
            "archiveEnabled": lambda value: type(value) is bool,
            "archiveStatus": lambda value: value in ("disabled", "unavailable", "blocked", "waiting_clock",
                                                       "offline", "sending", "open", "backoff", "ready"),
            "archiveSensor": lambda value: matches(value, ALIAS),
            "archivePending": lambda value: unsigned(value, 180),
            "archiveThrough": lambda value: unsigned(value, 2**53 - 1) and value % 60 == 0,
            "archiveDropped": unsigned, "archiveFailures": unsigned,
            "parentCircuit": lambda value: value in ("disabled", "closed", "backoff", "open", "half_open"),
            "parentFailures": unsigned, "retryInMs": lambda value: unsigned(value, 60_000),
        }
        for key, valid in optional.items():
            if key in profile:
                check(valid(profile[key]))
                status[key] = profile[key]
        return status

    def readings(self):
        data = self.request("gateway.snapshot")["data"]
        check(isinstance(data, list) and len(data) <= 8)
        result = {}
        for row in data:
            name, signal = row["sensorId"], row["signalId"]
            check(matches(name, ALIAS) and name not in result and signal in SIGNALS and row["unit"] == SIGNALS[signal])
            entry = {"signalId": signal, "unit": SIGNALS[signal], "value": None}
            if row["valid"] is True and row["fresh"] is True and row["status"] == "ready":
                age = row["extensions"]["fcs.terminal"]["ageMs"]
                check(type(age) is int and 0 <= age < 5000)
                value = row["value"]
                check(type(value) is bool if row["unit"] == "1" else type(value) in (float, int))
                entry.update(value=value, ageMs=age)
            result[name] = entry
        return result


def run(args):
    if args.device_id is not None or args.action in WRITE:
        check(matches(args.device_id, DEVICE), "Use --device-id s3-<12 lowercase hex digits> from status")
    history = history_arguments(args) if args.action == "history" else None
    connection = open_port(args.port)
    try:
        board = Terminal(connection, args.device_id)
        status = board.identify(args.action)
        board.authorize(args, status)
        if args.action == "status":
            return status
        if args.action == "read":
            return {"deviceId": board.device, "data": board.readings()}
        if args.action == "history":
            check(status.get("historyReady", True), "No history buffer available")
            page = board.request("terminal.history", **history)["extensions"]["fcs.history"]
            validate_history(page, history)
            return {"deviceId": board.device, "history": page}
        arguments = {"deviceId": board.device}
        if args.action == "archive":
            arguments["configuration"] = archive_configuration(args, board, status)
        if args.action == "configure":
            arguments["configuration"] = configuration(args, status["gatewayId"], status["managerRequired"])
        if args.action == "reset":
            arguments["confirm"] = "RESET FCS S3"
        board.request("terminal." + args.action, **arguments)
        return {"deviceId": board.device, "accepted": args.action}
    finally:
        connection.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--port", required=True)
    parser.add_argument("--device-id")
    parser.add_argument("--manager-dir", type=Path, default=Path.home() / ".fcs-s3",
                        help="Private directory for one local key per S3 Gateway identity")
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("status", "read", "mute", "chime"):
        sub.add_parser(action)
    history = sub.add_parser("history", allow_abbrev=False, help="Read minute summaries from the board over USB")
    history.add_argument("sensor", help="Local C3 alias, such as desk")
    history.add_argument("--limit", type=int, default=PAGE_SIZE)
    history.add_argument("--boot-id", help="bootId from the previous page")
    history.add_argument("--before-ms", type=int, help="nextBeforeMs from the previous page")
    archive = sub.add_parser("archive", allow_abbrev=False, help="Enable one local signal for direct HTTPS upload")
    archive.add_argument("sensor", help="Local C3 alias, such as desk")
    archive.add_argument("--grant", required=True, help="Private owner-issued fcs-archive/1 JSON file")
    archive.add_argument("--time-host", required=True, help="NTP server independent of the parent")
    archive.add_argument("--confirm-upload", required=True, action="store_true")
    sub.add_parser("unarchive", allow_abbrev=False, help="Disable direct upload and discard its pending queue")
    sub.add_parser("reset", allow_abbrev=False).add_argument("--confirm-reset", action="store_true", required=True)
    configure = sub.add_parser("configure", allow_abbrev=False)
    configure.add_argument("profile")
    configure.add_argument("--reader", type=Path, action="append", default=[],
                           help="Private reader-only grant, repeat once per distinct C3")
    configure.add_argument("--module", action="append", help="Repeat to replace the whole modules list")
    for name in ("password", "ca", "token"):
        configure.add_argument("--" + name + "-file")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(run(args), indent=2, allow_nan=False))
        return 0
    except SetupError as error:
        print(error, file=sys.stderr)
    except (OSError, AttributeError, ValueError, TypeError, LookupError, RecursionError, EOFError, getpass.GetPassWarning):
        print("Check port, configuration, credentials and terminal status. No automatic retry.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
