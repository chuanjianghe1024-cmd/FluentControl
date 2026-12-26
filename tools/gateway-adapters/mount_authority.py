"""Single-writer leases for one child Gateway's authenticated mount exporter."""
import hashlib
import json
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

LEASE_SECONDS = 15
STARTUP_SECONDS = 5
MAX_RECEIPTS = 4096
RETENTION_MS = 24 * 60 * 60 * 1000


def rejected(error):
    return {"status": "rejected", "error": error}


def result_for(status):
    if status in ("expired", "stale_lease"):
        return rejected(status)
    return {"status": status}


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value)


class Authority:
    """All methods serialize, including the single dispatch attempt in execute().

    The caller authenticates each peer and checks its action grant. Never store
    credentials, lease IDs or command payloads in the durable receipt ledger.
    """

    def __init__(self, directory: Path, order: list[str], *, clock=time.monotonic, wall=time.time):
        self._lock = threading.Lock()
        self._clock, self._wall = clock, wall
        self._order = self._validated(order)
        self._seen = {}
        self._primary = self._elect_at = None
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self._db = None
        try:
            db = sqlite3.connect(directory / "mount-authority.sqlite3", timeout=0, check_same_thread=False)
            self._db = db
            # Hold the OS database lock across commits until close(), even when
            # there are no requests. This also fences a second local exporter.
            db.execute("PRAGMA locking_mode=EXCLUSIVE")
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN EXCLUSIVE")
                db.execute("CREATE TABLE IF NOT EXISTS epoch (id INTEGER PRIMARY KEY, term INTEGER NOT NULL)")
                db.execute("INSERT OR IGNORE INTO epoch VALUES (1, 0)")
                db.execute("""CREATE TABLE IF NOT EXISTS receipts (
                    peer TEXT, command TEXT, fingerprint BLOB NOT NULL,
                    recorded INTEGER NOT NULL, status TEXT NOT NULL,
                    PRIMARY KEY (peer, command)) WITHOUT ROWID""")
        except sqlite3.Error as exc:
            self.close()
            raise OSError("Mount authority already in use or storage unavailable") from exc

    @staticmethod
    def _validated(order):
        if (len(order) > 16 or not all(valid_id(peer) for peer in order)
                or len(set(order)) != len(order)):
            raise ValueError("Invalid mount control order")
        return tuple(order)

    def close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None
            self._order = ()
            self._seen.clear()
            self._primary = None

    def _online(self, peer, now):
        return peer in self._seen and now < self._seen[peer] + LEASE_SECONDS

    def is_online(self, peer):
        with self._lock:
            return self._online(peer, self._clock())

    def _elect(self, now):
        if self._primary is not None and self._online(self._primary, now):
            return  # A recovered higher priority peer must not preempt a live primary.
        handoff = self._primary is not None
        self._primary = None
        candidate = next((p for p in self._order if self._online(p, now)), None)
        if candidate is None:
            self._elect_at = None
            return
        if not handoff and candidate != self._order[0]:
            if self._elect_at is None:
                self._elect_at = now + STARTUP_SECONDS
            if now < self._elect_at:
                return
        try:
            with self._db as db:
                db.execute("UPDATE epoch SET term=term+1 WHERE id=1")
                term, = db.execute("SELECT term FROM epoch WHERE id=1").fetchone()
        except sqlite3.Error as exc:
            raise OSError("Cannot persist mount control term") from exc
        self._term, self._lease = term, secrets.token_hex(16)
        self._primary, self._elect_at = candidate, None

    def configure(self, order):
        with self._lock:
            if self._db is None:
                raise OSError("Mount authority closed")
            self._order = self._validated(order)
            self._seen = {p: t for p, t in self._seen.items() if p in self._order}
            self._elect(self._clock())

    def _view(self, peer):
        if peer not in self._order:
            return {"role": "reader"}
        if peer == self._primary:
            return {"role": "primary", "term": self._term, "leaseId": self._lease}
        return {"role": "standby"}

    def status(self, peer):
        with self._lock:
            self._elect(self._clock())
            return self._view(peer)

    def heartbeat(self, peer):
        with self._lock:
            now = self._clock()
            # Resolve missed deadlines before accepting a late renewal.
            self._elect(now)
            if peer in self._order:
                self._seen[peer] = now
                self._elect(now)
            return self._view(peer)

    def _lookup(self, peer, command_id):
        return self._db.execute("SELECT fingerprint, status FROM receipts WHERE peer=? AND command=?",
                                (peer, command_id)).fetchone()

    def receipt(self, peer, command_id):
        with self._lock:
            if self._db is None or not valid_id(peer) or not valid_id(command_id):
                return rejected("not_found")
            try:
                row = self._lookup(peer, command_id)
            except sqlite3.Error:
                return rejected("storage")
            return result_for(row[1]) if row else rejected("not_found")

    def _check(self, peer, term, lease_id, expires_ms):
        if (peer != self._primary or peer is None or not self._online(peer, self._clock())
                or type(term) is not int or term != self._term or not isinstance(lease_id, str)
                or not lease_id.isascii() or not secrets.compare_digest(lease_id, self._lease)):
            return "stale_lease"
        if type(expires_ms) is not int or not 0 < expires_ms - int(self._wall() * 1000) <= 5000:
            return "expired"
        return None

    def execute(self, peer, term, lease_id, command_id, expires_ms, action, target, value, run):
        """Reserve the ID durably before invoking run() once, under the lease lock."""
        with self._lock:
            error = self._check(peer, term, lease_id, expires_ms)
            if error:
                return rejected(error)
            if not valid_id(command_id):
                return rejected("invalid_id")
            payload = json.dumps([action, target, value], allow_nan=False, sort_keys=True)
            fingerprint = hashlib.sha256(payload.encode()).digest()
            try:
                row = self._lookup(peer, command_id)
                if row:
                    return result_for(row[1]) if row[0] == fingerprint else rejected("id_conflict")
                with self._db as db:
                    recorded = int(self._wall() * 1000)
                    db.execute("DELETE FROM receipts WHERE recorded<=?", (recorded - RETENTION_MS,))
                    if db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] >= MAX_RECEIPTS:
                        return rejected("ledger_full")
                    # A crash anywhere after this commit leaves a non-retryable unknown.
                    db.execute("INSERT INTO receipts VALUES (?,?,?,?, 'unknown')",
                               (peer, command_id, fingerprint, recorded))
            except sqlite3.Error:
                return rejected("storage")

            # The durable commit might have consumed the remaining deadline.
            error = self._check(peer, term, lease_id, expires_ms)
            try:
                result = error
                if not error:
                    result = run()
                    if result not in ("sent", "applied"):
                        return {"status": "unknown"}
                with self._db as db:
                    db.execute("UPDATE receipts SET status=? WHERE peer=? AND command=?",
                               (result, peer, command_id))
            except Exception:
                # Never expose a driver exception or retry an ambiguous physical effect.
                return {"status": "unknown"}
            return result_for(result)
