import concurrent.futures
import copy
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/gateway-adapters"))
import gateway_mount as gm


class Federation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.me, self.child, self.other = ["gw-" + c*32 for c in "123"]
        self.directory = Path(tmp.name)
        token, local = [self.directory / f for f in ("share", "local")]
        token.write_text("a"*64)
        local.write_text("b"*64)
        self.signal = dict(deviceId="c3-serial", sensorId="ambient-01", signalId="illuminance", alias="light")
        self.config = dict(listenPort=0, gateway={"pipe": True}, exports=[
            dict(peer=self.me, tokenFile=token, signals=[self.signal])])
        self.item = dict(self.signal, deviceId="ext-office-desk", valueType="number", unit="lx", staleMilliseconds=5000)
        self.cfg = dict(gatewayId=self.child, parentId=self.me, adapterId="office", name="办公区", location="B",
            endpoint=dict(port=1, tokenFile=local), source=dict(url="http://127.0.0.1:1/mount", tokenFile=token),
            inputs=[self.item])
        self.sample = dict(valid=True, fresh=True, sequence=1, uptimeMs=800, value=72, unit="lx",
                           valueType="number", sampleAgeMilliseconds=200, maxAgeMilliseconds=5000, status="ready")
        self.request = dict(source=self.child, peer=self.me)
        self.grant = dict(id="office", kind="gateway", enabled=True,
                          signals=[{k:v for k,v in self.item.items() if k != "alias"}])
        self.adapters = dict(adapters=[self.grant], listenPort=1)

    def test_cloudflare_access_is_pinned_to_https_export_only(self):
        path = self.directory / "access.json"
        cred = dict(hostname="bridge.example.org", clientId="test-id-00000.access", clientSecret="x"*32)
        path.write_text(json.dumps(cred))
        url = "https://bridge.example.org/mount"
        self.cfg["source"].update(url=url, accessFile=str(path))
        m = gm.Mount(self.me, self.cfg)
        with patch.object(gm.http.client, "HTTPSConnection") as connection:
            reply = connection.return_value.getresponse.return_value
            reply.status, reply.read.return_value = 200, b"{}"
            gm.post(url, m.token, self.request, **m.access)
            headers = connection.return_value.request.call_args.args[-1]
            self.assertEqual(headers["Authorization"], "Bearer " + m.token)
            self.assertEqual(headers["CF-Access-Client-Id"], cred["clientId"])
            self.assertEqual(headers["CF-Access-Client-Secret"], cred["clientSecret"])
            reply.status = 302
            with self.assertRaises(ValueError):
                gm.post(url, m.token, self.request, **m.access)
            for target in ["https://other.example.org/mount", "http://127.0.0.1:18769/mount",
                           url+"?next=1", "https://bridge.example.org/rpc", url.replace(".org/",".org:8443/")]:
                with self.assertRaises(ValueError):
                    gm.post(target, m.token, self.request, **m.access)
            path.write_text(json.dumps(dict(cred, clientSecret="x"*16+"\r\nInjected")))
            with self.assertRaises(ValueError):
                gm.post(url, m.token, self.request, **m.access)
            self.assertEqual(connection.call_count, 2)

    def test_deny_control_alias_leak_and_onward_authority(self):
        with patch.object(gm, "subscriptions", return_value=[self.sample]) as read:
            grant = gm.Export(self.config, self.child)
            for body, credential in [(self.request, "Bearer "+"b"*64), (dict(self.request, action="wol"), "Bearer "+"a"*64),
                                     (dict(self.request, peer=self.other), "Bearer "+"a"*64)]:
                with self.assertRaises((ValueError, KeyError)):
                    grant.read(body, credential)
            read.assert_not_called()
            result = grant.read(self.request, "Bearer "+"a"*64)
            self.assertNotIn("c3-serial", json.dumps(result))
            self.assertEqual(result["data"][0]["alias"], "light")
            self.signal["deviceId"] = "ext-mount-a"
            with self.assertRaises(ValueError):
                gm.Export(self.config, self.child)

    def test_resale_denies_only_the_changed_c3_and_never_forwards_pins(self):
        other = dict(self.signal, alias="other")
        self.config["exports"][0]["signals"].append(other)
        self.signal["deviceId"] = "c3-bh1750-001122334455"
        for delta in ({}, dict(ownershipId="1"*32), dict(readerId="A"*32), dict(readerId=None)):
            self.signal.update(delta)
            with self.assertRaises(ValueError):
                gm.Export(self.config, self.child)
        self.signal.update(readerId="2"*32)
        grant = gm.Export(self.config, self.child)
        row = dict(self.sample, **self.signal, storageAllowed=True, uploadAllowed=True)
        with patch.object(gm, "subscriptions") as read:
            for change in ({}, dict(ownershipId="3"*32), dict(readerId="4"*32),
                           dict(storageAllowed=1), dict(uploadAllowed=False), dict(uploadAllowed=None)):
                read.return_value = [dict(row, **change), self.sample]
                data = grant.read(self.request, "Bearer "+"a"*64)["data"]
                self.assertEqual(set(read.call_args.args[1][0]), set(gm.KEY))
                self.assertTrue(data[1]["valid"])
                if change:
                    self.assertEqual(data[0], dict(alias="light", valid=False))
                else:
                    self.assertEqual(data[0]["value"], 72)
                    self.assertFalse(set(data[0]) & {"ownershipId", "readerId", "deviceId"})

    def test_duplicate_source_fanout_and_mismatched_grant(self):
        s = {k: self.signal[k] for k in gm.KEY}
        with patch.object(gm, "rpc", return_value=dict(protocol="fcs-gateway/1",
                subscriptionProtocol="fcs-subscription/1", samples=[s])) as call:
            self.assertEqual(gm.subscriptions({}, [s, s]), [s, s])
            self.assertEqual(call.call_args.args[1]["arguments"]["signals"], [s])
        cfg = dict(mounts=[self.cfg])
        gm.validate_grants(cfg, self.adapters)
        self.grant["signals"][0]["staleMilliseconds"] += 1
        with self.assertRaises(ValueError):
            gm.validate_grants(cfg, self.adapters)
        with patch.object(gm, "post", side_effect=RecursionError), patch.object(gm.Publisher,"flush"):
            self.assertEqual(gm.Mount(self.me, self.cfg).poll()["status"], "offline")

    def test_hierarchy_and_loop_guard(self):
        second = dict(self.cfg, gatewayId=self.other, parentId=self.child, adapterId="nested")
        self.assertEqual(len(gm.levels(dict(mounts=[self.cfg, second]), self.me)), 2)
        for rows in ([self.cfg, self.cfg], [second], [dict(self.cfg, gatewayId=self.me)], [self.cfg, dict(second, adapterId="office")]):
            with self.assertRaises(ValueError):
                gm.levels(dict(mounts=rows), self.me)

    def test_real_http_lifetime_recovery_and_parent_failure(self):
        with gm.ExportServer(("127.0.0.1", 0), gm.Handler) as server, patch.object(gm, "subscriptions", return_value=[self.sample]):
            server.grant = gm.Export(self.config, self.child)
            self.cfg["source"]["url"] = "http://127.0.0.1:%d/mount" % server.server_port
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                m = gm.Mount(self.me, self.cfg)
                with patch.object(m.publisher, "flush"), patch.object(m.publisher, "put") as put:
                    self.assertEqual(m.poll()["status"], "online")
                    self.assertEqual(put.call_args.args[1], 72)
                    self.assertGreaterEqual(gm.time.time()-put.call_args.args[2], .2)
                    m.poll()
                    self.assertEqual(put.call_count, 1)
                    self.assertEqual(m.poll(False)["status"], "unknown")
                    self.assertIsNone(put.call_args.args[1])
                    m.poll()  # Re-reading the same sample cannot undo a withdrawal.
                    self.assertIsNone(put.call_args.args[1])
                    self.sample.update(sequence=2)
                    self.assertEqual(m.poll()["status"], "online")
                    self.assertEqual(put.call_args.args[1], 72)
                    m.token = "c"*64
                    self.assertEqual(m.poll()["status"], "offline")
                    self.assertIsNone(put.call_args.args[1])
            finally:
                server.shutdown()
                t.join(2)

    def test_invalid_source_id_ttl_and_downgrade(self):
        m = gm.Mount(self.me, self.cfg)
        data = dict(protocol=gm.SCHEMA, gatewayId=self.child, data=[gm.projection("light", self.sample)])
        with self.assertRaises(ValueError):
            m.consume(dict(data, gatewayId=self.other), 0)
        with self.assertRaises(ValueError):
            gm.post("http://192.168.0.1/mount", m.token, {})
        m.consume(data, 5000)
        self.assertFalse(next(iter(m.publisher.pending.values()))[1]["valid"])

    def test_receipt_age_and_ttl_shrink(self):
        m = gm.Mount(self.me, self.cfg)
        data = dict(protocol=gm.SCHEMA, gatewayId=self.child, data=[gm.projection("light", self.sample)])
        with patch.object(m.publisher, "flush", return_value=True), patch.object(gm, "post", return_value=data):
            self.assertEqual(m.poll()["status"], "online")
            data["data"][0]["maxAgeMilliseconds"] = 4000
            self.assertEqual(m.poll()["status"], "offline")
            self.assertFalse(next(iter(m.publisher.pending.values()))[1]["valid"])

    def test_reject_shared_credential_reuse(self):
        other = copy.deepcopy(self.cfg)
        other.update(gatewayId=self.other, adapterId="other")
        other["inputs"][0]["deviceId"] = "ext-other-desk"
        other["endpoint"]["tokenFile"] = self.directory / "other"
        other["endpoint"]["tokenFile"].write_text("c"*64)
        cfg = dict(mounts=[self.cfg, other])
        with self.assertRaises(ValueError):
            gm.routes(self.directory, self.me, cfg)
        other["source"]["tokenFile"] = self.cfg["endpoint"]["tokenFile"]
        with self.assertRaises(ValueError):
            gm.routes(self.directory, self.me, cfg)
        other["source"]["tokenFile"] = self.directory / "second"
        other["source"]["tokenFile"].write_text("d"*64)
        self.assertEqual(len(gm.routes(self.directory, self.me, cfg)), 2)
        (self.directory / "manager.token").write_text("a"*64)
        with self.assertRaises(ValueError):
            gm.routes(self.directory, self.me, cfg)
        with self.assertRaises(ValueError):
            gm.Export(self.config, self.child, self.directory)

    def test_revocation_during_read_and_rejected_publish(self):
        path = self.cfg["source"]["tokenFile"]
        grant = gm.Export(self.config, self.child)
        def revoke(*_):
            path.write_text("c"*64)
            return [self.sample]
        with patch.object(gm,"subscriptions",side_effect=revoke), self.assertRaises(ValueError):
            grant.read(self.request, "Bearer "+"a"*64)
        m = gm.Mount(self.me, self.cfg)
        data = dict(protocol=gm.SCHEMA, gatewayId=self.child, data=[gm.projection("light", self.sample)])
        with patch.object(gm, "post", return_value=data) as call, patch.object(m.publisher, "flush", return_value=False):
            self.assertEqual(m.poll()["status"], "offline")
            path.unlink()
            self.assertEqual(m.poll()["status"], "offline")
            self.assertEqual(call.call_count, 1)

    def test_slow_route_cancellation_and_permission_loss(self):
        start, finish = threading.Event(), threading.Event()
        def slow(*args):
            start.set()
            finish.wait(2)
            return dict(protocol=gm.SCHEMA, gatewayId=self.child, data=[gm.projection("light", self.sample)])
        route = gm.Route(gm.Mount(self.me,self.cfg))
        with patch.object(gm,"post",side_effect=slow) as call, patch.object(route.mount.publisher,"flush"), \
                concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            try:
                route.tick(pool, 0, True, self.adapters)
                self.assertTrue(start.wait(1))
                self.assertEqual(route.tick(pool, 6, True, self.adapters)["status"], "offline")
                self.assertEqual(route.tick(pool, 7, False, self.adapters)["status"], "unknown")
                self.assertEqual(call.call_count, 1)
            finally:
                finish.set()
            self.assertEqual(route.future.result(timeout=1)["status"], "offline")
            self.assertFalse(next(iter(route.mount.publisher.pending.values()))[1]["valid"])
            self.grant["enabled"] = False
            self.assertEqual(route.tick(pool, 8, True, self.adapters)["status"], "offline")
            route.future.result(timeout=1)
            self.assertEqual(call.call_count, 1)
