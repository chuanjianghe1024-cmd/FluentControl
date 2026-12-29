"""Exercise both board identities over the real FC wire framing without local BLE."""
import asyncio
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/gateway-adapters"))
import godox_usb as usb
from godox_bridge import Bridge, LightNode, characteristic
from terminal_usb import SetupError

C3 = "c3-bh1750-123412341234"
S3 = "s3-bbcceeff1234"
MAC = "aabbccddeeff"


class Wire:
    def __init__(self, identity=C3):
        self.identity = identity
        self.history = []
        self.replies = []
        self.model = "esp32-s3-box-3" if identity == S3 else "fcs-c3-supermini"
        self.ops = [{"id": "light.godox", "scope": "device", "access": "write",
                     "transports": ["usb"], "state": "available",
                     "parameters": [{"name": k} for k in ("action", "session", "mac", "service", "data")]}]

    def write(self, wire):
        prefix, nonce, body = wire.decode().split(" ", 2)
        assert prefix == "FC"
        args = json.loads(body)
        self.history.append(args)
        result = dict(protocol="fcs-node/2", requestId=nonce, deviceId=self.identity, ok=True)
        if args["operation"] == "node.info":
            result.update(device={"model": self.model, "id": self.identity}, hardware={"model": self.model})
        elif args["operation"] == "operations.list":
            result["operations"] = self.ops
        else:
            assert args["operation"] == "light.godox"
            action = args["arguments"]["action"]
            if action == "close":
                value = {"state": "closed"}
            else:
                value = self.replies.pop(0)
            result["extensions"] = {"fcs.godox": value}
        self.line = json.dumps(result).encode() + b"\n"
        return len(wire)

    def read_until(self, end, size):
        return self.line

    def actions(self):
        return [r["arguments"] for r in self.history if r["operation"] == "light.godox"]


