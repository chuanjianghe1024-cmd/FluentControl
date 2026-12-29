"""Opt-in S3 terminal link. A separate loopback /mount feeds gateway_mount collect."""
import argparse
import base64
import hmac
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from common import ACCESS_PINS, fields, load, may_export, require_access
import gateway_mount as gm

PROTOCOL = "fcs-terminal/1"
TTL_MS = 5000
LEASE = 15
MODULES = ("display", "touch", "microphone", "speaker")
STATUS = ("muted", *MODULES)
SIGNALS = {
    "illuminance": ("number", "lx", 0, 200000),
    "temperature": ("number", "Cel", -100, 200),
    "humidity": ("number", "%", 0, 100),
    "closed": ("boolean", "1", 0, 1),
    "motion": ("boolean", "1", 0, 1),
}


def check(ok):
    if not ok:
        raise ValueError("Invalid or unauthorized terminal request or policy")


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs))
    return result


def integer(value, low=0, high=4294967295):
    return type(value) is int and low <= value <= high


def validate(row, allowed):
    fields(row, ("alias", "signalId", "unit", "valueType", "sequence", "value", "ageMs"))
    check(allowed.get(row["alias"]) == row["signalId"] and row["signalId"] in SIGNALS)
    kind, unit, low, high = SIGNALS[row["signalId"]]
    check(row["unit"] == unit and row["valueType"] == kind)
    check(gm.scalar(kind, row["value"]) and low <= row["value"] <= high)
    check(integer(row["ageMs"]) and integer(row["sequence"]))


def rows(policy):
    check(isinstance(policy, list) and len(policy) <= 4)
    aliases = {}
    for signal in policy:
        name = signal["alias"]
        check(isinstance(name, str) and re.fullmatch("[a-z][a-z0-9-]{0,15}", name))
        check(name not in aliases and name not in STATUS and signal["signalId"] in SIGNALS)
        aliases[name] = signal["signalId"]
    return aliases


def token(path, reserved):
    value = gm.secret(path)
    check(value == value.lower() and value != "0" * 64 and value not in reserved)
    reserved.add(value)
    return value


