"""Bounded, local-first FCS journal. No network, credentials or action messages."""
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import sqlite3

from common import fields
from gateway_mount import identifier, require

UNITS = ("lx", "Cel", "%", "K", "1", "Pa", "ppm", "V", "A", "W", "Hz")
RETENTION = {1: 86400, 60: 30 * 86400}
# The relay applies retention at commit. Avoid sending a nearly expired batch.
MARGIN = 30
RAW_LIMIT = 20000
BUCKET_LIMIT = 50000
SKEW = 3
KEYS = ("deviceId", "sensorId", "signalId")
SCHEMA = """
CREATE TABLE IF NOT EXISTS streams(
 name TEXT PRIMARY KEY, binding TEXT NOT NULL,
 last_ms INTEGER, seq INTEGER, uptime INTEGER, boot TEXT,
 missed INTEGER NOT NULL DEFAULT 0, discarded INTEGER NOT NULL DEFAULT 0,
 ack INTEGER, issue TEXT NOT NULL DEFAULT 'starting', updated INTEGER);
CREATE TABLE IF NOT EXISTS recent(
 name TEXT, ms INTEGER, value REAL NOT NULL, seq INTEGER, uptime INTEGER,
 clock TEXT, boot TEXT, PRIMARY KEY(name,ms)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS buckets(
 name TEXT, period INTEGER, at INTEGER, n INTEGER, low REAL, high REAL,
 total REAL, last REAL, scope TEXT, sealed INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(name,period,at)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS pending_history ON buckets(name,scope,period,at) WHERE scope IS NOT NULL AND sealed<>2;
"""


def selector(stream):
    return {k: identifier(stream[k]) for k in KEYS}


def observed(stream, row, now_ms, elapsed_ms=0):
    require(all(row[k] == stream[k] for k in KEYS) and row["unit"] == stream["unit"])
    require(row["valid"] is True and row["fresh"] is True and row["status"] == "ready")
    age, ttl = row["sampleAgeMilliseconds"], row["maxAgeMilliseconds"]
    require(type(age) is int and type(ttl) is int and 0 <= age <= ttl and age + elapsed_ms <= ttl)
    seq, uptime, value = row["sequence"], row["uptimeMs"], row["value"]
    require(all(type(n) is int and 0 <= n < 2**63 for n in (seq, uptime)))
    if row["valueType"] == "boolean":
        require(type(value) is bool and stream["unit"] == "1")
        value = int(value)
    else:
        require(row["valueType"] in ("number", "integer") and type(value) in (int, float)
                and math.isfinite(value) and abs(value) <= 1e12)
    timestamp = row["receivedAtUtc"]
    require(isinstance(timestamp, str) and len(timestamp) <= 40)
    # System.Text.Json can emit 1–7 fractional digits. Older Python accepts 3 or 6.
    timestamp = re.sub(r"\.(\d{1,7})(?=Z|[+-])", lambda m: "." + m[1][:6].ljust(6, "0"), timestamp)
    stamp = dt.datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    require(stamp.utcoffset() is not None)
    received = round(stamp.timestamp() * 1000)
    require(now_ms - ttl <= received <= now_ms + 1000)
    # Gateways that inherit a source's initial age may receive a sample later
    # than its observation time. Never advance the observation on redelivery.
    source = row.get("observedAtMs")
    quality = row.get("clock", "estimated")
    boot = row.get("sourceBootId")
    if boot is not None:
        require(isinstance(boot, str) and len(boot) == 32 and all(c in "0123456789abcdef" for c in boot))
    require(quality in ("synced", "estimated"))
    if source is None:
        require(quality != "synced")
        source = min(received, now_ms - age)
    require(type(source) is int and now_ms - ttl <= source <= now_ms + 1000)
    return source, seq, uptime, value, quality, boot