class UsbTests(unittest.IsolatedAsyncioTestCase):
    async def test_scan_stays_read_only(self):
        for device in (C3, S3):
            wire = Wire(device)
            wire.replies = [dict(state="scanning"), dict(state="scanned", devices=[
                dict(mac=MAC, radioId="00ad", service="1827", extra="private")])]
            result = await usb.transaction(usb.commands(["--port", "COM7", "scan"]), LightNode(wire, None), None)
            self.assertEqual(device, result["deviceId"])
            self.assertEqual(result["devices"], [dict(mac=MAC, radioId="00ad", service="1827")])
            self.assertEqual(["scan", "poll", "close"], [r["action"] for r in wire.actions()])
            self.assertEqual(len({r["session"] for r in wire.actions()}), 1)
            self.assertRegex(wire.actions()[0]["session"], r"^[a-f0-9]{16}$")

    def test_identity_descriptor_and_transport_required(self):
        for mode in ("target", "board", "missing", "duplicate", "lan", "parameter"):
            wire = Wire()
            if mode == "board":
                wire.model = "unrelated"
            if mode == "missing":
                wire.ops.clear()
            if mode == "duplicate":
                wire.ops *= 2
            if mode == "lan":
                wire.ops[0]["transports"].append("lan")
            if mode == "parameter":
                wire.ops[0]["parameters"].pop()
            with self.assertRaises(SetupError):
                LightNode(wire, S3 if mode == "target" else C3).identify()
            self.assertFalse(wire.actions())

    async def test_error_cleanup_and_advertisement_validation(self):
        for reply in [dict(state="error", code="ble_busy"), dict(state="error", code="private"),
                      dict(state="scanned", devices=[dict(mac=MAC, service="1827", radioId="00ae")]),
                      dict(state="scanned", devices=[dict(mac=MAC, service="1801", radioId="00ad")])]:
            wire = Wire()
            wire.replies = [reply]
            with self.assertRaises(SetupError) as error:
                await Bridge(LightNode(wire, C3)).scan()
            self.assertNotIn("private", str(error.exception))
            self.assertEqual(wire.actions()[-1]["action"], "close")

    async def test_proxy_notifications_and_frame_limits(self):
        wire = Wire(S3)
        wire.replies = [dict(state="ready", mtu=69, frames=["1122"]),
                        dict(state="ready"), dict(state="ready", frames=["ff"])]
        bridge = Bridge(LightNode(wire, S3))
        async with bridge.factory(MAC, service="1828") as client:
            got = []
            event = asyncio.Event()

            def receive(_, data):
                got.append(data)
                if len(got) == 2:
                    event.set()

            for code, data in [("2adb", b"a"), ("2add", bytes(67)), ("2add", b"")]:
                with self.assertRaises(SetupError):
                    await client.write_gatt_char(characteristic(code), data)
            await client.write_gatt_char(characteristic("2add"), b"AB")
            await client.start_notify(characteristic("2ade"), receive)
            await asyncio.wait_for(event.wait(), 2)
            self.assertEqual(got, [b"\x11\x22", b"\xff"])
        self.assertIsNone(bridge.client)
        self.assertEqual([r["data"] for r in wire.actions() if "data" in r], ["4142"])
        self.assertEqual(wire.actions()[-1]["action"], "close")

    async def test_connection_lost_and_no_repeat(self):
        wire = Wire()
        wire.replies = [dict(state="ready", mtu=131), dict(state="error", code="disconnected")]
        bridge = Bridge(LightNode(wire, C3))
        async with bridge.factory(MAC, service="1827") as client:
            await client.start_notify(characteristic("2adc"), lambda *_: None)
            await asyncio.wait_for(client.task, 1)
            self.assertFalse(client.is_connected)
            with self.assertRaises(SetupError):
                await client.write_gatt_char(characteristic("2adb"), b"a")
        self.assertEqual([r["action"] for r in wire.actions()], ["connect", "poll", "close"])

    def test_command_requires_intent(self):
        opts = ["--port", "COM7", "--device", C3]
        for argv in [opts + ["pair", "--mac", MAC],
                     ["--port", "COM7", "off", "--mac", MAC],
                     opts + ["set", "--mac", MAC, "--brightness", "0", "--kelvin", "4000"],
                     opts + ["set", "--mac", MAC, "--brightness", "10", "--kelvin", "4050"]]:
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                usb.commands(argv)
        self.assertEqual(usb.commands(opts + ["status", "--mac", "AA:BB:CC:DD:EE:FF"]).mac, MAC)

    def test_readback_is_only_publication_source(self):
        with tempfile.TemporaryDirectory() as directory:
            config = json.loads((ROOT / "deploy/adapters/godox-usb.example.json").read_text())
            grant = json.loads((ROOT / "deploy/adapters/godox-grant.example.json").read_text())["adapters"][0]
            self.assertFalse(grant["enabled"])
            self.assertEqual(config["adapterId"], grant["id"])
            for source, target in zip(config["inputs"], grant["signals"]):
                self.assertTrue(source.items() <= target.items())
            folder = Path(directory)
            token = folder / "producer"
            token.write_text("0a" * 32)
            config["endpoint"]["tokenFile"] = str(token)
            file = folder / "config.json"
            file.write_text(json.dumps(config))
            with self.assertRaises(SetupError):
                usb.publication(file, "001122334455")
            binding = usb.publication(file, MAC)
            publisher, _ = binding
            with patch.object(publisher, "flush", return_value=True):
                self.assertTrue(usb.publish(binding, {"brightness": 6, "kelvin": 4000}))
                samples = [value[1] for value in publisher.pending.values()]
                self.assertEqual([s["value"] for s in samples], [6, 4000])
                self.assertNotIn(MAC, json.dumps(samples))
                self.assertTrue(usb.publish(binding, None))
                self.assertFalse(any(v[1]["valid"] for v in publisher.pending.values()))

    async def test_unverified_write_returns_distinct_exit_status(self):
        opts = usb.commands(["--port", "COM7", "--device", C3, "set", "--mac", MAC,
                             "--brightness", "6", "--kelvin", "4000"])
        report = dict(sent=True, confirmed=False, readback=None)
        with patch.object(usb, "once", return_value=report) as call, redirect_stdout(StringIO()):
            self.assertEqual(3, await usb.run(opts))
            call.assert_awaited_once()

    def test_exclusive_owner_lock(self):
        with tempfile.TemporaryDirectory() as folder:
            with usb.owner(Path(folder), MAC), self.assertRaises(SetupError):
                with usb.owner(Path(folder), MAC):
                    self.fail("second adapter gained control")
            with usb.owner(Path(folder), MAC):
                pass

    async def test_lux_dry_run_guard_and_two_presets(self):
        opts = ["--port", "COM7", "--device", C3, "follow", "--mac", MAC,
                "--sensor", "ambient-01", "--dark", "80", "10", "4000",
                "--bright", "200", "3", "5000"]
        args = usb.commands(opts)
        wire = Wire()
        node = LightNode(wire, C3)
        row = dict(sensorId="ambient-01", signalId="illuminance", unit="lx", valueType="number",
                   status="ready", valid=True, fresh=True, value=70)
        original = node.request

        def read(operation, **kwargs):
            if operation == "data.read":
                self.assertEqual(kwargs, dict(sensorId="ambient-01", signalId="illuminance", mode="fresh"))
                return {"data": [row]}
            return original(operation, **kwargs)

        with patch.object(node, "request", side_effect=read), patch.object(usb, "execute") as command:
            result = await usb.transaction(args, node, None)
            self.assertEqual(result["target"], dict(brightness=10, kelvin=4000))
            self.assertTrue(result["preview"])
            args = usb.commands(opts + ["--apply"])
            for field, bad in [("fresh", False), ("value", True), ("unit", "K"), ("value", float("nan")),
                               ("valid", False), ("sensorId", "other"), ("signalId", "temperature")]:
                with patch.dict(row, {field: bad}), self.assertRaises(SetupError):
                    await usb.transaction(args, node, None)
            for value in (80, 150):
                row["value"] = value
                self.assertFalse((await usb.transaction(args, node, None, "dark"))["sent"])
            self.assertFalse(wire.actions())
            command.assert_not_awaited()
            command.return_value = {"sent": True, "confirmed": True}
            row["value"] = 200
            result = await usb.transaction(args, node, None, "dark")
            self.assertTrue(result["confirmed"])
            command.assert_awaited_once()
            self.assertEqual(command.await_args.args[:2], ("set", MAC))
            self.assertEqual(command.await_args.kwargs, dict(brightness=3, kelvin=5000))

    async def test_follow_stops_on_unconfirmed_write(self):
        opts = usb.commands(["--port", "COM7", "--device", C3, "follow", "--mac", MAC, "--sensor",
                             "ambient-01", "--dark", "80", "10", "4000", "--bright", "200", "3", "5000",
                             "--loop", "--apply"])
        reports = [dict(zone="dark", sent=True, confirmed=True), dict(zone=None, sent=False),
                   dict(zone="bright", sent=True, confirmed=False)]
        with patch.object(usb, "once", side_effect=reports) as call, patch.object(asyncio, "sleep"), \
                redirect_stdout(StringIO()):
            self.assertEqual(3, await usb.run(opts))
            self.assertEqual([c.args[1] for c in call.await_args_list], [None, "dark", "dark"])
