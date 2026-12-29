"""Local setup and diagnostics for an explicitly selected FCS S3 BOX-3 terminal."""
import argparse
import getpass
import ipaddress
import json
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
WRITE = {"configure", "reset", "mute", "chime"}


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


def configuration(args, gateway):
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
    payload = encode(cfg)
    check(len(payload) <= 7168 and b"\\u0000" not in payload, "Configuration too large or contains a NUL escape")
    return cfg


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


class Terminal(UsbLink):
    def identify(self, action):
        operations = self.request("operations.list")["operations"]
        needed = {"node.info", "operations.list", "terminal.info"}
        if action == "read":
            needed.add("gateway.snapshot")
        if action in WRITE:
            needed.add("terminal." + action)
        for name in needed:
            items = [item for item in operations if item["id"] == name]
            check(len(items) == 1, "Missing or duplicate USB operation")
            item = items[0]
            write = name.removeprefix("terminal.") in WRITE
            check(item["state"] == "available" and item["scope"] == "device"
                  and item["access"] == ("write" if write else "read")
                  and isinstance(item["transports"], list) and "usb" in item["transports"]
                  and (not name.startswith("terminal.") or item["transports"] == ["usb"]),
                  "USB operation unavailable")
            expected = {"deviceId": "string"} if write else {}
            if name == "terminal.configure":
                expected["configuration"] = "object"
            if name == "terminal.reset":
                expected["confirm"] = "string"
            params = item["parameters"]
            check(len(params) == len(expected) and all(p["required"] is True for p in params)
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
        check(profile["storageReady"] or action not in ("configure", "reset"), "Terminal storage unavailable")
        modules = {}
        for module in profile["modules"]:
            name = module["id"]
            check(name in MODULES and name not in modules and module["direction"] == MODULES[name][2]
                  and all(module[k] == v for k, v in io_spec(name).items())
                  and type(module["enabled"]) is bool and type(module["ready"]) is bool)
            modules[name] = {"enabled": module["enabled"], "ready": module["ready"]}
        check(len(modules) == len(MODULES))
        return dict(deviceId=self.device, modules=modules, **{k: profile[k] for k in (
            "gatewayId", "role", "online", "muted", "localCount", "storageReady", "wifi")})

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
    connection = open_port(args.port)
    try:
        board = Terminal(connection, args.device_id)
        status = board.identify(args.action)
        if args.action == "status":
            return status
        if args.action == "read":
            return {"deviceId": board.device, "data": board.readings()}
        arguments = {"deviceId": board.device}
        if args.action == "configure":
            arguments["configuration"] = configuration(args, status["gatewayId"])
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
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("status", "read", "mute", "chime"):
        sub.add_parser(action)
    sub.add_parser("reset", allow_abbrev=False).add_argument("--confirm-reset", action="store_true", required=True)
    configure = sub.add_parser("configure", allow_abbrev=False)
    configure.add_argument("profile")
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
