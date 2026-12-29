"""Exercise the USB wire format and provisioning rules without pyserial or a board."""
from contextlib import redirect_stdout, redirect_stderr
import hmac
import io
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples/fcs-terminal"
sys.path.insert(0, str(ROOT / "tools/gateway-adapters"))
import terminal_usb as usb

DEVICE = "s3-010203040506"
GATEWAY = "gw-" + "3" * 32
MANAGER = b"C" * 32
ACTIONS = ["operations.list", "node.info", "terminal.info"]


def operations():
    result = []
    for name in ACTIONS + ["gateway.snapshot", "terminal.chime", "terminal.mute", "terminal.configure", "terminal.reset"]:
        write = name not in ACTIONS and name != "gateway.snapshot"
        params = []
        if name == "terminal.configure":
            params.append(dict(name="configuration", type="object", required=True))
        if name == "terminal.reset":
            params.append(dict(name="confirm", type="string", required=True))
        if write:
            params.append(dict(name="deviceId", type="string", required=True))
        result.append(dict(id=name, state="available", scope="device", access="write" if write else "read",
                           transports=["usb"] if name.startswith("terminal.") else ["usb", "lan"], parameters=params))
    return result


class Port:
    def __init__(self):
        self.device = DEVICE
        self.actions = operations()
        self.profile = dict(protocol="fcs-terminal/1", gatewayId=GATEWAY, role="standalone", online=False,
                            managerRequired=True, resetRequired=False, managerChallenge="b" * 32,
                            muted=True, localCount=1, wifi=True, storageReady=True, modules=[
                                dict(usb.load(EXAMPLES / (name + ".fcsmodule")), direction=direction,
                                     enabled=True, ready=True)
                                for name, direction in (("display", "out"), ("touch", "in"),
                                                        ("microphone", "in"), ("speaker", "out"))])
        self.hardware = dict(model="esp32-s3-box-3", revision="box3")
        self.sent = []
        self.pending = []
        self.closed = False
        self.fault = None

    def enable_archive(self):
        self.actions.append(dict(id="sensors.list", state="available", scope="device", access="read",
                                 transports=["usb", "lan"], parameters=[]))
        for op in ("archive", "unarchive"):
            params = [dict(name="deviceId", type="string", required=True)]
            if op == "archive":
                params.append(dict(name="configuration", type="object", required=True))
            self.actions.append(dict(id="terminal." + op, state="available", scope="device", access="write",
                                     transports=["usb"], parameters=params))
        self.profile.update(archiveEnabled=True, archiveSensor="desk", archivePending=2, archiveThrough=1770000000,
                            archiveStatus="backoff", archiveFailures=1, archiveDropped=0)

    def enable_history(self):
        self.actions.append(dict(id="terminal.history", state="available", scope="device", access="read",
                                 transports=["usb"], parameters=[
                                     dict(name=name, type=kind, required=name == "sensorId")
                                     for name, kind in (("sensorId", "string"), ("limit", "integer"),
                                                        ("bootId", "string"), ("beforeMs", "integer"))]))
        self.profile.update(historyReady=True, parentCircuit="open", parentFailures=4, retryInMs=8000)
        self.history = dict(protocol="fcs-terminal-history/1", bootId="b"*32, sensorId="desk",
                            signalId="illuminance", unit="lx", valueType="number", timebase="uptime_ms",
                            uptimeMs=62000, bucketMs=60000, capacity=60, nextBeforeMs=60000,
                            buckets=[dict(startMs=60000, closed=False, count=2, firstSequence=12,
                                          lastSequence=13, min=10, max=20, avg=15, last=20)])

    def close(self):
        self.closed = True

    def write(self, wire):
        assert len(wire) <= 8192 and re.fullmatch(rb'FC [a-f0-9]{32} (?:@[0-9a-f]{64}:)?\{[^\n\r]*\}\n', wire)
        _, rid, body = wire.split(b" ", 2)
        signed = body.startswith(b"@")
        if signed:
            proof, body = body[1:].split(b":", 1)
            prefix = ("S3\n" + self.profile["gatewayId"] + "\n" + self.profile["managerChallenge"] + "\n").encode()
            expected = hmac.digest(MANAGER, prefix + rid + b"\n" + body[:-1], "sha256")
            assert hmac.compare_digest(proof, expected.hex().encode())
            self.profile["managerChallenge"] = ""
        request = json.loads(body)
        assert set(request) == {"operation", "arguments"}
        op = request["operation"]
        assert signed == (op not in ACTIONS + ["terminal.mute", "terminal.chime", "terminal.reset"]
                          and self.profile["managerRequired"])
        self.sent.append((op, request["arguments"]))
        reply = dict(protocol="fcs-node/2", deviceId=self.device, requestId=rid.decode(), ok=True)
        if op == "operations.list":
            reply.update(operations=self.actions)
        elif op == "node.info":
            reply.update(device=dict(id=self.device, model="esp32-s3-box-3"), hardware=self.hardware,
                         software=dict(version="fcs-s3/1", nodeApiVersion=2),
                         extensions={"fcs.terminal": self.profile})
        elif op == "terminal.info":
            self.profile["managerChallenge"] = secrets.token_hex(16)
            reply.update(extensions={"fcs.terminal": self.profile})
        elif op == "terminal.history":
            if self.fault == "reboot":
                reply.update(ok=False, error={"code": "boot_changed"})
            else:
                reply.update(extensions={"fcs.history": self.history})
        elif op == "sensors.list":
            reply.update(sensors=[dict(id=alias, signals=[dict(id="illuminance", unit="lx", readable=True)])
                                  for alias in ("desk", "hall")])
        elif op == "gateway.snapshot":
            reply.update(data=[dict(sensorId="desk", signalId="illuminance", unit="lx", valid=True, fresh=True,
                                    value=10.5, status="ready", extensions={"fcs.terminal": {"ageMs": 50}}),
                               dict(sensorId="hall", signalId="motion", unit="1", valid=True, fresh=False,
                                    value=True, status="cached")])
        elif self.fault == "partial":
            return len(wire) - 1
        elif self.fault == "reject":
            reply.update(ok=False, error=request)
        elif self.fault == "lost":
            return len(wire)
        else:
            reply.update(untrusted=request)
        # Simulate a boot line, stale reply and short reads.
        line = json.dumps(reply).encode() + b"\n"
        self.pending.extend([b"BOOT\n", b'{"requestId":"stale"}\n', line[:30], line[30:]])
        return len(wire)

    def read_until(self, delimiter, size):
        return self.pending.pop(0) if self.pending else b""


