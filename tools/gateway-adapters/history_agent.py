"""Optional local journal and asynchronous archive worker for Windows / Linux FCS Gateway."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import random
import re
import sqlite3
import sys
import threading
import time

import cloud_link
import history_store as store
from common import fields, load
from gateway_mount import FAILURES, ResponseError, require, subscriptions

EVENTS = (*FAILURES, sqlite3.Error, ImportError)
CONFIG = "history.json"


def settings(directory):
    cloud_link.private_file(directory, directory=True)
    cloud_link.private_file(directory / CONFIG)
    data = load(directory / CONFIG)
    fields(data, ("gateway", "streams", "intervalMs", "maxMiB"))
    check_settings(data)
    return data


def check_settings(data):
    gateway = data["gateway"]
    if gateway == {"pipe": True}:
        require(os.name == "nt" and gateway["pipe"] is True)
    else:
        fields(gateway, ("url", "tokenFile"))
        require(re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/rpc", gateway["url"]))
        require(Path(gateway["tokenFile"]).is_absolute())
    require(type(data["intervalMs"]) is int and 200 <= data["intervalMs"] <= 5000)
    require(type(data["maxMiB"]) is int and 16 <= data["maxMiB"] <= 2048)
    require(isinstance(data["streams"], list) and 1 <= len(data["streams"]) <= 16)
    names, keys = set(), set()
    for stream in data["streams"]:
        fields(stream, (*store.KEYS, "name", "unit", "period"), ("cloud","ownershipId","readerId"))
        cloud_link.require_access(stream)
        key = tuple(store.selector(stream).values())
        name = stream["name"]
        require(re.fullmatch("[a-z][a-z0-9_-]{0,31}", name) and name not in names and key not in keys)
        names.add(name)
        keys.add(key)
        require(stream["unit"] in store.UNITS and type(stream["period"]) is int
                and stream["period"] in store.RETENTION)
        if "cloud" in stream:
            target = stream["cloud"]
            fields(target, ("directory", "linkId"))
            require(Path(target["directory"]).is_absolute())
            cloud_link.canonical_id(target["linkId"])
            cloud_link.validate_device(stream["deviceId"])


def initialize(directory, args):
    gateway = (dict(pipe=True) if not args.token_file else
               dict(url=args.url, tokenFile=str(args.token_file.resolve())))
    config = dict(intervalMs=500, maxMiB=128, gateway=gateway,
                  streams=[dict(name="ambient", deviceId=args.device, sensorId="ambient-01",
                                signalId="illuminance", unit="lx", period=60)])
    cloud_link.pin_access(config["streams"][0],args)
    check_settings(config)
    directory.mkdir(mode=0o700)
    cloud_link.private_write(directory / CONFIG, json.dumps(config, indent=2).encode())


@contextmanager
def ownership(directory):
    # Database writers are exclusive across restarts/processes. CLI readers never take this lock.
    path = directory / "history.lock"
    require(not path.is_symlink())
    with path.open("a+b") as f:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Circuit:
    """One synchronous sender owns a circuit. A deadline admits just one probe."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.failures = 0
        self.due = 0
        self.state = "closed"

    def begin(self, now):
        if self.state in ("paused", "half_open") or now < self.due:
            return False
        if self.failures >= 3:
            self.state = "half_open"
        return True

    def fail(self, now, retry_after=0, permanent=False):
        self.failures = min(12, self.failures + 1)
        if permanent:
            self.state = "paused"
            return
        self.state = "open" if self.failures >= 3 else "backoff"
        base = min(240, 2 ** self.failures)
        self.due = now + max(retry_after, random.uniform(base, base * 1.25))


def destination(stream):
    # Pin the exact pairing and owner. A new account must never inherit an old backlog.
    target = stream["cloud"]
    link = cloud_link.Link(Path(target["directory"]))
    require(link.id == target["linkId"] and link.device == stream["deviceId"])
    if cloud_link.is_c3(stream["deviceId"]):
        cloud_link.require_access(stream)
        require(all(stream[k]==link.cfg.get(k) for k in ("ownershipId","readerId")))
    link.activate(archive=True)
    binding = [link.id, link.owner, link.key_hash, link.origin, link.context["tokenHash"]]
    if cloud_link.is_c3(stream["deviceId"]):
        binding.extend((stream["ownershipId"],stream["readerId"]))
    scope = hashlib.sha256(json.dumps(binding).encode()).hexdigest()
    return link, scope


