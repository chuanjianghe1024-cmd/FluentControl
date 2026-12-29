"""Journal, identity, offline recovery and circuit behavior with no network access."""
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/gateway-adapters"))
import history_agent as agent
import history_store as store

START = 1800000000
MS = START * 1000
DEVICE = "c3-bh1750-0123456789ab"
LINK = "87654321-4444-4abc-8abc-0123456789ab"


def row(offset=100, seq=1, value=2, **kwargs):
    stamp = dt.datetime.fromtimestamp(START, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    return dict(dict(deviceId=DEVICE, sensorId="ambient-01", signalId="illuminance", unit="lx",
        fresh=True, valid=True, status="ready", sampleAgeMilliseconds=1000-offset,
        maxAgeMilliseconds=5000, sequence=seq, uptimeMs=100*seq, sourceBootId="a"*32, ownershipId="7"*32, readerId="8"*32,
        storageAllowed=True, uploadAllowed=True,
        valueType="number", value=value, receivedAtUtc=stamp+".9500001Z",
        observedAtMs=MS+offset, clock="synced"), **kwargs)


def ack(through=START, period=60):
    return dict(ok=True, stream="ambient", period=period, through=through)


class Journal(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "private"
        agent.initialize(self.path, SimpleNamespace(device=DEVICE, ownership_id="7"*32, reader_id="8"*32, url="http://127.0.0.1:8767/rpc",
                                                 token_file=self.path.parent/"gateway.token"))
        self.cfg = agent.settings(self.path)
        self.s = self.cfg["streams"][0]
        self.scope = {"ambient": "account1"}
        self.open()
        agent.prepare(self.db, [self.s], {}, START)

    def open(self):
        self.db = store.database(self.path)
        self.addCleanup(self.db.close)

    def enable(self):
        self.s["cloud"] = dict(directory=str(self.path.resolve()), linkId=LINK)
        (self.path / agent.CONFIG).write_text(json.dumps(self.cfg), encoding="utf-8")
        agent.prepare(self.db, [self.s], self.scope, START)
        self.sender = agent.Sender([self.s], self.scope, self.path)
        self.link = Mock(origin="https://example.test", key_hash="key", owner="10")
        self.link.request.return_value = ack()
        fake = patch.object(agent, "destination", return_value=(self.link, "account1"))
        self.destination = fake.start()
        self.addCleanup(fake.stop)
        current = patch.object(agent, "subscriptions", return_value=[row()])
        self.source = current.start()
        self.addCleanup(current.stop)

    def test_new_reader_on_same_chip_cannot_flush_old_queue(self):
        self.enable()
        self.collect(row())
        self.source.return_value = [row(ownershipId="9"*32)]
        self.assertEqual(self.sender.step(self.db,START+90),"waiting_for_authorized_source")
        self.link.request.assert_not_called()
        self.assertEqual(self.status()["pending"],1)
        self.source.return_value = [row(uploadAllowed=False)]
        self.assertEqual(self.sender.step(self.db,START+92),"waiting_for_authorized_source")
        self.link.request.assert_not_called()
        self.source.return_value = [row()]
        self.assertEqual(self.sender.step(self.db,START+94),"closed")

    def collect(self, sample, scopes=None):
        return agent.collect(self.db, [sample], [self.s], self.scope if scopes is None else scopes, MS+1000, 5)

    def status(self):
        return store.report(self.db)[0]

    def points(self, period=60):
        return store.report(self.db, "ambient", period)

    def test_local_without_keys_or_network(self):
        with patch.object(agent, "destination", side_effect=AssertionError):
            self.assertEqual(self.collect(row(), {}), 1)
            self.assertEqual(self.collect(row(), {}), 0)
            self.assertEqual(self.status()["pending"], 0)
            self.assertEqual(self.points(0)[0]["ms"], MS+100)
            self.assertEqual(self.points()[0]["count"], 1)
            self.assertEqual(self.status()["issue"], "local_only")
            self.cfg["intervalMs"] = 15000
            with self.assertRaises(ValueError):
                agent.check_settings(self.cfg)

    def test_time_is_stable_after_remote_and_local_delays(self):
        self.assertEqual(self.collect(row()), 1)
        self.assertEqual(self.collect(row(200)), 0)
        self.assertEqual(self.collect(row(200, sourceBootId="b"*32)), 1)
        self.assertEqual(self.collect(row(150, seq=2)), 0)
        self.assertEqual([r["ms"] for r in self.points(0)], [MS+100, MS+200])
        self.assertEqual(self.status()["missed"], 1)
        old = row()
        for k in ("observedAtMs", "clock", "sourceBootId"):
            del old[k]
        self.assertEqual(store.observed(self.s, old, MS+1000), (MS+100, 1, 100, 2, "estimated", None))

    def test_repeated_hardware_id_does_not_cross_owners_or_readers(self):
        for edited in (dict(ownershipId="9"*32),dict(readerId="9"*32),dict(storageAllowed=False),
                       dict(ownershipId=None, readerId=None)):
            self.assertEqual(self.collect(row(**edited)),0)
        self.assertEqual(self.collect(row(uploadAllowed=False)),1)
        self.assertEqual(self.status()["pending"],0)
        self.assertEqual(self.status()["raw"],1)
        with self.assertRaises(ValueError):
            agent.prepare(self.db,[dict(self.s, ownershipId="9"*32)],{},START)

    def test_invalid_sample_does_not_stop_collection(self):
        for prop in [dict(fresh=False), dict(value=float("nan")), dict(receivedAtUtc=None),
                     dict(observedAtMs=MS+60000), dict(observedAtMs=None),
                     dict(sensorId="wrong"), dict(sampleAgeMilliseconds=5000)]:
            self.assertEqual(self.collect(row(**prop)), 0)
        self.assertEqual(self.collect(row()), 1)
        self.assertEqual(self.status()["missed"], 7)

    def test_second_window_ack_cannot_drop_late_samples(self):
        self.s["period"] = 1
        self.collect(row())
        self.assertIsNone(store.batch(self.db, self.s, "account1", START+1))
        a = store.batch(self.db, self.s, "account1", START+4)
        self.collect(row(500, 2, 4))
        store.acknowledge(self.db, a, "account1", ack(period=1))
        b = store.batch(self.db, self.s, "account1", START+5)
        self.assertEqual(b["points"], [dict(at=START, count=2, min=2, max=4, avg=3, last=4)])
        store.acknowledge(self.db, b, "account1", ack(period=1))
        self.assertEqual(self.status()["pending"], 0)
        self.collect(row(700, 3, 6))
        self.assertEqual(self.status()["pending"], 1)
        self.assertEqual(self.points(1)[0]["count"], 3)

    def test_lost_or_wrong_ack_retry_after_restart(self):
        self.enable()
        self.collect(row())
        self.link.request.side_effect = OSError("lost ACK")
        self.assertEqual(self.sender.step(self.db, START+70), "backoff")
        first = self.link.request.call_args
        self.db.close()
        self.open()
        agent.prepare(self.db, [self.s], self.scope, START+71)
        self.assertEqual(self.status()["pending"], 1)
        self.sender = agent.Sender([self.s], self.scope, self.path)
        self.link.request.side_effect = None
        self.link.request.return_value = ack(START+60)
        self.assertEqual(self.sender.step(self.db, START+72), "backoff")
        self.assertEqual(self.status()["pending"], 1)
        self.link.request.return_value = ack()
        self.sender.origins[self.link.origin].due = 0
        self.assertEqual(self.sender.step(self.db, START+80), "closed")
        self.assertEqual(self.link.request.call_args, first)
        self.assertEqual(self.status()["pending"], 0)
        self.assertEqual(self.sender.step(self.db, START+81), "caught_up")

    def test_no_retroactive_upload_and_rebind_isolation(self):
        self.collect(row(), {})
        self.enable()
        self.collect(row(500, 2))
        self.assertEqual(self.status()["pending"], 0)
        self.assertEqual(self.status()["raw"], 2)
        with self.db:
            store.add(self.db, self.s, (MS+60000, 3, 300, 1, "estimated", None), "account1")
        agent.prepare(self.db, [self.s], {}, START+180)
        self.assertEqual(self.status()["pending"], 1)
        self.destination.return_value = (self.link, "account2")
        self.assertEqual(self.sender.step(self.db, START+180), "consent_unavailable")
        self.link.request.assert_not_called()
        agent.prepare(self.db, [self.s], {"ambient": "account2"}, START+180)
        self.assertEqual(self.status()["pending"], 0)
        self.assertEqual(self.status()["discarded"], 1)
        with self.assertRaises(ValueError):
            agent.prepare(self.db, [dict(self.s, deviceId="another")], {}, START+181)

    def test_transient_errors_open_one_probe_and_auth_pauses(self):
        self.enable()
        self.collect(row())
        def fail(status):
            self.link.request.side_effect = agent.ResponseError(
                SimpleNamespace(status=status, getheader=lambda *_: "45"))
            return self.sender.step(self.db, START+90)
        with patch.object(agent.time, "monotonic", return_value=10) as now:
            self.assertEqual(fail(422), "backoff")
            self.assertEqual(self.sender.step(self.db, START+90), "backoff")
            self.assertEqual(self.link.request.call_count, 1)
            for i, code in enumerate((429, 500, 503), 1):
                now.return_value = 10 + 45*i
                self.assertEqual(fail(code), "open" if i == 3 else "backoff")
            self.assertEqual(fail(403), "open")
            self.assertEqual(self.link.request.call_count, 4)
            now.return_value += 45
            self.assertEqual(fail(403), "paused")
            self.assertEqual(self.sender.step(self.db, START+90), "paused")
            self.assertEqual(self.link.request.call_count, 5)
            self.assertEqual(self.status()["pending"], 1)

    def test_retention_quota_and_oldest_first(self):
        with self.db:
            for i in range(63):
                store.add(self.db, self.s, (MS+i*60000, i, i, i, "estimated", None), "account1")
        packet = store.batch(self.db, self.s, "account1", START+4000)
        self.assertEqual(len(packet["points"]), 60)
        self.assertEqual(packet["points"][0]["at"], START)
        with self.db:
            store.clip(self.db, "ambient", START+4000, raw_limit=2, bucket_limit=3)
        self.assertEqual(self.status()["raw"], 2)
        self.assertEqual(self.status()["pending"], 3)
        self.assertEqual(self.status()["discarded"], 60)
        with self.db:
            store.clip(self.db, "ambient", START+32*86400)
        self.assertEqual(self.status()["raw"], 0)
        self.assertEqual(self.status()["discarded"], 63)

    def test_free_space_pressure_enforces_bounded_queue(self):
        self.collect(row())
        self.db.execute("PRAGMA max_page_count=1")
        with self.db:
            store.compact(self.db)
        self.assertEqual(self.status()["discarded"], 1)
        self.assertEqual(self.status()["raw"], 0)
