"""S3 link through real TLS, FCS RPC and the existing gateway mount collector."""
import copy
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/gateway-adapters"))
from common import load, receive_exact
import gateway_mount as gm
import terminal_gateway as tg


class Terminal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.host, self.grants, self.policy = [
            load(ROOT / f"deploy/adapters/terminal-{name}.example.json")
            for name in ("host", "grant", "collect")]
        self.route = self.policy["mounts"][0]
        self.parent = self.route["parentId"]
        self.child = self.route["gatewayId"]
        (self.directory / "gateway.id").write_text(self.parent)

        def write(name, token):
            path = self.directory / name
            path.write_text(token * 64)
            return str(path)

        self.host["tokenFile"] = write("terminal.token", "a")
        self.route["source"]["tokenFile"] = self.host["mount"]["tokenFile"] = write("loop.token", "b")
        self.route["endpoint"]["tokenFile"] = write("producer.token", "c")
        self.host["gateway"]["tokenFile"] = write("gateway.token", "d")
        self.host["enabled"] = True
        self.grants["adapters"][0]["enabled"] = True
        self.auth, self.local = "Bearer " + "a" * 64, "Bearer " + "b" * 64
        self.request = dict(source=self.child, peer=self.parent)
        self.sample = dict(alias="desk", signalId="illuminance", valueType="number",
                           unit="lx", value=120.5, ageMs=501, sequence=31)
        self.body = dict(protocol="fcs-terminal/1", gatewayId=self.child, parentId=self.parent,
                         bootId="f"*32, sequence=1, muted=False, modules=["display", "touch", "microphone", "speaker"],
                         samples=[self.sample])
        self.source = dict(deviceId="c3-REPLACE", sensorId="ambient-01", signalId="illuminance",
                           value=72, sequence=15, uptimeMs=234, valueType="number", unit="lx",
                           status="ready", valid=True, fresh=True, sampleAgeMilliseconds=120,
                           maxAgeMilliseconds=5000)

    def link(self):
        return tg.Link(self.directory, self.host)

    def offline(self):
        self.host["exports"] = []
        del self.host["gateway"]
        return self.link()

    def sync(self, link, **updates):
        return link.sync(dict(self.body, **updates), self.auth, time.monotonic())

    def test_default_deny_credentials_and_policy(self):
        for cfg in (dict(enabled=False), dict(gatewayId=self.parent),
                    dict(tokenFile=self.host["gateway"]["tokenFile"]),
                    dict(tokenFile=self.host["mount"]["tokenFile"]),
                    dict(exports=[dict(self.host["exports"][0], deviceId="ext-x-hidden")]),
                    dict(exports=[dict(self.host["exports"][0], alias="desk")]),
                    dict(imports=[dict(alias="mic", signalId="audio")]),
                    dict(exports=[dict(self.host["exports"][0], alias="muted")]),
                    dict(listen=dict(self.host["listen"], address="0.0.0.0"))):
            with self.assertRaises(ValueError):
                tg.Link(self.directory, dict(self.host, **cfg))
        link = self.offline()
        for auth in [self.local, "Bearer "+"d"*64, self.auth.upper(), ""]:
            with self.assertRaises(ValueError):
                link.sync(self.body, auth, time.monotonic())
        with self.assertRaises(ValueError):
            link.read(self.request, self.local)  # No valid heartbeat yet.
        self.assertFalse(self.sync(link)["voice"])
        with self.assertRaises(ValueError):
            link.read(self.request, self.auth)
        with self.assertRaises(ValueError):
            link.read(dict(self.request, command="wol"), self.local)
        Path(self.host["tokenFile"]).unlink()
        with self.assertRaises(OSError):
            link.read(self.request, self.local)
        Path(self.host["tokenFile"]).write_text("0"*64)
        with self.assertRaises(ValueError):
            self.link()

    def test_sensor_types_and_jitter_preserve_observation_stamp(self):
        samples = [
            dict(self.sample, alias="freezer", signalId="temperature", unit="Cel", value=-60),
            dict(self.sample, alias="bath", signalId="humidity", unit="%", value=75.5),
            dict(self.sample, alias="front", signalId="closed", valueType="boolean", unit="1", value=False),
            dict(self.sample, alias="entry", signalId="motion", valueType="boolean", unit="1", value=True),
        ]
        self.host["imports"] = [{k: item[k] for k in ("alias", "signalId")} for item in samples]
        self.host["mount"]["status"] = []
        link = self.offline()
        for index, bad in enumerate((-101, 101, 0, "true")):
            rows = list(samples)
            rows[index] = dict(rows[index], value=bad)
            with self.assertRaises(ValueError):
                self.sync(link, samples=rows)
        self.sync(link, samples=samples)
        first = link.read(self.request, self.local)["data"]
        self.assertEqual([r["value"] for r in first], [-60, 75.5, False, True])
        self.sync(link, sequence=2, samples=[dict(r, ageMs=3000) for r in samples])
        second = link.read(self.request, self.local)["data"]
        self.assertEqual([r["uptimeMs"] for r in first], [r["uptimeMs"] for r in second])
        self.assertGreaterEqual(second[0]["sampleAgeMilliseconds"], 3000)
        self.sync(link, sequence=3, samples=[dict(r, ageMs=5000) for r in samples])
        self.assertFalse(any(r["valid"] for r in link.read(self.request, self.local)["data"]))

    def test_atomic_validation_replay_expiry_and_boot(self):
        link = self.offline()
        for cfg in (dict(parentId=self.child), dict(gatewayId=self.parent), dict(protocol="fcs-control"),
                    dict(command="wol"), dict(sequence=True), dict(muted=1), dict(modules=["mic"]),
                    dict(modules=["display", "display"]), dict(samples=[self.sample] * 2),
                    *[dict(samples=[dict(self.sample, **row)]) for row in
                      (dict(alias="other"), dict(unit="Cel"), dict(value=True), dict(value=-1),
                       dict(value=float("nan")), dict(value=210000), dict(signalId="temperature"),
                       dict(ageMs=-10), dict(sourceId="other"), dict(sequence=True))]):
            with self.assertRaises(ValueError):
                self.sync(link, **cfg)
        self.sync(link)
        self.assertEqual(link.seq, 1)
        with self.assertRaises(ValueError):
            self.sync(link)
        with self.assertRaises(ValueError):
            self.sync(link, sequence=2, samples=[dict(self.sample, value=123)])
        self.sync(link, sequence=2, samples=[dict(self.sample, ageMs=0)])
        first = lambda: link.read(self.request, self.local)["data"][0]
        self.assertGreaterEqual(first()["sampleAgeMilliseconds"], 500)
        self.sync(link, sequence=3, samples=[])
        self.assertFalse(first()["valid"])
        self.sync(link, sequence=4)
        self.assertFalse(first()["valid"])
        self.sync(link, bootId="2"*32)
        self.assertTrue(first()["valid"])
        with self.assertRaises(ValueError):
            self.sync(link, sequence=5)
        with patch.object(tg.time, "monotonic", return_value=link.last+6):
            self.assertFalse(first()["valid"])
        with patch.object(tg.time, "monotonic", return_value=link.last+16):
            with self.assertRaises(ValueError):
                first()

    def test_c3_export_cannot_follow_another_reader_or_owner(self):
        policy = self.host["exports"][0]
        policy["deviceId"] = "c3-bh1750-001122334455"
        with self.assertRaises(ValueError):
            self.link()
        policy.update(ownershipId="1"*32, readerId="2"*32)
        link = self.link()
        self.assertEqual(set(link.selectors[0]), set(gm.KEY))
        row = dict(self.source, **policy, storageAllowed=True, uploadAllowed=True)
        with patch.object(gm, "subscriptions") as read:
            read.return_value = [row]
            sample, = link._project()
            self.assertEqual(sample["value"], 72)
            self.assertFalse(set(sample) & {"ownershipId", "readerId", "deviceId"})
            for change in (dict(ownershipId="3"*32), dict(readerId="4"*32),
                           dict(storageAllowed=False), dict(uploadAllowed=1)):
                read.return_value = [dict(row, **change)]
                self.assertEqual(link._project(), [])

    def test_summary_only_and_revocation_during_read(self):
        del self.host["mount"]
        self.host["imports"] = []
        link = self.link()
        for change in (dict(valid=False), dict(fresh=False), dict(sampleAgeMilliseconds=5000),
                       dict(maxAgeMilliseconds=4999), dict(unit="K"), dict(status="stale")):
            with patch.object(gm, "subscriptions", return_value=[dict(self.source, **change)]):
                self.assertEqual(self.sync(link, samples=[], sequence=link.seq+1)["samples"], [])
        with patch.object(gm, "subscriptions", side_effect=OSError()):
            self.assertEqual(self.sync(link, samples=[], sequence=link.seq+1)["samples"], [])

        def revoke(*_):
            Path(self.host["tokenFile"]).write_text("9"*64)
            return [self.source]

        with patch.object(gm, "subscriptions", side_effect=revoke), self.assertRaises(ValueError):
            self.sync(link, samples=[], sequence=link.seq+1)

    def test_voice_bound_to_current_unmuted_lease_only(self):
        link = self.offline()
        fake = link.assistant = Mock()
        fake.respond.return_value = dict(text="OK", audio="")
        audio = bytes(6400)

        def speak(n, pcm=audio):
            return link.voice(pcm, self.auth, self.body["bootId"], str(n))

        self.assertFalse(self.sync(link, muted=True)["voice"])
        with self.assertRaises(ValueError):
            speak(1)
        self.assertTrue(self.sync(link, sequence=2)["voice"])
        for pcm in [audio[:2], audio+b"x", bytes(160002)]:
            with self.assertRaises(ValueError):
                speak(2, pcm)
        with self.assertRaises(ValueError):
            speak(1)
        with patch.object(tg.time, "monotonic", return_value=link.last+16), self.assertRaises(ValueError):
            speak(2)
        fake.respond.assert_not_called()
        self.assertEqual(speak(2), fake.respond.return_value)
        self.assertEqual([x["alias"] for x in fake.respond.call_args.args[1]], ["desk"])
        with self.assertRaises(ValueError):
            speak(2)
        self.sync(link, sequence=3)

        def interrupt(*_):
            self.sync(link, sequence=4, muted=True)
            self.sync(link, sequence=5)
            return fake.respond.return_value

        fake.respond.side_effect = interrupt
        with self.assertRaises(ValueError):
            speak(3)

    def serve(self, server):
        t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        t.start()
        self.addCleanup(server.server_close)
        self.addCleanup(t.join, 2)
        self.addCleanup(server.shutdown)
        return server.server_port

    @unittest.skipUnless(shutil.which("openssl"), "Requires openssl CLI to generate an ephemeral test certificate")
    def test_live_tls_to_mount_to_gateway_and_fixed_upstream(self):
        calls = []
        sample = self.source

        class Rpc(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                calls.append((self.headers["Authorization"], json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                raw = json.dumps(dict(protocol="fcs-gateway/1", subscriptionProtocol="fcs-subscription/1",
                                      samples=[sample])).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        host = "127.0.0.1"
        port = self.serve(HTTPServer((host, 0), Rpc))
        self.host["gateway"]["url"] = f"http://{host}:{port}/rpc"
        cert, key = [str(self.directory / f) for f in ("test.crt","test.key")]
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", key, "-out", cert], check=True, capture_output=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        client = ssl.create_default_context(cafile=cert)
        link = self.link()
        link.assistant = Mock()
        link.assistant.respond.return_value = dict(text="Measured", audio="")
        port = self.serve(tg.Server((host, 0), link, tls))
        mountport = self.serve(tg.Server((host, 0), link, None))
        self.route["source"]["url"] = f"http://{host}:{mountport}/mount"

        def post(path, raw, auth=None, ctype="application/json", extra=None):
            con = http.client.HTTPSConnection(host, port, context=client, timeout=3)
            try:
                con.request("POST", path, raw, {"Authorization": auth or self.auth,
                                                "Content-Type": ctype, **(extra or {})})
                response = con.getresponse()
                payload = response.read()
                self.assertEqual(len(payload), int(response.headers["Content-Length"]))
                return response.status, json.loads(payload)
            finally:
                con.close()

        data = json.dumps(self.body)
        for raw in (data.replace("{", '{"muted":true,', 1), data+" "*5000, b"{"):
            self.assertEqual(post("/v1/sync", raw), (403, {}))
        self.assertEqual(post("/v1/sync", data, self.local)[0], 403)
        self.assertEqual(post("/mount", data)[0], 403)
        self.assertEqual(post("/v1/control", data)[0], 403)
        status, response = post("/v1/sync", data)
        self.assertEqual(status, 200)
        self.assertEqual(response["samples"], [dict(self.sample, alias="hall", ageMs=120, sequence=15, value=72)])
        self.assertNotIn("c3-REPLACE", json.dumps(response))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "Bearer "+"d"*64)
        self.assertEqual(calls[0][1]["operation"], "subscriptions.read")
        self.assertEqual(calls[0][1]["arguments"]["signals"], [{k:self.source[k] for k in gm.KEY}])
        args = ("/v1/voice", bytes(6400), self.auth, "application/octet-stream",
                {"X-FCS-Sequence": "1", "X-FCS-Boot": self.body["bootId"]})
        self.assertEqual(post(*args), (200, link.assistant.respond.return_value))
        self.assertEqual([r["alias"] for r in link.assistant.respond.call_args.args[1]], ["desk", "hall"])
        self.assertEqual(post(*args)[0], 403)
        with socket.socket() as listener:
            listener.bind((host, 0))
            listener.listen(1)
            listener.settimeout(3)
            self.grants["listenPort"] = self.route["endpoint"]["port"] = listener.getsockname()[1]
            gm.validate_grants(self.policy, self.grants)
            route = gm.routes(self.directory, self.parent, self.policy)[0]
            published = []

            def accept():
                with listener.accept()[0] as conn:
                    conn.settimeout(2)
                    length, = struct.unpack("!I", receive_exact(conn, 4))
                    published.append(json.loads(receive_exact(conn, length)))
                    conn.sendall(struct.pack("!I", 11)+b'{"ok":true}')

            output = threading.Thread(target=accept, daemon=True)
            output.start()
            state = route.mount.poll()
            output.join(3)
        self.assertEqual((state["status"],state["gatewayId"],state["parentId"]), ("online",self.child,self.parent))
        batch, = published
        self.assertEqual((batch["adapterId"],batch["token"]), ("terminal","c"*64))
        self.assertEqual([r["value"] for r in batch["data"]], [120.5, False, True, True, True, True])
        self.assertEqual(batch["data"][0]["deviceId"], "ext-terminal-desk")
        self.assertNotIn("audio", json.dumps(batch))
        self.assertNotIn("a"*64, json.dumps(batch))