def collect(db, rows, streams, scopes, now_ms, elapsed_ms):
    require(len(rows) == len(streams))
    saved = 0
    with db:
        for stream, row in zip(streams, rows):
            name = stream["name"]
            try:
                cloud_link.authorize(stream,row,False)
                sample = store.observed(stream, row, now_ms, elapsed_ms)
            except FAILURES:
                db.execute("UPDATE streams SET missed=missed+1 WHERE name=?", (name,))
                continue
            scope = scopes.get(name)
            if cloud_link.is_c3(stream["deviceId"]) and row.get("uploadAllowed") is not True:
                scope = None
            saved += store.add(db, stream, sample, scope)
    return saved


class Sender:
    def __init__(self, streams, scopes, directory):
        self.directory = directory
        self.streams = streams
        self.scopes = scopes
        self.gates = {s["name"]: Circuit() for s in streams}
        self.origins = {}
        self.index = 0

    def deliver(self, db, stream, now):
        name = stream["name"]
        scope = self.scopes.get(name)
        if not scope:
            return "local_only"
        gate = self.gates[name]
        if gate.state == "paused":
            return "paused"
        if gate.due > time.monotonic():
            return gate.state
        try:
            # Respect consent removal without waiting for a restart. Re-enabling
            # requires an explicit restart, and never includes local-only data.
            link, current = destination(stream)
            require(current == scope and stream in settings(self.directory)["streams"])
        except EVENTS:
            self.scopes.pop(name, None)
            return "consent_unavailable"
        origin = self.origins.setdefault(link.origin, Circuit())
        if origin.due > time.monotonic():
            return origin.state
        payload = store.batch(db, stream, scope, now)
        if not payload:
            return "caught_up"
        # A retired or disconnected reader must not drain a backlog into a former
        # account merely because the WAN returned. Prove the current local grant.
        if cloud_link.is_c3(stream["deviceId"]):
            try:
                current_cfg = settings(self.directory)
                require(stream in current_cfg["streams"])
                row, = subscriptions(current_cfg["gateway"], [store.selector(stream)])
                cloud_link.authorize(stream,row,True)
                require(row["valid"] is True and row["fresh"] is True and row["status"]=="ready")
            except EVENTS:
                return "waiting_for_authorized_source"
        if not origin.begin(time.monotonic()):
            return origin.state
        try:
            reply = link.request("archive", ownerId=link.owner, keyHash=link.key_hash, **payload)
            store.acknowledge(db, payload, scope, reply)
        except ResponseError as error:
            if error.status == 422:
                # A clock mismatch can resolve without administrative action.
                origin.reset()
                gate.fail(time.monotonic(), retry_after=error.retry_after)
                return gate.state
            if 400 <= error.status < 500 and error.status not in (408, 425, 429):
                # Never hammer an unpaired link, divergent stream or incompatible server.
                origin.reset()
                gate.fail(time.monotonic(), permanent=True)
                return "paused"
            origin.fail(time.monotonic(), retry_after=error.retry_after)
        except EVENTS:
            origin.fail(time.monotonic())
        else:
            origin.reset()
            gate.reset()
        return origin.state

    def step(self, db, now):
        stream = self.streams[self.index]
        self.index = (self.index + 1) % len(self.streams)
        status = self.deliver(db, stream, now)
        with db:
            db.execute("UPDATE streams SET issue=?,updated=? WHERE name=? AND "
                       "(issue<>? OR updated IS NULL OR updated<?)",
                       (status, now, stream["name"], status, now-60))
        return status

    def run(self, stop):
        while not stop.is_set():
            try:
                with closing(store.database(self.directory, max_mib=settings(self.directory)["maxMiB"])) as db:
                    while not stop.is_set():
                        result = self.step(db, int(time.time()))
                        # At most one request in flight. Share recovery bandwidth fairly.
                        stop.wait(1 if result == "closed" else max(.125, 2 / len(self.streams)))
            except EVENTS:
                print("Archive worker paused. Local reads remain independent.", file=sys.stderr, flush=True)
                stop.wait(10)