class Link:
    """One explicit pair. The terminal cannot choose upstream selectors, hosts or tools."""
    def __init__(self, directory, cfg):
        fields(cfg, ("enabled", "gatewayId", "listen", "tokenFile", "imports", "exports"),
               ("mount", "gateway", "assistFile"))
        check(cfg["enabled"] is True)
        self.cfg = cfg
        self.identity_path = directory / "gateway.id"
        self.parent = gm.gateway_id(self.identity_path.read_text().strip())
        self.child = gm.gateway_id(cfg["gatewayId"])
        check(self.parent != self.child)
        listen = cfg["listen"]
        fields(listen, ("address", "port", "certificateFile", "keyFile"))
        ip = ipaddress.IPv4Address(listen["address"])
        check(ip.is_private and not ip.is_unspecified and not ip.is_multicast)
        check(integer(listen["port"], 1, 65535))
        self.imports, self.exports = rows(cfg["imports"]), rows(cfg["exports"])
        check(not self.imports.keys() & self.exports.keys())
        for item in cfg["imports"]:
            fields(item, ("alias", "signalId"))
        self.selectors = []
        for item in cfg["exports"]:
            fields(item, ("alias", *gm.KEY), ACCESS_PINS)
            require_access(item)
            check(not item["deviceId"].lower().startswith("ext-"))
            self.selectors.append({k: gm.identifier(item[k], 100) for k in gm.KEY})
        reserved = {k.lower() for k in gm.local_credentials(directory)}
        if self.exports or "gateway" in cfg:
            gateway = cfg["gateway"]
            if gateway != {"pipe": True}:
                fields(gateway, ("url", "tokenFile"))
                check(re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/rpc", gateway["url"]))
                reserved.add(gm.secret(gateway["tokenFile"]).lower())
        self.secret = token(cfg["tokenFile"], reserved)
        self.metadata = []
        if "mount" in cfg:
            mount = cfg["mount"]
            fields(mount, ("port", "status", "tokenFile"))
            check(integer(mount["port"], 1, 65535) and mount["port"] != listen["port"])
            self.mount_secret = token(mount["tokenFile"], reserved)
            self.metadata = mount["status"]
            check(isinstance(self.metadata, list) and len(self.metadata) == len(set(self.metadata))
                  and all(key in STATUS for key in self.metadata))
            check(self.imports or self.metadata)
        else:
            check(not self.imports)
        self.assistant = None
        if "assistFile" in cfg:
            from terminal_assist import Assistant
            self.assistant = Assistant(cfg["assistFile"])
        self.lock = threading.Lock()
        self.sync_gate = threading.Lock()
        self.voice_gate = threading.Lock()
        self.reader_gate = threading.Lock()
        self.boot, self.seq, self.last = None, 0, 0
        self.retired = set()
        self.epoch = 0
        self.voice_allowed = self.voice_used = False
        self.samples, self.previous = {}, {}
        self.outgoing = []

    def active(self):
        check(self.identity_path.read_text().strip() == self.parent)
        check(gm.secret(self.cfg["tokenFile"]) == self.secret)

    def authorize(self, header, mount=False):
        self.active()
        expected = self.secret
        if mount:
            expected = self.mount_secret
            check(gm.secret(self.cfg["mount"]["tokenFile"]) == expected)
        check(hmac.compare_digest(header, "Bearer " + expected))

    def upstream(self):
        # The existing Windows pipe reader can stall if its owner hangs. Never
        # queue requests, and discard late answers rather than refreshing them.
        if not self.selectors or not self.reader_gate.acquire(False):
            return []
        result = []

        def read():
            try:
                result.extend(self._project())
            finally:
                self.reader_gate.release()

        worker = threading.Thread(target=read, daemon=True)
        worker.start()
        worker.join(1.25)
        return [] if worker.is_alive() else result

    def _project(self):
        samples = []
        try:
            values = gm.subscriptions(self.cfg["gateway"], self.selectors)
            for signal, value in zip(self.cfg["exports"], values):
                if not may_export(signal, value):
                    continue
                if not (value["status"] == "ready" and value["valid"] is True and value["fresh"] is True):
                    continue
                # The S3 has a fixed TTL. Never lengthen a shorter source lease.
                if not integer(value["maxAgeMilliseconds"], TTL_MS) or value["sampleAgeMilliseconds"] >= TTL_MS:
                    continue
                row = {k: value[k] for k in ("signalId", "unit", "valueType", "sequence", "value")}
                row.update(alias=signal["alias"], ageMs=value["sampleAgeMilliseconds"])
                validate(row, self.exports)
                samples.append(row)
        except gm.FAILURES:
            # Keep a healthy S3 mount usable while the optional upstream is offline.
            return []
        return samples

    def sync(self, body, authorization, received):
        self.authorize(authorization)
        keys = ("protocol", "gatewayId", "parentId", "bootId", "sequence")
        fields(body, (*keys, "muted", "modules", "samples"))
        check(body["protocol"] == PROTOCOL and body["gatewayId"] == self.child and body["parentId"] == self.parent)
        boot, seq = body["bootId"], body["sequence"]
        check(re.fullmatch("[a-f0-9]{32}", boot) and integer(seq, 1))
        modules = body["modules"]
        check(type(body["muted"]) is bool and isinstance(modules, list) and len(modules) <= len(MODULES))
        check(len(set(modules)) == len(modules) and all(m in MODULES for m in modules))
        check(isinstance(body["samples"], list) and len(body["samples"]) <= len(self.imports))
        check(self.sync_gate.acquire(False))
        try:
            with self.lock:
                check(boot not in self.retired)
                if boot == self.boot:
                    check(seq > self.seq)
                else:
                    check(len(self.retired) < 64)
                previous = dict(self.previous) if boot == self.boot else {}
                incoming = {}
                for row in body["samples"]:
                    validate(row, self.imports)
                    name = row["alias"]
                    check(name not in incoming)
                    stamp = row["sequence"]
                    observed = received - row["ageMs"] / 1000
                    # Preserve the original observation stamp even if transport
                    # jitter shortens the remaining lifetime on a repeat sync.
                    uptime = max(0, int(observed * 1000))
                    if name in previous:
                        old_seq, old_value, old_time, old_uptime = previous[name]
                        check(stamp >= old_seq)
                        if stamp == old_seq:
                            check(row["value"] == old_value)
                            observed = min(observed, old_time)
                            uptime = old_uptime
                            if name not in self.samples:
                                observed = float("-inf")  # A withdrawn observation cannot return.
                    previous[name] = (stamp, row["value"], observed, uptime)
                    incoming[name] = (row, observed)
                for key in self.metadata:
                    value = body["muted"] if key == "muted" else key in modules
                    incoming[key] = (dict(alias=key, valueType="boolean", unit="1",
                                          value=value, sequence=seq), received)
                voice = bool(self.assistant is not None and "microphone" in modules and not body["muted"])
                if boot != self.boot and self.boot is not None:
                    self.retired.add(self.boot)
                if not voice or boot != self.boot or received - self.last > LEASE:
                    self.epoch += 1
                self.samples, self.previous = incoming, previous
                self.boot, self.seq, self.last = boot, seq, received
                self.voice_allowed, self.voice_used, self.outgoing = voice, False, []
            samples = self.upstream()
            self.active()
            now = time.monotonic()
            with self.lock:
                self.outgoing = [(r, now - r["ageMs"] / 1000) for r in samples]
            reply = {k: body[k] for k in keys}
            reply.update(samples=samples, voice=voice)
            return reply
        finally:
            self.sync_gate.release()

    @staticmethod
    def age(now, observed):
        return int(max(0, (now - observed) * 1000)) if now - observed < TTL_MS / 1000 else TTL_MS

    def read(self, body, authorization):
        """Called exclusively by the localhost gateway_mount collector."""
        self.authorize(authorization, mount=True)
        fields(body, ("source", "peer"))
        check(body["source"] == self.child and body["peer"] == self.parent)
        result = []
        with self.lock:
            now = time.monotonic()
            check(self.boot is not None and now - self.last < LEASE)
            for name in (*self.imports, *self.metadata):
                row, observed = self.samples.get(name, (None, 0))
                age = self.age(now, observed)
                item = dict(alias=name, valid=False)
                if row is not None and age < TTL_MS:
                    uptime = self.previous[name][3] if name in self.imports else int(observed * 1000)
                    item.update(valid=True, valueType=row["valueType"], unit=row["unit"], value=row["value"],
                                sequence=row["sequence"], uptimeMs=uptime,
                                sampleAgeMilliseconds=age, maxAgeMilliseconds=TTL_MS)
                result.append(item)
        return dict(protocol=gm.SCHEMA, gatewayId=self.child, data=result)

    def voice(self, pcm, authorization, boot, sequence):
        self.authorize(authorization)
        check(6400 <= len(pcm) <= 160000 and len(pcm) % 2 == 0)
        check(self.voice_gate.acquire(False))
        try:
            with self.lock:
                now = time.monotonic()
                check(boot == self.boot and sequence == str(self.seq) and now - self.last < LEASE)
                check(self.voice_allowed and not self.voice_used)
                self.voice_used = True
                epoch = self.epoch
                context = []
                for row, observed in [*self.samples.values(), *self.outgoing]:
                    age = self.age(now, observed)
                    if row["alias"] not in STATUS and age < TTL_MS:
                        context.append(dict(row, ageMs=age))
            response = self.assistant.respond(pcm, context)
            fields(response, ("text", "audio"))
            message = response["text"]
            check(isinstance(message, str) and message.isascii() and message.isprintable() and len(message) <= 64)
            audio = response["audio"]
            check(isinstance(audio, str) and len(audio) <= 256000 and (message or audio))
            check(len(base64.b64decode(audio, validate=True)) % 2 == 0)
            self.active()
            with self.lock:
                check(self.epoch == epoch and time.monotonic() - now < LEASE)
            return response
        finally:
            self.voice_gate.release()


class Server(gm.ExportServer):
    """TLS handshakes belong to a bounded worker, never the accept loop."""
    def __init__(self, address, link, tls):
        self.link, self.tls = link, tls
        if tls is None:
            check(address[0] == "127.0.0.1")
        super().__init__(address, Handler)
        self.slots = threading.BoundedSemaphore(4)

    def finish_request(self, request, client_address):
        request.settimeout(4)
        if not self.tls:
            return super().finish_request(request, client_address)
        with self.tls.wrap_socket(request, server_side=True, do_handshake_on_connect=False) as stream:
            stream.do_handshake()
            super().finish_request(stream, client_address)

    def handle_error(self, request, client_address):
        # No tracebacks containing client input, credentials, audio or provider details.
        pass


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        # Bound total request time as well as the socket's inactivity timeout.
        self.deadline = threading.Timer(6, self.cut_request)
        self.deadline.daemon = True
        self.deadline.start()

    def cut_request(self):
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def finish(self):
        self.deadline.cancel()
        super().finish()

    def log_message(self, *_):
        pass

    def send_error(self, code, *_):
        self.reply(code, b"{}")

    def reply(self, code, raw):
        self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def only(self, name):
        values = self.headers.get_all(name, [])
        check(len(values) == 1)
        return values[0]

    def do_POST(self):
        try:
            start = time.monotonic()
            link, mount = self.server.link, not self.server.tls
            voice = self.path == "/v1/voice"
            check("Transfer-Encoding" not in self.headers and "Content-Encoding" not in self.headers)
            length = self.only("Content-Length")
            check(re.fullmatch("[1-9][0-9]{0,5}", length))
            size = int(length)
            # Drain one bounded request before closing TLS, including rejections.
            check(size <= 160000)
            raw = self.rfile.read(size)
            self.deadline.cancel()
            check(self.path == "/mount" if mount else self.path in ("/v1/sync", "/v1/voice"))
            auth = self.only("Authorization")
            link.authorize(auth, mount)
            check(self.only("Content-Type") == ("application/octet-stream" if voice else "application/json"))
            check(voice or size <= 4096)
            check(len(raw) == size and time.monotonic() - start < 5)
            if voice:
                response = link.voice(raw, auth, self.only("X-FCS-Boot"), self.only("X-FCS-Sequence"))
            else:
                body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
                response = link.read(body, auth) if mount else link.sync(body, auth, start)
            payload = json.dumps(response, allow_nan=False, separators=(",", ":")).encode()
            check(len(payload) <= (265000 if voice else 4096))
        except gm.FAILURES:
            self.send_error(403)
            return
        self.reply(200, payload)


def run(directory, config):
    link = Link(directory, config)
    cfg = config["listen"]
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cfg["certificateFile"], cfg["keyFile"])
    with ExitStack() as stack:
        if "mount" in config:
            local = stack.enter_context(Server(("127.0.0.1", config["mount"]["port"]), link, None))
            threading.Thread(target=local.serve_forever, daemon=True).start()
            stack.callback(local.shutdown)
        server = stack.enter_context(Server((cfg["address"], cfg["port"]), link, tls))
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Gateway data directory")
    parser.add_argument("config", type=Path, help="Private terminal policy file")
    args = parser.parse_args()
    try:
        run(args.directory, load(args.config))
    except gm.FAILURES:
        raise SystemExit("Terminal disabled, invalid policy or unavailable TLS/listener.") from None
