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
        token, local = [Path(tmp.name) / f for f in ("share", "local")]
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
                           valueType="number", sampleAgeMilliseconds=200, maxAgeMilliseconds=3000, status="ready")
        self.request = dict(source=self.child, peer=self.me)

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

    def test_duplicate_source_fanout_and_mismatched_grant(self):
        s = {k: self.signal[k] for k in gm.KEY}
        with patch.object(gm, "rpc", return_value=dict(protocol="fcs-gateway/1",
                subscriptionProtocol="fcs-subscription/1", samples=[s])) as call:
            self.assertEqual(gm.subscriptions({}, [s, s]), [s, s])
            self.assertEqual(call.call_args.args[1]["arguments"]["signals"], [s])
        grant = dict(id="office", kind="gateway", enabled=True,
                     signals=[{k:v for k,v in self.item.items() if k != "alias"}])
        cfg, adapters = dict(mounts=[self.cfg]), dict(adapters=[grant], listenPort=1)
        gm.validate_grants(cfg, adapters)
        grant["signals"][0]["staleMilliseconds"] += 1
        with self.assertRaises(ValueError):
            gm.validate_grants(cfg, adapters)
        with patch.object(gm, "post", side_effect=RecursionError), patch.object(gm.Publisher,"flush"):
            self.assertEqual(gm.Mount(self.me, self.cfg).poll()["status"], "offline")

    def test_hierarchy_and_loop_guard(self):
        second = dict(self.cfg, gatewayId=self.other, parentId=self.child, adapterId="nested")
        self.assertEqual(len(gm.levels(dict(mounts=[self.cfg, second]), self.me)), 2)
        for rows in ([self.cfg, self.cfg], [second], [dict(self.cfg, gatewayId=self.me)], [self.cfg, dict(second, adapterId="office")]):
            with self.assertRaises(ValueError):
                gm.levels(dict(mounts=rows), self.me)

    def test_real_http_lifetime_recovery_and_parent_failure(self):
        with gm.HTTPServer(("127.0.0.1", 0), gm.Handler) as server, patch.object(gm, "subscriptions", return_value=[self.sample]):
            server.grant = gm.Export(self.config, self.child)
            self.cfg["source"]["url"] = "http://127.0.0.1:%d/mount" % server.server_port
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                m = gm.Mount(self.me, self.cfg)
                with patch.object(m.publisher, "flush"), patch.object(m.publisher, "put") as put:
                    self.assertEqual(m.poll()["status"], "online")
                    self.assertEqual(put.call_args.args[1], 72)
                    self.assertGreater(gm.time.time()-put.call_args.args[2], 2.1)
                    m.poll()
                    self.assertEqual(put.call_count, 1)
                    self.assertEqual(m.poll(False)["status"], "unknown")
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
        m.consume(data, 3000)
        self.assertFalse(next(iter(m.publisher.pending.values()))[1]["valid"])