def prepare(db, streams, scopes, now):
    with db:
        for stream in streams:
            store.register(db, stream)
        # Also expire removed streams. Do not send pending data to another
        # destination or after restarting with consent disabled.
        for (name,) in db.execute("SELECT name FROM streams").fetchall():
            active = next((s for s in streams if s["name"] == name), None)
            period = active["period"] if active else 0
            # Missing keys cannot authorize sending, but a temporarily unavailable
            # credential store must not erase an explicitly enabled queue.
            unknown = bool(active and active.get("cloud") and not scopes.get(name))
            where = """name=? AND scope IS NOT NULL AND
                ((?=0 AND scope IS NOT ?) OR period<>?)"""
            args = (name, int(unknown), scopes.get(name), period)
            revoked = db.execute("SELECT count(*) FROM buckets WHERE sealed<>2 AND " + where,
                                 args).fetchone()[0]
            db.execute("UPDATE buckets SET scope=NULL,sealed=3 WHERE " + where, args)
            state = ("disabled" if not active else "local_only" if not active.get("cloud")
                     else "starting" if scopes.get(name) else "consent_unavailable")
            db.execute("UPDATE streams SET issue=?,updated=?,discarded=discarded+? WHERE name=?",
                       (state, now, revoked, name))
            store.clip(db, name, now)
        store.compact(db)


def run(directory, cfg):
    streams = cfg["streams"]
    selectors = [store.selector(s) for s in streams]
    scopes = {}
    for stream in streams:
        if "cloud" in stream:
            try:
                scopes[stream["name"]] = destination(stream)[1]
            except EVENTS:
                print("No valid archive grant. Retaining stream locally only.", file=sys.stderr, flush=True)
    stop = threading.Event()
    worker = None
    with ownership(directory), closing(store.database(directory, max_mib=cfg["maxMiB"])) as db:
        prepare(db, streams, scopes, int(time.time()))
        if scopes:
            sender = Sender([s for s in streams if s["name"] in scopes], scopes, directory)
            worker = threading.Thread(target=sender.run, args=(stop,), daemon=True)
            worker.start()
        try:
            next_clip = time.monotonic() + 30
            errors = set()
            while True:
                started = time.monotonic()
                try:
                    rows = subscriptions(cfg["gateway"], selectors)
                    collect(db, rows, streams, scopes, time.time_ns() // 1000000,
                            round((time.monotonic()-started)*1000))
                    if "source" in errors or "storage" in errors:
                        print("Local journal resumed.", flush=True)
                    errors.clear()
                except EVENTS as exc:
                    code = "storage" if isinstance(exc, sqlite3.Error) else "source"
                    if code == "storage":
                        next_clip = 0
                    if code not in errors:
                        print("Local journal paused:", code, file=sys.stderr, flush=True)
                    errors.add(code)
                if time.monotonic() >= next_clip:
                    try:
                        with db:
                            for (name,) in db.execute("SELECT name FROM streams").fetchall():
                                store.clip(db, name, int(time.time()))
                            store.compact(db)
                    except sqlite3.Error:
                        errors.add("storage")
                    next_clip = time.monotonic() + 30
                interval = max(cfg["intervalMs"] / 1000, 3 if errors else 0)
                time.sleep(max(0, interval - (time.monotonic()-started)))
        finally:
            stop.set()
            if worker:
                worker.join(6)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("init", "run", "status", "read"):
        p = commands.add_parser(name)
        p.add_argument("directory", type=Path)
        if name == "init":
            p.add_argument("--device", required=True)
            p.add_argument("--ownership-id")
            p.add_argument("--reader-id")
            p.add_argument("--token-file", type=Path, required=os.name != "nt")
            p.add_argument("--url", default="http://127.0.0.1:8767/rpc")
        if name == "read":
            p.add_argument("--stream", required=True)
            p.add_argument("--period", type=int, choices=[0, 1, 60], default=60)
            p.add_argument("--limit", type=int, default=120)
    args = parser.parse_args()
    if args.action == "init":
        return initialize(args.directory, args)
    if args.action == "run":
        return run(args.directory, settings(args.directory))
    cloud_link.private_file(args.directory, directory=True)
    with closing(store.database(args.directory, readonly=True)) as db:
        if args.action=="read":
            configured=[s for s in settings(args.directory)["streams"] if s["name"]==args.stream]
            require(len(configured)==1)
            require(db.execute("SELECT binding FROM streams WHERE name=?", (args.stream,)).fetchone()[0]
                    == store.binding_for(configured[0]))
        rows = store.report(db) if args.action == "status" else store.report(
            db, args.stream, args.period, args.limit)
        print(json.dumps(rows, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except EVENTS:
        sys.exit("History unavailable. Check private directory, settings, free space and exclusive ownership.")