class TestUSB(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.password = self.path / "wifi"
        self.password.write_bytes((" " + secrets.token_hex(12) + " \r\n").encode())
        self.password_args = ["--password-file", str(self.password)]
        self.id_args = ["--device-id", DEVICE]
        self.profile = EXAMPLES / "standalone.example.json"
        self.manager = self.path / (GATEWAY + ".key")
        self.manager.write_text(MANAGER.hex())
        self.manager.chmod(0o600)
        self.reader = self.path / "reader.json"
        self.grant = dict(version=1, deviceId="c3-REPLACE", ownershipId="a" * 32, readerId="b" * 32,
                          readKey=secrets.token_hex(32), upload=True)
        self.reader.write_text(json.dumps(self.grant))
        self.reader.chmod(0o600)
        self.reader_args = ["--reader", str(self.reader)]
        self.config = [*self.id_args, "configure", str(self.profile), *self.password_args, *self.reader_args]
        self.port = Port()

    def invoke(self, *args, ok=True):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(usb, "open_port", return_value=self.port), redirect_stdout(out), redirect_stderr(err):
            code = usb.main(["--port", "COM8", "--manager-dir", str(self.path), *args])
        self.assertEqual(code, 0 if ok else 1, err.getvalue())
        self.assertNotIn(self.password.read_text().strip(), out.getvalue() + err.getvalue())
        self.assertNotIn(self.grant["readKey"], out.getvalue() + err.getvalue())
        if self.manager.exists():
            self.assertNotIn(self.manager.read_text(), out.getvalue() + err.getvalue())
        return json.loads(out.getvalue()) if ok else err.getvalue()

    def test_status_and_read(self):
        status = self.invoke("status")
        self.assertTrue(status["storageReady"] and status["wifi"] and status["modules"]["display"]["ready"])
        self.assertEqual(status["gatewayId"], GATEWAY)
        self.assertTrue(self.port.closed)
        self.assertEqual(self.port.sent, [(name, {}) for name in ACTIONS])
        self.port = Port()
        data = self.invoke("read")["data"]
        self.assertEqual(data["desk"]["value"], 10.5)
        self.assertIsNone(data["hall"]["value"])
        self.assertEqual(self.port.sent[-1], ("gateway.snapshot", {}))

    def test_archive_selection_redaction_and_disable(self):
        grant = dict(protocol="fcs-archive/1", origin="https://archive.example.com", stream="ambient_1",
                     id="5b33457d-bbb2-4895-840b-e725d08c0c9f", unit="lx", period=60, token=secrets.token_hex(32))
        path = self.path / "archive.json"
        path.write_text(json.dumps(grant))
        flags = ["--grant", str(path), "--time-host", "clock.home.arpa", "--confirm-upload"]
        args = [*self.id_args, "archive", "desk", *flags]
        self.invoke(*args, ok=False)  # older board
        self.port.enable_archive()
        self.port.profile["token"] = grant["token"]
        status = self.invoke("status")
        self.assertEqual(status["archiveStatus"], "backoff")
        self.assertNotIn(grant["token"], str(status))
        self.assertEqual(self.invoke(*args), dict(deviceId=DEVICE, accepted="archive"))
        self.assertEqual(self.port.sent[-1], ("terminal.archive", dict(deviceId=DEVICE, configuration=dict(
            sensorId="desk", timeHost="clock.home.arpa", grant=grant))))
        self.port.fault = "reject"
        self.assertNotIn(grant["token"], self.invoke(*args, ok=False))
        self.port.fault = None
        self.assertEqual(self.invoke(*self.id_args, "unarchive")["accepted"], "unarchive")
        self.assertEqual(self.port.sent[-1], ("terminal.unarchive", {"deviceId": DEVICE}))
        self.port.sent.clear()
        self.invoke(*self.id_args, "archive", "hall", *flags, ok=False)  # imported
        self.invoke(*args[2:], ok=False)  # missing device ID
        for changes in (dict(period=True), dict(period=1), dict(unit="Cel"), dict(token="0"*64),
                        dict(stream="bad.alias"), dict(origin="http://test.example"), dict(extra=True),
                        dict(origin="https://user@archive.example"), dict(origin="https://host.example/path")):
            path.write_text(json.dumps(dict(grant, **changes)))
            self.assertNotIn(grant["token"], self.invoke(*args, ok=False))
        self.assertFalse(any(op == "terminal.archive" for op, _ in self.port.sent))

    def test_history_is_optional_and_usb_read_only(self):
        self.assertNotIn("historyReady", self.invoke("status"))
        self.assertIn("No USB history", self.invoke("history", "desk", ok=False))
        self.port = Port()
        self.port.enable_history()
        state = self.invoke("status")
        self.assertTrue(state["historyReady"])
        self.assertEqual((state["parentCircuit"], state["parentFailures"], state["retryInMs"]), ("open", 4, 8000))
        result = self.invoke(*self.id_args, "history", "desk", "--limit", "1")
        self.assertEqual(result, {"deviceId": DEVICE, "history": self.port.history})
        self.assertEqual(self.port.sent[-1], ("terminal.history", {"sensorId": "desk", "limit": 1}))
        page = self.port.history
        before = page.pop("nextBeforeMs")
        page["buckets"][0].update(startMs=0, closed=True, firstSequence=10, lastSequence=11)
        self.assertEqual(self.invoke("history", "desk", "--before-ms", str(before), "--boot-id",
                                     page["bootId"])["history"], page)
        self.assertEqual(self.port.sent[-1], ("terminal.history", dict(sensorId="desk", limit=8,
                                                                       bootId=page["bootId"], beforeMs=60000)))
        self.port.fault = "reboot"
        self.assertIn("restarted", self.invoke("history", "desk", "--before-ms", str(before),
                                              "--boot-id", page["bootId"], ok=False))
        self.assertTrue(self.port.closed)

    def test_boolean_history_no_fake_numeric_average(self):
        self.port.enable_history()
        del self.port.history["nextBeforeMs"]
        self.port.history.update(signalId="motion", unit="1", valueType="boolean", buckets=[
            dict(startMs=0, closed=True, count=5, firstSequence=1, lastSequence=5, last=True, trueCount=4)])
        self.assertEqual(self.invoke("history", "desk")["history"]["buckets"][0]["trueCount"], 4)
        self.port.history["buckets"][0]["trueCount"] = 6
        self.invoke("history", "desk", ok=False)

    def test_history_does_not_trust_unknown_fields_windows_or_capabilities(self):
        for extra in (["--limit", "9"], ["--before-ms", "60000"], ["--boot-id", "b"*32],
                      ["--before-ms", "333", "--boot-id", "b"*32]):
            self.invoke("history", "desk", *extra, ok=False)
            self.assertEqual(self.port.sent, [])
        for fault in ("transport", "required", "access", "memory", "wait", "state"):
            self.port = Port()
            self.port.enable_history()
            op = self.port.actions[-1]
            if fault == "transport":
                op["transports"].append("lan")
            if fault == "required":
                op["parameters"][1]["required"] = True
            if fault == "access":
                op["access"] = "write"
            if fault == "memory":
                self.port.profile["historyReady"] = False
            if fault == "wait":
                self.port.profile["retryInMs"] = 60001
            if fault == "state":
                self.port.profile["parentCircuit"] = self.password.read_text().strip()
            self.invoke("history", "desk", ok=False)
            self.assertTrue(all(op in ACTIONS for op, _ in self.port.sent))
        for change in (dict(sensorId="other"), dict(bootId="x"), dict(timebase="utc"),
                       dict(token=self.password.read_text().strip()), dict(nextBeforeMs=0)):
            self.port = Port()
            self.port.enable_history()
            self.port.history.update(change)
            self.invoke("history", "desk", "--limit", "1", ok=False)
        for change in (dict(count=0), dict(last=True), dict(avg=50), dict(startMs=0),
                       dict(closed=True), dict(startMs=120000)):
            self.port = Port()
            self.port.enable_history()
            self.port.history["buckets"][0].update(change)
            self.invoke("history", "desk", "--limit", "1", ok=False)

    def test_io_schema_matches_driver_table_and_examples(self):
        schema = usb.load(EXAMPLES / "io.schema.json")
        specs = [usb.io_spec(name) for name in sorted(usb.MODULES)]
        self.assertEqual(schema["enum"], specs)
        self.assertEqual([usb.load(path) for path in sorted(EXAMPLES.glob("*.fcsmodule"))], specs)
        for filename in ("desk.example.json", "standalone.example.json"):
            self.assertEqual(sorted(usb.load(EXAMPLES / filename)["modules"], key=lambda x: x["id"]), specs)

    def test_standalone_and_modules(self):
        self.invoke(*self.config, "--module", str(EXAMPLES / "display.fcsmodule"),
                    "--module", str(EXAMPLES / "speaker.fcsmodule"))
        op, args = self.port.sent[-1]
        self.assertEqual((op, args["deviceId"]), ("terminal.configure", DEVICE))
        config = args["configuration"]
        self.assertEqual(config["password"], self.password.read_text().rstrip("\n"))
        self.assertEqual([m["id"] for m in config["modules"]], ["display", "speaker"])
        self.assertIsNone(config["parent"])
        self.assertFalse(config["children"][0]["share"])
        self.assertFalse(config["children"][0]["lan"])
        self.assertEqual(config["manager"], "keep")
        self.assertEqual(config["children"][0]["reader"]["readerId"], self.grant["readerId"])
        self.assertEqual(len(self.port.sent), 5)

    def test_takeover_requires_erase_and_never_reuses_credentials(self):
        self.manager.unlink()
        self.port.enable_history()
        for args in (["read"], ["history", "desk"], self.config, [*self.id_args, "unarchive"]):
            self.invoke(*args, ok=False)
        self.assertTrue(all(op in ACTIONS for op, _ in self.port.sent))
        self.assertEqual(self.invoke(*self.id_args, "reset", "--confirm-reset")["accepted"], "reset")
        self.port.profile.update(managerRequired=False, resetRequired=True)
        self.invoke(*self.config, ok=False)
        self.assertFalse(self.manager.exists())
        self.port.profile.update(resetRequired=False)
        self.invoke(*self.config)
        manager = self.port.sent[-1][1]["configuration"]["manager"]
        self.assertRegex(manager, r"^[a-f0-9]{64}$")
        self.assertEqual(manager, self.manager.read_text())
        self.invoke(*self.config, ok=False)  # refuses to reuse this key on a blank or impersonated board

    def test_reader_only_grant_per_c3(self):
        self.invoke(*self.config[:-2], ok=False)
        self.invoke(*self.config, *self.reader_args, ok=False)
        for change in (dict(ownerKey="c" * 64), dict(version=True), dict(deviceId="other"),
                       dict(upload=1), dict(ownershipId="1" * 31), dict(readerId="Z" * 32), dict(readKey="0" * 64)):
            self.reader.write_text(json.dumps(dict(self.grant, **change)))
            self.invoke(*self.config, ok=False)
        self.reader.write_text(json.dumps(dict(self.grant, upload=False)))
        path = self.path / "config.json"
        for public in ("lan", "share"):
            profile = usb.load(self.profile)
            profile["children"][0][public] = True
            path.write_text(json.dumps(profile))
            self.invoke(*self.id_args, "configure", str(path), *self.password_args, *self.reader_args, ok=False)
        self.assertTrue(all(op in ACTIONS for op, _ in self.port.sent))
        self.invoke(*self.config)
        self.assertFalse(self.port.sent[-1][1]["configuration"]["children"][0]["reader"]["upload"])

    def test_getpass_and_diagnostics(self):
        with patch.object(usb.getpass, "getpass", return_value=self.password.read_text().strip()) as prompt:
            self.invoke(*self.id_args, "configure", str(self.profile), *self.reader_args)
            prompt.assert_called_once()
        for action in ("mute", "chime", "reset"):
            self.port = Port()
            extra = ["--confirm-reset"] if action == "reset" else []
            self.invoke(*self.id_args, action, *extra)
            args = {"deviceId": DEVICE}
            if extra:
                args["confirm"] = "RESET FCS S3"
            self.assertEqual(self.port.sent[-1], ("terminal." + action, args))
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.invoke(*self.id_args, "reset")

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL required for PEM fixture")
    def test_host_pair_and_separate_credentials(self):
        cert = self.path / "ca.crt"
        subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                        "-subj", "/CN=terminal.test", "-keyout", str(self.path / "ca.key"), "-out", str(cert)],
                       check=True, capture_output=True)
        token = self.path / "token"
        token.write_text(secrets.token_hex(32))
        cmd = [*self.id_args, "configure", str(EXAMPLES / "desk.example.json"), *self.password_args,
               *self.reader_args, "--ca-file", str(cert), "--token-file", str(token)]
        result = self.invoke(*cmd)
        self.assertNotIn(token.read_text(), json.dumps(result))
        cfg = self.port.sent[-1][1]["configuration"]
        host = usb.load(ROOT / "deploy/adapters/terminal-host.example.json")
        route = usb.load(ROOT / "deploy/adapters/terminal-collect.example.json")["mounts"][0]
        self.assertEqual(cfg["parent"]["token"], token.read_text())
        self.assertEqual(cfg["parent"]["ca"], cert.read_text())
        self.assertEqual(cfg["parent"]["id"], route["parentId"])
        self.assertEqual(cfg["parent"]["port"], host["listen"]["port"])
        self.assertEqual(cfg["parent"]["imports"][0]["alias"], host["exports"][0]["alias"])
        self.assertEqual(cfg["children"][0]["alias"], host["imports"][0]["alias"])
        self.assertTrue(cfg["children"][0]["share"])
        self.assertFalse(cfg["parent"]["voice"])
        token.write_text("0" * 64)
        self.assertIn("Invalid terminal token", self.invoke(*cmd, ok=False))
        cert.write_text((self.path / "ca.key").read_text())
        self.assertIn("PEM CA", self.invoke(*cmd, ok=False))

    def test_no_writes_on_non_terminal_or_unavailable_operation(self):
        for fault in ("C3", "wrong id", "other board", "bad driver", "no storage", "duplicate", "no usb",
                      "old parameter", "unavailable"):
            with self.subTest(fault=fault):
                self.port = Port()
                operation = self.port.actions[-2]
                if fault == "C3":
                    self.port.device = "c3-010203040506"
                if fault == "wrong id":
                    self.port.device = "s3-010203040507"
                if fault == "other board":
                    self.port.hardware["revision"] = "box2"
                if fault == "bad driver":
                    self.port.profile["modules"][0]["driver"] = "unknown"
                if fault == "no storage":
                    self.port.profile["storageReady"] = False
                if fault == "duplicate":
                    self.port.actions.append(operation)
                if fault == "no usb":
                    operation["transports"] = ["lan"]
                if fault == "old parameter":
                    operation["parameters"][0]["type"] = "string"
                if fault == "unavailable":
                    operation["state"] = "disabled"
                self.invoke(*self.config, ok=False)
                self.assertTrue(all(op in ACTIONS for op, _ in self.port.sent))

    def test_no_implicit_target_or_network_serial(self):
        for action in ("chime", "mute", "reset", "configure"):
            extra = {"reset": ["--confirm-reset"], "configure": [str(self.profile)]}.get(action, [])
            self.invoke(action, *extra, ok=False)
            self.assertEqual(self.port.sent, [])
        for port in ("socket://127.0.0.1:1234", "COM8/other", "/tmp/output"):
            with self.assertRaises(usb.SetupError):
                usb.open_port(port)

    def test_reject_bad_config_and_executable_profile(self):
        path = self.path / "bad.json"
        for fault in ("inline", "password", "public", "bad alias", "duplicate", "requires touch", "wrong port",
                      "duplicate key", "wrong protocol", "unknown", "wrong ip"):
            with self.subTest(fault=fault):
                self.port = Port()
                config = usb.load(self.profile)
                child, module = config["children"][0], config["modules"][0]
                if fault == "inline":
                    module["script"] = "print()"
                if fault == "password":
                    config["password"] = "inline"
                if fault == "public":
                    child["ip"] = "203.0.113.5"
                if fault == "bad alias":
                    child["alias"] = "muted"
                if fault == "duplicate":
                    config["children"].append(dict(child, alias="second"))
                if fault == "requires touch":
                    config["modules"].pop(1)
                if fault == "wrong port":
                    module["port"] = "dac"
                if fault == "wrong protocol":
                    module["protocol"] = "fcs-module/1"
                if fault == "unknown":
                    child["signalId"] = "other"
                if fault == "wrong ip":
                    config["children"].append(dict(child, alias="other", signalId="motion", ip="10.0.0.9"))
                text = json.dumps(config)
                if fault == "duplicate key":
                    text = '{"ssid":"other",' + text[1:]
                path.write_text(text)
                self.invoke(*self.id_args, "configure", str(path), *self.password_args, *self.reader_args, ok=False)
                self.assertEqual(len(self.port.sent), 3)

    def test_no_mutation_retries_on_rejection_short_write_or_lost_reply(self):
        for fault in ("reject", "partial", "lost"):
            self.port = Port()
            self.port.fault = fault
            with patch.object(usb.time, "monotonic", side_effect=[0] * 25 + [6]):
                self.invoke(*self.config, ok=False)
            self.assertEqual([op for op, _ in self.port.sent], ACTIONS + ["terminal.info", "terminal.configure"])
            self.assertTrue(self.port.closed)


if __name__ == "__main__":
    unittest.main()
