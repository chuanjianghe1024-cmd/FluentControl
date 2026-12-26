import concurrent.futures
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

ADAPTERS = Path(__file__).resolve().parents[2] / "tools/gateway-adapters"
sys.path.insert(0, str(ADAPTERS))
import mount_authority as ma

FIRST, SECOND, THIRD = ["gw-" + c * 32 for c in "123"]


class MountAuthority(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now, self.utc = 0, 1_800_000_000
        self.run_action = Mock(return_value="sent")
        self.start()

    def start(self):
        self.auth = ma.Authority(self.root, [FIRST, SECOND, THIRD],
                                 clock=lambda: self.now, wall=lambda: self.utc)
        self.addCleanup(self.auth.close)

    def command(self, lease, *, peer=FIRST, command="cmd01", expires=5000,
                action="wol.send", target="desktop", value=None, run=None):
        return self.auth.execute(peer, lease["term"], lease["leaseId"], command,
                                 self.utc * 1000 + expires, action, target, value, run or self.run_action)

    def test_startup_candidates_order_and_reader_privacy(self):
        self.assertEqual(self.auth.heartbeat("reader"), {"role": "reader"})
        self.assertFalse(self.auth.is_online("reader"))
        self.assertEqual(self.auth.heartbeat(THIRD), {"role": "standby"})
        self.now = 4
        self.assertEqual(self.auth.heartbeat(SECOND), {"role": "standby"})
        self.now = 5
        lease = self.auth.status(SECOND)
        self.assertEqual(lease["role"], "primary")
        self.assertGreater(lease["term"], 0)
        self.assertRegex(lease["leaseId"], "^[0-9a-f]{32}$")
        self.assertEqual(self.auth.heartbeat(FIRST), {"role": "standby"})
        self.assertEqual(self.auth.status(SECOND), lease)
        self.assertEqual(self.auth.status("reader"), {"role": "reader"})
        self.assertEqual(self.command(lease, peer=FIRST)["error"], "stale_lease")
        self.run_action.assert_not_called()

    def test_renewal_expiry_and_non_preemptive_handoff(self):
        self.auth.heartbeat(SECOND)
        self.now = 2
        first = self.auth.heartbeat(FIRST)
        self.assertEqual(first["role"], "primary")
        self.now = 15
        self.assertEqual(self.auth.heartbeat(FIRST), first)
        self.now = 29
        self.assertEqual(self.auth.heartbeat(SECOND), {"role": "standby"})
        self.assertEqual(self.auth.status(FIRST), first)
        self.now = 30
        self.assertFalse(self.auth.is_online(FIRST))
        self.assertEqual(self.command(first)["error"], "stale_lease")
        self.assertEqual(self.auth.heartbeat(FIRST), {"role": "standby"})
        second = self.auth.status(SECOND)
        self.assertGreater(second["term"], first["term"])
        self.assertNotEqual(second["leaseId"], first["leaseId"])
        self.assertEqual(self.command(first)["error"], "stale_lease")
        self.assertEqual(self.command(second, peer=SECOND)["status"], "sent")
        self.run_action.assert_called_once_with()

    def test_reorder_revoke_and_empty_order(self):
        first = self.auth.heartbeat(FIRST)
        self.auth.heartbeat(SECOND)
        self.auth.configure([SECOND, FIRST])
        self.assertEqual(self.auth.status(FIRST), first)
        self.auth.configure([SECOND])
        self.assertFalse(self.auth.is_online(FIRST))
        self.assertEqual(self.auth.status(FIRST), {"role": "reader"})
        second = self.auth.status(SECOND)
        self.assertEqual(second["role"], "primary")
        self.auth.configure([])
        self.assertEqual(self.auth.heartbeat(SECOND), {"role": "reader"})
        self.assertEqual(self.command(second, peer=SECOND)["error"], "stale_lease")
        self.auth.configure([FIRST, SECOND])
        self.assertEqual(self.auth.status(FIRST), {"role": "standby"})
        self.assertGreater(self.auth.heartbeat(FIRST)["term"], second["term"])
        self.assertEqual(self.command(first)["error"], "stale_lease")
        with self.assertRaises(ValueError):
            self.auth.configure([FIRST, FIRST])
        self.run_action.assert_not_called()

    def test_bad_lease_id_term_and_deadlines(self):
        lease = self.auth.heartbeat(FIRST)
        for wrong in [dict(lease, term=True), dict(lease, term=0), dict(lease, leaseId="备"),
                      dict(lease, leaseId=None), dict(lease, leaseId=lease["leaseId"] + "0")]:
            self.assertEqual(self.command(wrong)["error"], "stale_lease")
        for expires in (-1, 0, 5001, 100.0):
            self.assertEqual(self.command(lease, expires=expires)["error"], "expired")
        for bad in ("", "x" * 129, None, True):
            self.assertEqual(self.command(lease, command=bad)["error"], "invalid_id")
        self.run_action.assert_not_called()
        self.assertEqual(self.command(lease, expires=1)["status"], "sent")

    def test_durable_receipts_conflict_isolation_and_restart(self):
        first = self.auth.heartbeat(FIRST)
        self.assertEqual(self.command(first)["status"], "sent")
        self.assertEqual(self.auth.receipt(SECOND, "cmd01")["error"], "not_found")
        self.auth.close()
        self.start()
        lease = self.auth.heartbeat(FIRST)
        self.assertGreater(lease["term"], first["term"])
        self.assertEqual(self.command(first)["error"], "stale_lease")
        self.assertEqual(self.auth.receipt(FIRST, "cmd01")["status"], "sent")
        self.assertEqual(self.command(lease, expires=2000)["status"], "sent")
        for kwargs in [dict(value=True), dict(action="sampling.set"), dict(target="other")]:
            self.assertEqual(self.command(lease, **kwargs)["error"], "id_conflict")
        self.run_action.assert_called_once_with()

    def test_error_and_crash_never_replay(self):
        lease = self.auth.heartbeat(FIRST)
        self.run_action.side_effect = OSError("driver failed")
        self.assertEqual(self.command(lease)["status"], "unknown")
        self.run_action.side_effect = SystemExit()
        with self.assertRaises(SystemExit):
            self.command(lease, command="cmd02")
        self.auth.close()
        self.start()
        self.run_action.side_effect = None
        new = self.auth.heartbeat(FIRST)
        for command in ("cmd01", "cmd02"):
            self.assertEqual(self.auth.receipt(FIRST, command)["status"], "unknown")
            self.assertEqual(self.command(new, command=command)["status"], "unknown")
        self.assertEqual(self.run_action.call_count, 2)

    def test_single_writer_across_processes_and_close(self):
        with self.assertRaises(OSError):
            ma.Authority(self.root, [])
        probe = """
import sys
from mount_authority import Authority
try:
    authority = Authority(sys.argv[1], [])
except OSError:
    sys.exit(42)
authority.close()
"""
        def check_process():
            return subprocess.run([sys.executable, "-B", "-c", probe, str(self.root)],
                                  cwd=ADAPTERS, timeout=10).returncode
        self.assertEqual(check_process(), 42)
        lease = self.auth.heartbeat(FIRST)
        self.auth.close()
        self.assertEqual(self.command(lease)["error"], "stale_lease")
        self.assertEqual(check_process(), 0)

    def test_concurrent_idempotency(self):
        lease = self.auth.heartbeat(FIRST)
        ready = threading.Barrier(8)
        def attempt():
            ready.wait(5)
            return self.command(lease)["status"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            calls = [pool.submit(attempt) for _ in range(8)]
        self.assertEqual([f.result() for f in calls], ["sent"] * 8)
        self.run_action.assert_called_once_with()

    def test_fail_closed_on_storage_failure(self):
        lease = self.auth.heartbeat(FIRST)
        self.auth._db.execute("PRAGMA query_only=ON")
        self.assertEqual(self.command(lease)["error"], "storage")
        self.run_action.assert_not_called()

    def test_expiry_during_disk_commit_prevents_dispatch(self):
        lease = self.auth.heartbeat(FIRST)
        with patch.object(self.auth, "_wall", side_effect=[self.utc, self.utc, self.utc+5]):
            stale = self.command(lease)
        self.assertEqual(stale, {"status": "rejected", "error": "expired"})
        self.assertEqual(self.auth.receipt(FIRST, "cmd01"), stale)
        self.assertEqual(self.command(lease), stale)
        self.run_action.assert_not_called()

    def test_waiting_command_cannot_cross_a_lease_deadline(self):
        lease = self.auth.heartbeat(FIRST)
        entered, release = threading.Event(), threading.Event()

        def slow():
            entered.set()
            release.wait(5)
            return "sent"

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.command, lease, run=slow)
            self.assertTrue(entered.wait(5))
            try:
                self.assertTrue(self.auth._lock.locked())
                queued = pool.submit(self.command, lease, command="cmd02")
                self.now = 15
            finally:
                release.set()
            self.assertEqual(first.result()["status"], "sent")
            self.assertEqual(queued.result()["error"], "stale_lease")
        self.run_action.assert_not_called()

    @patch.object(ma, "MAX_RECEIPTS", 2)
    def test_full_ledger_protects_unexpired_receipts(self):
        lease = self.auth.heartbeat(FIRST)
        self.run_action.return_value = "applied"
        for command in ("cmd01", "cmd02"):
            self.assertEqual(self.command(lease, command=command)["status"], "applied")
        self.assertEqual(self.command(lease, command="cmd03")["error"], "ledger_full")
        self.assertEqual(self.command(lease)["status"], "applied")
        self.assertEqual(self.run_action.call_count, 2)
        self.utc += 86400
        self.assertEqual(self.command(lease, command="cmd03")["status"], "applied")
        self.assertEqual(self.auth.receipt(FIRST, "cmd01")["error"], "not_found")
