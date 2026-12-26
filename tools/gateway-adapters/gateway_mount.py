"""Opt-in Gateway federation. Fixed read grants, loopback export and independent pull workers."""
import argparse
import concurrent.futures
import hmac
import http.client
import json
import math
import os
import re
import ssl
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from common import Publisher, fields, identity, load, utc

KEY = ("deviceId", "sensorId", "signalId")
SCHEMA = "fcs-mount/1"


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


def post(url, key, body, timeout=3):
    # Do not inherit proxy settings or follow redirects with a bearer token.
    u = urlsplit(url)
    require(u.hostname and not (u.username or u.password or u.fragment or u.query))
    if u.scheme == "https":
        con = http.client.HTTPSConnection(u.hostname, u.port, timeout=timeout, context=ssl.create_default_context())
    else:
        require(u.scheme == "http" and u.hostname == "127.0.0.1" and u.port)
        con = http.client.HTTPConnection("127.0.0.1", u.port, timeout=timeout)
    try:
        con.request("POST", u.path, json.dumps(body, allow_nan=False).encode(),
                    {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        response = con.getresponse()
        require(response.status == 200)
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


class Export:
    def __init__(self, config, own):
        fields(config, ("gateway", "listenPort", "exports"))
        self.own = gateway_id(own)
        self.gateway, self.grants = config["gateway"], {}
        require(1 <= len(config["exports"]) <= 16)
        for grant in config["exports"]:
            fields(grant, ("peer", "tokenFile", "signals"))
            peer, rows = gateway_id(grant["peer"]), grant["signals"]
            require(peer != own and peer not in self.grants and 1 <= len(rows) <= 16)
            seen = set()
            for row in rows:
                fields(row, (*KEY, "alias"))
                for k in KEY:
                    identifier(row[k], 100)
                # No automatic onward grants for virtual or mounted resources.
                require(not row["deviceId"].startswith("ext-") and identifier(row["alias"]) not in seen)
                seen.add(row["alias"])
            token = secret(grant["tokenFile"])
            require(all(token != pair[0] for pair in self.grants.values()))
            if "tokenFile" in self.gateway:
                require(token != secret(self.gateway["tokenFile"]))
            self.grants[peer] = (token, rows)

    def read(self, request, authorization):
        fields(request, ("peer", "source"))
        require(request["source"] == self.own)
        token, rows = self.grants[gateway_id(request["peer"])]
        require(hmac.compare_digest("Bearer " + token, authorization))
        samples = subscriptions(self.gateway, [{k: row[k] for k in KEY} for row in rows])
        return dict(protocol=SCHEMA, gatewayId=self.own,
                    data=[projection(row["alias"], s) for row, s in zip(rows, samples)])


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(4)
        super().setup()

    def log_message(self, *_):
        pass

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
            require(self.path == "/mount" and 0 < n <= 512)
            payload = self.server.grant.read(json.loads(self.rfile.read(n)), self.headers.get("Authorization", ""))
            raw = json.dumps(payload, allow_nan=False).encode()
        except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError, http.client.HTTPException):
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
        fields(cfg["source"], ("url", "tokenFile"))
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

    def poll(self, reachable=True):
        status = "unknown"
        try:
            if reachable:
                started = time.monotonic()
                response = post(self.cfg["source"]["url"], self.token, dict(peer=self.own, source=self.header["gatewayId"]))
                self.consume(response, (time.monotonic() - started) * 1000)
                status = "online"
        except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, OverflowError, RecursionError):
            status = "offline"
        if status != "online":
            self.last.clear()
            for item in self.inputs.values():
                self.publisher.put(item, None)
        self.publisher.flush()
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
            # A destination can expire earlier, never later than the upstream.
            remaining = min(maximum, item["staleMilliseconds"]) - age - transit
            if remaining > 0:
                pending[alias] = ((seq, uptime), value, time.time() - (item["staleMilliseconds"] - remaining) / 1000)
        for alias, (stamp, value, at) in pending.items():
            if stamp is not None and self.last.get(alias) == stamp:
                continue
            self.last[alias] = stamp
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


def validate_grants(config, adapters):
    for src in config["mounts"]:
        grants = [grant for grant in adapters["adapters"] if grant["id"] == src["adapterId"]]
        require(len(grants) == 1 and grants[0]["kind"] == "gateway" and grants[0]["enabled"] is True)
        require(adapters["listenPort"] == src["endpoint"]["port"])
        signals = grants[0]["signals"]
        require(len(src["inputs"]) == len(signals))
        for row in src["inputs"]:
            expected = {k: row[k] for k in (*KEY, "valueType", "unit", "staleMilliseconds")}
            require(expected in signals)


def collect(directory, own, config):
    # Each route has a separate source grant. Parentage controls reachability,
    # never forwards bearer tokens to other gateways or confers permissions.
    validate_grants(config, load(directory / "adapters.json"))
    groups = [[Mount(own, row) for row in layer] for layer in levels(config, own)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        while True:
            status, rows = {own: "online"}, []
            for layer in groups:
                tasks = [pool.submit(m.poll, status[m.header["parentId"]] == "online") for m in layer]
                for task in tasks:
                    record = task.result()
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
    cli.add_argument("mode", choices=("export", "collect"))
    cli.add_argument("directory", type=Path, help="Gateway FCS_DATA directory")
    cli.add_argument("config", type=Path)
    args = cli.parse_args()
    own = gateway_id((args.directory / "gateway.id").read_text().strip())
    config = load(args.config)
    if args.mode == "collect":
        collect(args.directory, own, config)
    else:
        grant = Export(config, own)
        with HTTPServer(("127.0.0.1", config["listenPort"]), Handler) as server:
            server.grant = grant
            server.serve_forever()
