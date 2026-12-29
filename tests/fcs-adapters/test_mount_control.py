import concurrent.futures
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ADAPTERS = Path(__file__).resolve().parents[2] / "tools/gateway-adapters"
sys.path.insert(0, str(ADAPTERS))
import gateway_mount as gm
import mount_control as control


class DirectControl(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.a, self.b, self.c, self.reader = ["gw-" + ch*32 for ch in "abcd"]
        self.signal = dict(deviceId="c3-private", sensorId="ambient-01", signalId="illuminance", alias="desk")
        self.target = dict(alias="wake", action="wol.send", desktop=dict(mac="02:00:00:00:00:01", subnet="192.168.0.0/24"))
        grants = []
        for i, peer in enumerate((self.a, self.b, self.reader)):
            grants.append(dict(peer=peer, tokenFile=self.key(i+1), signals=[self.signal]))
            if i < 2:
                grants[-1]["control"] = dict(tokenFile=self.key(i+4), actions=[dict(self.target, alias=("wake", "other")[i])])
        self.config = dict(listenPort=0, gateway={"pipe": True}, exports=grants)
        self.local = self.key(8)
        self.export = gm.Export(self.config, self.c, self.root)
        self.child = self.export.control
        self.addCleanup(self.child.close)
        self.server = gm.ExportServer(("127.0.0.1", 0), gm.Handler)
        self.server.grant = self.export
        self.url = f"http://127.0.0.1:{self.server.server_port}/mount"
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.wake = patch.object(control, "send_wol", return_value="sent").start()
        self.addCleanup(patch.stopall)

    def key(self, n):
        path = self.root / str(n)
        path.write_text(str(n)*64)
        return str(path)

    def config_for(self, i):
        grant = self.config["exports"][i]
        return dict(mounts=[dict(gatewayId=self.c, parentId=grant["peer"], adapterId="study",
               name="Study", location="House", endpoint=dict(port=1, tokenFile=self.local),
               source=dict(url=self.url, tokenFile=grant["tokenFile"], controlTokenFile=grant["control"]["tokenFile"]),
               inputs=[dict(self.signal, deviceId="ext-study-light", valueType="number", unit="lx", staleMilliseconds=5000)])])

    def route(self, i):
        return gm.routes(self.root, (self.a, self.b)[i], self.config_for(i))[0]

    def order(self, revision, paused=False):
        self.child.order_file.write_text(json.dumps(dict(root=self.c, paused=paused, revision=revision,
                                                         order=[self.b, self.a])))
        self.child.refresh()

    @staticmethod
    def command(lease, target="wake"):
        return dict(term=lease["term"], leaseId=lease["leaseId"], commandId="request-1",
                    action="wol.send", target=target, value=None, expiresMs=int(time.time()*1000)+4500)

    def test_usb_sampling_uses_child_pins_and_refuses_changed_owner(self):
        entry = dict(alias="rate", action="sampling.set", deviceId="c3-bh1750-001122334455", periods=["1000"])
        with patch.object(control, "os", name="os") as platform:
            platform.name = "nt"
            with self.assertRaises(ValueError):
                control.permissions([entry], self.export.gateway)
            entry.update(ownershipId="1"*32, readerId="2"*32)
            actions = control.permissions([entry], self.export.gateway)
        self.child.grants[self.a][2].update(actions)
        parent = self.route(0).control
        lease = parent.call("heartbeat")
        self.assertNotIn("ownershipId", json.dumps(lease))
        req = dict(self.command(lease, "rate"), action="sampling.set", value="1000")
        with self.assertRaises(ValueError):
            parent.call("invoke", **req, readerId="3"*32)
        source = dict(entry, valid=True, fresh=True, status="ready", storageAllowed=True, controlAllowed=True)
        answer = dict(protocol="fcs-gateway/1", transport="usb", result=dict(
            protocol="fcs-node/2", ok=True, deviceId=entry["deviceId"],
            sampling=[dict(sensorId="ambient-01", enabled=True, intervalMs=1000)]))
        with patch("cloud_link.os") as platform, patch("cloud_link.subscriptions") as read, \
                patch("cloud_link.rpc", return_value=answer) as write:
            platform.name = "nt"
            read.return_value = [source]
            self.assertEqual(parent.call("invoke", **req)["status"], "applied")
            self.assertEqual(write.call_args.args[1]["expectedOwnershipId"], entry["ownershipId"])
            self.assertEqual(write.call_args.args[1]["expectedReaderId"], entry["readerId"])
            for i, change in enumerate((dict(ownershipId="4"*32), dict(readerId="5"*32),
                                        dict(storageAllowed=False), dict(controlAllowed=False))):
                read.return_value = [dict(source, **change)]
                denied = parent.call("invoke", **dict(req, commandId=f"later-{i}"))
                self.assertNotEqual(denied["status"], "applied")
            write.assert_called_once()

    def test_reader_and_controller_credentials_are_not_interchangeable(self):
        for key, peer in (("1", self.a), ("3", self.reader), ("4", self.b)):
            with self.assertRaises(ValueError):
                gm.post(self.url+"/control", key*64, dict(protocol=control.PROTOCOL, peer=peer,
                                                          source=self.c, operation="heartbeat"))
        with self.assertRaises(ValueError):
            gm.post(self.url, "4"*64, dict(peer=self.a, source=self.c))
        self.wake.assert_not_called()

    def test_single_controller_reorder_pause_resume_and_replay(self):
        a, b = self.route(0).control, self.route(1).control
        self.assertEqual(b.call("heartbeat")["role"], "standby")
        lease = a.call("heartbeat")
        self.assertEqual(lease["role"], "primary")
        self.assertNotIn("c3-private", json.dumps(lease))
        self.assertNotIn("mac", json.dumps(lease))
        self.assertNotIn("leaseId", b.call("status"))
        req = self.command(lease)
        self.assertEqual(b.call("invoke", **dict(req, target="other"))["status"], "rejected")
        self.order(1)
        self.assertEqual(a.call("status")["role"], "primary")
        for _ in range(2):
            self.assertEqual(a.call("invoke", **req)["status"], "sent")
        self.assertEqual(a.call("receipt", commandId="request-1")["status"], "sent")
        self.assertEqual(b.call("receipt", commandId="request-1")["error"], "not_found")
        self.order(2, paused=True)
        with self.assertRaises(ValueError):
            a.call("invoke", **dict(req, commandId="late"))
        self.assertTrue(a.call("heartbeat")["paused"])
        with patch.object(gm, "subscriptions", return_value=[dict(status="unavailable")]):
            for peer, key in ((self.a, "1"), (self.b, "2"), (self.reader, "3")):
                data = gm.post(self.url, key*64, dict(peer=peer, source=self.c))
                self.assertEqual(data["data"], [dict(alias="desk", valid=False)])
        self.order(3)
        blease = b.call("heartbeat")
        self.assertEqual(blease["role"], "primary")
        self.assertGreater(blease["term"], lease["term"])
        self.assertEqual(a.call("invoke", **dict(req, commandId="late"))["status"], "rejected")
        state = self.child.snapshot_file
        self.child.refresh()
        self.assertEqual(json.loads(state.read_text())["parents"][0]["gatewayId"], self.b)
        for private in ("leaseId", "token", "desktop", "c3-private", self.reader):
            self.assertNotIn(private, state.read_text())
        self.wake.assert_called_once_with(self.target["desktop"])

    def test_revoke_control_key_only_and_block_changed_target(self):
        a, b = self.route(0).control, self.route(1).control
        lease = a.call("heartbeat")
        b.call("heartbeat")
        for change in (dict(target="other"), dict(action="sampling.set"), dict(value="desktop"),
                       dict(extra="command"), dict(deviceId="override")):
            with self.assertRaises(ValueError):
                a.call("invoke", **dict(self.command(lease), **change))
        (self.root / "4").unlink()
        self.child.refresh()
        self.assertEqual(b.call("status")["role"], "primary")
        with patch.object(gm, "subscriptions", return_value=[dict(status="unavailable")]):
            self.assertEqual(gm.post(self.url, "1"*64, dict(peer=self.a,source=self.c))["protocol"], "fcs-mount/1")
        self.wake.assert_not_called()

    def test_corrupt_order_or_reused_secret_fails_closed(self):
        a = self.route(0).control
        lease = a.call("heartbeat")
        self.child.order_file.write_text('{"revision":1}')
        with self.assertRaises(ValueError):
            a.call("invoke", **self.command(lease))
        self.child.order_file.unlink()
        self.assertNotEqual(a.call("heartbeat")["term"], lease["term"])
        self.config["exports"][0]["control"]["tokenFile"] = str(self.root / "3")
        with self.assertRaises(ValueError):
            gm.Export(self.config, self.c, self.root)
        with self.assertRaises(ValueError):
            control.permissions([dict(alias="x", action="sampling.set", deviceId="ext-office-lux", periods=["1000"])],
                                {"pipe": True})
        self.wake.assert_not_called()

    def test_direct_only_and_pinned_cloudflare_origin(self):
        cfg = self.config_for(0)
        cfg["mounts"][0]["parentId"] = self.b
        with self.assertRaises(ValueError):
            gm.routes(self.root, self.a, cfg)
        path = self.root / "access.json"
        path.write_text(json.dumps(dict(hostname="example.org", clientId="x"*32, clientSecret="y"*32)))
        url = "https://example.org/mount/control"
        self.assertIn("CF-Access-Client-Id", gm.access_headers(url, path, control=True))
        for other in (url, url+"?leak", "https://example.org/rpc"):
            with self.assertRaises(ValueError):
                gm.access_headers(other, path)

    def test_collector_heartbeat_and_cli_use_real_http(self):
        cfg = self.config_for(0)
        row = cfg["mounts"][0]["inputs"][0]
        adapters = dict(listenPort=1, adapters=[dict(kind="gateway", id="study", enabled=True,
                         signals=[{k:v for k,v in row.items() if k != "alias"}])])
        route = self.route(0)
        with concurrent.futures.ThreadPoolExecutor(2) as pool, patch.object(route.mount, "poll"):
            route.tick(pool, 1, True, adapters)
            route.renewal.result(timeout=3)
        self.assertEqual(route.control.call("status")["role"], "primary")
        (self.root / "gateway.id").write_text(self.a)
        (self.root / "adapters.json").write_text(json.dumps(adapters))
        path = self.root / "collect.json"
        path.write_text(json.dumps(cfg))
        def cli(mode, *args):
            result = subprocess.run([sys.executable, str(ADAPTERS/"gateway_mount.py"), mode, str(self.root),
                                     str(path), "--adapter", "study", *args], timeout=10, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("leaseId",result.stdout)
            return json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(cli("status")["role"], "primary")
        self.assertEqual(cli("invoke", "--target", "wake", "--command-id", "demo")["status"], "sent")
        self.assertEqual(cli("receipt", "--command-id", "demo")["status"], "sent")
        self.wake.assert_called_once()
