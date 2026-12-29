"""Opt-in Gateway federation. Read grants and optional direct-parent control."""
import argparse
import concurrent.futures
import hmac
import http.client
import json
import math
import os
import re
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from common import ACCESS_PINS, Publisher, fields, identity, load, may_export, require_access, utc

KEY = ("deviceId", "sensorId", "signalId")
SCHEMA = "fcs-mount/1"
FAILURES = (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError)


def require(check):
    if not check:
        raise ValueError("Invalid mount policy or response")


def identifier(value, size=64):
    require(isinstance(value, str) and 1 <= len(value) <= size and re.fullmatch("[A-Za-z0-9_-]+", value))
    return value


def gateway_id(value):
    require(isinstance(value, str) and re.fullmatch("gw-[a-f0-9]{32}", value))
    return value


def secret(path):
    key = Path(path).read_text().strip()
    require(re.fullmatch("[A-Fa-f0-9]{64}", key))
    return key


def access_headers(url, path, *, control=False):
    # Scope Access credentials to one exact origin and the selected mount endpoint.
    spec = load(path)
    fields(spec, ("hostname", "clientId", "clientSecret"))
    host = spec["hostname"]
    require(isinstance(host, str) and 1 <= len(host) <= 253
            and re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}", host))
    require(url == "https://" + host + ("/mount/control" if control else "/mount"))
    for field in ("clientId", "clientSecret"):
        require(isinstance(spec[field], str) and re.fullmatch(r"[A-Za-z0-9._~+/=-]{12,512}", spec[field]))
    return {"CF-Access-Client-Id": spec["clientId"], "CF-Access-Client-Secret": spec["clientSecret"]}


class ResponseError(ValueError):
    """Status only. Do not surface remote response bodies or credentials."""
    def __init__(self, response):
        super().__init__("Remote endpoint rejected request")
        self.status = response.status
        value = response.getheader("Retry-After", "")
        self.retry_after = min(int(value), 86400) if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value) else 0


def post(url, key, body, timeout=3, *, access_file=None, control=False):
    # Do not inherit proxy settings or follow redirects with a bearer token.
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    if access_file is not None:
        headers.update(access_headers(url, access_file, control=control))
    u = urlsplit(url)
    require(u.hostname and not (u.username or u.password or u.fragment or u.query))
    if control:
        require(u.path == "/mount/control")
    if u.scheme == "https":
        con = http.client.HTTPSConnection(u.hostname, u.port, timeout=timeout, context=ssl.create_default_context())
    else:
        require(u.scheme == "http" and u.hostname == "127.0.0.1" and u.port)
        con = http.client.HTTPConnection("127.0.0.1", u.port, timeout=timeout)
    try:
        con.request("POST", u.path, json.dumps(body, allow_nan=False).encode(), headers)
        response = con.getresponse()
        if response.status != 200:
            raise ResponseError(response)
        raw = response.read(131073)
        require(len(raw) <= 131072)
        return json.loads(raw)
    finally:
        con.close()