def database(directory, *, readonly=False, max_mib=128):
    path = directory / "history.sqlite3"
    for suffix in ("", "-wal", "-shm", "-journal"):
        file = Path(str(path) + suffix)
        require(not file.is_symlink())
        if file.exists():
            require(file.is_file())
            if os.name != "nt":
                require(file.stat().st_uid == os.getuid() and not file.stat().st_mode & 0o077)
    if not readonly and not path.exists():
        path.touch(mode=0o600, exist_ok=False)
    db = sqlite3.connect(path.resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rw"),
                         uri=True, timeout=.3)
    db.row_factory = sqlite3.Row
    if not readonly:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA wal_autocheckpoint=128")
        db.execute("PRAGMA journal_size_limit=2097152")
        size = db.execute("PRAGMA page_size").fetchone()[0]
        db.execute("PRAGMA max_page_count=%d" % (max_mib * 1048576 // size))
        db.executescript(SCHEMA)
    return db


def binding_for(stream):
    identity = [selector(stream), stream["unit"]]
    if "ownershipId" in stream:
        identity.extend([stream["ownershipId"],stream["readerId"]])
    return json.dumps(identity, sort_keys=True)


def register(db, stream):
    name = stream["name"]
    binding = binding_for(stream)
    db.execute("INSERT OR IGNORE INTO streams(name,binding) VALUES (?,?)", (name, binding))
    # Never merge streams if a sensor, unit or board is replaced.
    require(db.execute("SELECT binding FROM streams WHERE name=?", (name,)).fetchone()[0] == binding)


def add(db, stream, observation, scope=None):
    name, period = stream["name"], stream["period"]
    ms, seq, uptime, value, quality, boot = observation
    head = db.execute("SELECT last_ms,seq,uptime,boot FROM streams WHERE name=?", (name,)).fetchone()
    if head["last_ms"] is not None:
        if (seq, uptime, boot) == (head["seq"], head["uptime"], head["boot"]):
            return False
        if ms <= head["last_ms"] or (boot == head["boot"] and seq < head["seq"] and uptime >= head["uptime"]):
            db.execute("UPDATE streams SET missed=missed+1 WHERE name=?", (name,))
            return False
    db.execute("INSERT INTO recent VALUES(?,?,?,?,?,?,?)", (name, ms, value, seq, uptime, quality, boot))
    db.execute("UPDATE streams SET last_ms=?,seq=?,uptime=?,boot=? WHERE name=?", (ms, seq, uptime, boot, name))
    # A late observation can replace an offered/acknowledged aggregate for the
    # same grant. n is the revision. Never migrate local history into a grant.
    at = ms // (period * 1000) * period
    current = db.execute("SELECT sealed,scope FROM buckets WHERE name=? AND period=? AND at=?",
                         (name, period, at)).fetchone()
    if current and (current["sealed"] == 3 or current["scope"] != scope):
        db.execute("UPDATE streams SET missed=missed+1 WHERE name=?", (name,))
        return True
    db.execute("""INSERT INTO buckets VALUES(?,?,?,1,?,?,?,?,?,0)
        ON CONFLICT(name,period,at) DO UPDATE SET n=n+1, low=min(low,excluded.low),
        high=max(high,excluded.high),total=total+excluded.total,last=excluded.last,sealed=0""",
               (name, period, at, value, value, value, value, scope))
    return True


def clip(db, name, now, raw_limit=RAW_LIMIT, bucket_limit=BUCKET_LIMIT):
    # Bound both elapsed time and cardinality, including during long outages.
    db.execute("DELETE FROM recent WHERE name=? AND ms<?", (name, (now - 86400) * 1000))
    db.execute("""DELETE FROM recent WHERE name=? AND ms <=
        (SELECT ms FROM recent WHERE name=? ORDER BY ms DESC LIMIT 1 OFFSET ?)""", (name, name, raw_limit))
    for period, seconds in RETENTION.items():
        cutoff = now - seconds + MARGIN
        row = db.execute("""SELECT at FROM buckets WHERE name=? AND period=?
            ORDER BY at DESC LIMIT 1 OFFSET ?""", (name, period, bucket_limit)).fetchone()
        if row:
            cutoff = max(cutoff, row[0] + 1)
        removed = db.execute("""SELECT count(*) FROM buckets WHERE name=? AND period=?
            AND scope IS NOT NULL AND sealed<>2 AND at<?""", (name, period, cutoff)).fetchone()[0]
        db.execute("DELETE FROM buckets WHERE name=? AND period=? AND at<?", (name, period, cutoff))
        if removed:
            db.execute("UPDATE streams SET discarded=discarded+? WHERE name=?", (removed, name))


def compact(db):
    """Reserve headroom for the next collection cycle. SQLite reuses free pages."""
    def full():
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        free = db.execute("PRAGMA freelist_count").fetchone()[0]
        return (pages - free) * 5 >= db.execute("PRAGMA max_page_count").fetchone()[0] * 4

    if not full():
        return
    names = db.execute("SELECT name FROM streams").fetchall()
    for (name,) in names:
        db.execute("""DELETE FROM recent WHERE name=? AND ms IN (
            SELECT ms FROM recent WHERE name=? ORDER BY ms LIMIT
            (SELECT (count(*)+3)/4 FROM recent WHERE name=?))""", (name, name, name))
    for pending in (False, True):
        if not full():
            return
        predicate = "scope IS NOT NULL AND sealed<>2" if pending else "(scope IS NULL OR sealed=2)"
        for (name,) in names:
            removed = db.execute(f"""DELETE FROM buckets WHERE name=? AND (period,at) IN (
                SELECT period,at FROM buckets WHERE name=? AND {predicate} ORDER BY at LIMIT
                (SELECT (count(*)+3)/4 FROM buckets WHERE name=? AND {predicate}))""",
                (name, name, name)).rowcount
            if pending and removed:
                db.execute("UPDATE streams SET discarded=discarded+? WHERE name=?", (removed, name))


def point(row):
    return dict(at=row["at"], count=row["n"], min=row["low"], max=row["high"],
                avg=max(row["low"], min(row["high"], row["total"] / row["n"])), last=row["last"])


def batch(db, stream, scope, now):
    name, period = stream["name"], stream["period"]
    require(bool(scope))
    # Claim inside a short write transaction. Never hold a lock over HTTPS.
    db.execute("BEGIN IMMEDIATE")
    with db:
        rows = db.execute("""SELECT * FROM buckets WHERE name=? AND period=? AND scope=?
            AND sealed<>2 AND at>=? AND at<=? ORDER BY at LIMIT 60""",
            (name, period, scope, now - RETENTION[period] + MARGIN, now - period - SKEW)).fetchall()
        if not rows:
            return None
        db.executemany("UPDATE buckets SET sealed=1 WHERE name=? AND period=? AND at=?",
                       ((name, period, row["at"]) for row in rows))
    return dict(stream=name, period=period, unit=stream["unit"], points=[point(row) for row in rows])


def acknowledge(db, payload, scope, reply):
    name, period = payload["stream"], payload["period"]
    through = payload["points"][-1]["at"]
    fields(reply, ("ok", "stream", "period", "through"))
    require(reply["ok"] is True and reply["stream"] == name and type(reply["period"]) is int
            and reply["period"] == period and type(reply["through"]) is int and reply["through"] == through)
    with db:
        db.executemany("""UPDATE buckets SET sealed=2 WHERE name=? AND period=? AND at=?
            AND scope=? AND sealed=1 AND n=?""",
            ((name, period, row["at"], scope, row["count"]) for row in payload["points"]))
        db.execute("UPDATE streams SET ack=max(coalesce(ack,0),?) WHERE name=?", (through, name))


def report(db, name=None, period=60, limit=120):
    if name is None:
        return [dict(row) for row in db.execute("""SELECT name,last_ms,missed,discarded,ack,issue,updated,
            (SELECT count(*) FROM buckets b WHERE b.name=s.name AND scope IS NOT NULL AND sealed<>2) pending,
            (SELECT count(*) FROM recent r WHERE r.name=s.name) raw FROM streams s ORDER BY name""")]
    require(type(limit) is int and 1 <= limit <= 20000 and period in (0, 1, 60))
    if not period:
        rows = db.execute("SELECT ms,value,seq,uptime,clock,boot FROM recent WHERE name=? ORDER BY ms DESC LIMIT ?",
                          (name, limit)).fetchall()
        return [dict(r) for r in reversed(rows)]
    rows = db.execute("SELECT * FROM buckets WHERE name=? AND period=? ORDER BY at DESC LIMIT ?",
                      (name, period, limit)).fetchall()
    return [point(r) for r in reversed(rows)]