def rpc(gateway, body):
    if gateway == {"pipe": True} and os.name == "nt":
        with open(r"\\.\pipe\FluentControl.FcsGateway.v1", "r+b", buffering=0) as pipe:
            pipe.write(json.dumps(body, allow_nan=False).encode() + b"\n")
            raw = pipe.readline(131073)
            require(len(raw) <= 131072)
            return json.loads(raw)
    fields(gateway, ("url", "tokenFile"))
    require(re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/rpc", gateway["url"]))
    return post(gateway["url"], secret(gateway["tokenFile"]), body)


def subscriptions(gateway, signals):
    unique = {tuple(row[k] for k in KEY): row for row in signals}
    reply = rpc(gateway, dict(operation="subscriptions.read",
                arguments=dict(signals=list(unique.values()), cursor=None, waitMilliseconds=500)))
    require(reply["protocol"] == "fcs-gateway/1" and reply["subscriptionProtocol"] == "fcs-subscription/1")
    rows = reply["samples"]
    require(len(rows) == len(unique))
    keyed = {tuple(item[k] for k in KEY): item for item in rows}
    require(len(keyed) == len(rows))
    return [keyed[tuple(item[k] for k in KEY)] for item in signals]


def scalar(kind, value):
    return ((kind == "number" and type(value) in (int, float) and math.isfinite(value)) or
            (kind == "integer" and type(value) is int and -(2**63) <= value < 2**63) or
            (kind == "boolean" and type(value) is bool) or
            (kind == "string" and type(value) is str and len(value.encode()) <= 1024))


def projection(alias, sample):
    # Never send local device IDs, IP addresses, endpoints or administration state.
    result = dict(alias=alias, valid=False)
    if sample["status"] == "ready" and sample["valid"] is True and sample["fresh"] is True:
        require(scalar(sample["valueType"], sample["value"]))
        for k in ("sequence", "uptimeMs", "value", "unit", "valueType", "sampleAgeMilliseconds", "maxAgeMilliseconds"):
            result[k] = sample[k]
        result["valid"] = True
    return result


def local_credentials(directory):
    files = [directory / "gateway.token", directory / "manager.token"]
    files.extend((directory / "adapter-tokens").glob("*.token"))
    return {secret(path) for path in files if path.is_file()}


class Export:
    def __init__(self, config, own, directory=None):
        fields(config, ("gateway", "listenPort", "exports"))
        self.own = gateway_id(own)
        self.gateway, self.grants = config["gateway"], {}
        reserved = local_credentials(directory) if directory is not None else set()
        require(1 <= len(config["exports"]) <= 16)
        for grant in config["exports"]:
            fields(grant, ("peer", "tokenFile", "signals"), ("control",))
            peer, rows = gateway_id(grant["peer"]), grant["signals"]
            require(peer != own and peer not in self.grants and 1 <= len(rows) <= 16)
            seen = set()
            for row in rows:
                fields(row, (*KEY, "alias"), ACCESS_PINS)
                require_access(row)
                for k in KEY:
                    identifier(row[k], 100)
                # No automatic onward grants for virtual or mounted resources.
                require(not row["deviceId"].startswith("ext-") and identifier(row["alias"]) not in seen)
                seen.add(row["alias"])
            token = secret(grant["tokenFile"])
            require(token not in reserved)
            reserved.add(token)
            if "tokenFile" in self.gateway:
                require(token != secret(self.gateway["tokenFile"]))
            self.grants[peer] = (token, rows, grant["tokenFile"])

        self.control = None
        if any("control" in g for g in config["exports"]):
            from mount_control import Control
            require(directory is not None)
            self.control = Control(directory, self, config["exports"])

    def read(self, request, authorization):
        fields(request, ("peer", "source"))
        require(request["source"] == self.own)
        token, rows, path = self.grants[gateway_id(request["peer"])]
        require(hmac.compare_digest("Bearer " + token, authorization))
        require(secret(path) == token)
        samples = subscriptions(self.gateway, [{k: row[k] for k in KEY} for row in rows])
        require(secret(path) == token)  # A revoked grant must not finish a slow read.
        return dict(protocol=SCHEMA, gatewayId=self.own,
                    data=[projection(row["alias"], s) if may_export(row, s)
                          else dict(alias=row["alias"], valid=False) for row, s in zip(rows, samples)])


class ExportServer(ThreadingHTTPServer):
    # Do not serialize unrelated peers behind a slow socket or start unlimited threads.
    def __init__(self, address, handler):
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(4)
        super().setup()

    def log_message(self, *_):
        pass

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
            grant = self.server.grant
            if self.path == "/mount/control" and grant.control is not None:
                require(0 < n <= 2048)
                handle = grant.control.handle
            else:
                require(self.path == "/mount" and 0 < n <= 512)
                handle = grant.read
            payload = handle(json.loads(self.rfile.read(n)), self.headers.get("Authorization", ""))
            raw = json.dumps(payload, allow_nan=False).encode()
        except FAILURES:
            self.send_error(403)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Mount:
    def __init__(self, own, cfg):
        fields(cfg, ("gatewayId", "parentId", "name", "location", "adapterId", "endpoint", "source", "inputs"))
        self.own, self.cfg = gateway_id(own), cfg
        self.header = {k: cfg[k] for k in ("adapterId", "gatewayId", "parentId", "name", "location")}
        for label, limit in (("name", 64), ("location", 128)):
            value = cfg[label]
            require(isinstance(value, str) and value.isprintable() and len(value.encode("utf-16-le")) <= limit * 2)
        require(cfg["name"].strip())
        fields(cfg["source"], ("url", "tokenFile"), ("accessFile", "controlTokenFile"))
        self.access = {}
        if "accessFile" in cfg["source"]:
            path = cfg["source"]["accessFile"]
            require(isinstance(path, str) and path)
            access_headers(cfg["source"]["url"], path)
            self.access = {"access_file": path}
        require(urlsplit(cfg["source"]["url"]).path == "/mount")
        self.token = secret(cfg["source"]["tokenFile"])
        self.publisher = Publisher(cfg)
        require(self.token != self.publisher.token and 1 <= len(cfg["inputs"]) <= 16)
        self.inputs, self.last = {}, {}
        for row in cfg["inputs"]:
            fields(row, (*KEY, "alias", "unit", "valueType", "staleMilliseconds"))
            identity(row, cfg["adapterId"])
            require(identifier(row["alias"]) not in self.inputs)
            self.inputs[row["alias"]] = row

    def poll(self, reachable=True, cancelled=None):
        status = "unknown"
        try:
            if reachable:
                require(secret(self.cfg["source"]["tokenFile"]) == self.token)
                require(secret(self.cfg["endpoint"]["tokenFile"]) == self.publisher.token)
                started = time.monotonic()
                response = post(self.cfg["source"]["url"], self.token,
                                dict(peer=self.own, source=self.header["gatewayId"]), **self.access)
                require(not cancelled or not cancelled.is_set())
                require(secret(self.cfg["source"]["tokenFile"]) == self.token)
                self.consume(response, (time.monotonic() - started) * 1000)
                status = "online"
        except FAILURES:
            status = "offline"
        if status != "online":
            for item in self.inputs.values():
                self.publisher.put(item, None)
        try:
            if self.publisher.flush() is False and status == "online":
                status = "offline"
        except FAILURES:
            status = "offline" if reachable else "unknown"
        return dict(self.header, status=status)

    def consume(self, response, transit):
        require(response["protocol"] == SCHEMA and response["gatewayId"] == self.header["gatewayId"])
        samples = response["data"]
        require(isinstance(samples, list) and len(samples) == len(self.inputs))
        pending = {}
        for sample in samples:
            alias = sample["alias"]
            item = self.inputs[alias]
            require(alias not in pending and type(sample["valid"]) is bool)
            pending[alias] = (None, None, None)
            if not sample["valid"]:
                continue
            kind, value = sample["valueType"], sample["value"]
            require(kind == item["valueType"] and item["unit"] == sample["unit"] and scalar(kind, value))
            age, maximum = sample["sampleAgeMilliseconds"], sample["maxAgeMilliseconds"]
            require(type(maximum) is int and type(age) is int and 0 <= age <= maximum <= 60000)
            seq, uptime = sample["sequence"], sample["uptimeMs"]
            require(type(seq) is int and type(uptime) is int and seq >= 0 and uptime >= 0)
            # The local adapter has a fixed TTL. Reject a longer one instead of
            # falsifying the receipt time, which also breaks FC's sample-age gate.
            require(item["staleMilliseconds"] <= maximum)
            stamp = (seq, uptime)
            if age + transit < item["staleMilliseconds"]:
                pending[alias] = (stamp, value, time.time() - (age + transit) / 1000)
            else:
                pending[alias] = (stamp, None, None)
        for alias, (stamp, value, at) in pending.items():
            if stamp is not None:
                if self.last.get(alias, (None,))[0] == stamp:
                    # After an outage a repeated counter cannot revive a withdrawn value.
                    if value is not None and self.last[alias][1] == value:
                        continue
                    value = at = None
                self.last[alias] = (stamp, value)
            self.publisher.put(self.inputs[alias], value, at)


def levels(config, own):
    fields(config, ("mounts",))
    require(1 <= len(config["mounts"]) <= 16)
    depths, ids, result = {gateway_id(own): 0}, set(), []
    for row in config["mounts"]:
        gid, parent = gateway_id(row["gatewayId"]), gateway_id(row["parentId"])
        require(parent in depths and gid not in depths and depths[parent] < 4)
        require(identifier(row["adapterId"], 32) not in ids)
        ids.add(row["adapterId"])
        depth = depths[gid] = depths[parent] + 1
        if len(result) < depth:
            result.append([])
        result[depth-1].append(row)
    return result


def granted(src, adapters):
    try:
        grants = [grant for grant in adapters["adapters"] if grant["id"] == src["adapterId"]]
        require(len(grants) == 1 and grants[0]["kind"] == "gateway" and grants[0]["enabled"] is True)
        require(adapters["listenPort"] == src["endpoint"]["port"])
        signals = grants[0]["signals"]
        require(len(src["inputs"]) == len(signals))
        for row in src["inputs"]:
            expected = {k: row[k] for k in (*KEY, "valueType", "unit", "staleMilliseconds")}
            require(expected in signals)
        return True
    except FAILURES:
        return False


def validate_grants(config, adapters):
    require(all(granted(src, adapters) for src in config["mounts"]))


class Route:
    """One in-flight request per source. Slow branches never block another poll."""
    def __init__(self, mount):
        self.mount = mount
        self.status = "unknown"
        self.future = None
        self.control = None
        self.renewal = None
        self.renew_at = 0

    def tick(self, pool, now, reachable, adapters):
        enabled = granted(self.mount.cfg, adapters)
        if (self.control and enabled and reachable and now >= self.renew_at
                and (self.renewal is None or self.renewal.done())):
            self.renewal = pool.submit(self.control.heartbeat)
            self.renew_at = now + 5
        if self.future is not None and self.future.done():
            if not self.cancelled.is_set():
                self.status = self.future.result()["status"]
            self.future = None
        if not reachable or not enabled or (self.future is not None and now >= self.deadline):
            if self.future is not None:
                self.cancelled.set()
            self.status = "offline" if reachable else "unknown"
        if self.future is None:
            self.deadline = now + 5
            self.cancelled = threading.Event()
            self.future = pool.submit(self.mount.poll, reachable and enabled, self.cancelled)
        return dict(self.mount.header, status=self.status)


def routes(directory, own, config):
    mounts = [Mount(own, row) for layer in levels(config, own) for row in layer]
    reserved = local_credentials(directory) | {m.publisher.token for m in mounts}
    for mount in mounts:
        require(mount.token not in reserved)
        reserved.add(mount.token)
    result = [Route(m) for m in mounts]
    for route in result:
        if "controlTokenFile" in route.mount.cfg["source"]:
            from mount_control import Parent
            route.control = Parent(route.mount, reserved)
    return result


def collect(directory, own, config):
    # Each route has a separate source grant. Parentage controls reachability,
    # never forwards bearer tokens to other gateways or confers permissions.
    validate_grants(config, load(directory / "adapters.json"))
    workers = routes(directory, own, config)
    with concurrent.futures.ThreadPoolExecutor(max_workers=16 + sum(r.control is not None for r in workers)) as pool:
        while True:
            try:
                adapters = load(directory / "adapters.json")
            except FAILURES:
                adapters = {}  # Fail closed while local policy is unreadable.
            status, rows = {own: "online"}, []
            now = time.monotonic()
            for route in workers:
                parent = route.mount.header["parentId"]
                record = route.tick(pool, now, status[parent] == "online", adapters)
                status[record["gatewayId"]] = record["status"]
                rows.append(record)
            temp = directory / "mounts-state.tmp"
            temp.write_text(json.dumps(dict(root=own, updatedUtc=utc(), mounts=rows), ensure_ascii=False), encoding="utf-8")
            try:
                os.replace(temp, directory / "mounts-state.json")
            except PermissionError:  # Windows reader may still be releasing its file handle.
                temp.unlink(missing_ok=True)
            time.sleep(1)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("export", "collect", "status", "invoke", "receipt"))
    cli.add_argument("directory", type=Path, help="Gateway FCS_DATA directory")
    cli.add_argument("config", type=Path)
    cli.add_argument("--adapter", help="Direct child adapter ID from collect.json")
    cli.add_argument("--target", help="Exact authorized action alias")
    cli.add_argument("--interval", choices=("1000", "5000", "10000", "60000"), help="Set sampling interval in ms")
    cli.add_argument("--command-id", help="Stable intent ID, required for a receipt")
    args = cli.parse_args()
    own = gateway_id((args.directory / "gateway.id").read_text().strip())
    config = load(args.config)
    if args.mode == "collect":
        collect(args.directory, own, config)
    elif args.mode == "export":
        with ExportServer(("127.0.0.1", config["listenPort"]), Handler) as server:
            server.grant = Export(config, own, args.directory)
            control = server.grant.control
            if control:
                control.start()
            try:
                server.serve_forever()
            finally:
                if control:
                    control.close()
    else:
        if (not args.adapter or (args.mode == "receipt" and not args.command_id)
                or (args.mode == "invoke" and not args.target)):
            cli.error("Specify --adapter, --target for invoke or --command-id for receipt.")
        try:
            validate_grants(config, load(args.directory / "adapters.json"))
            selected, = [r for r in routes(args.directory, own, config) if r.mount.header["adapterId"] == args.adapter]
            require(selected.control is not None)
            response = selected.control.command(args)
        except FAILURES:
            cli.exit(1, "Control unavailable or denied. If a command ID was issued, check its receipt before acting.\n")
        print(json.dumps(response))
        if response.get("status") in ("rejected", "unknown"):
            cli.exit(1)
