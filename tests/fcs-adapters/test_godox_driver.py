"""Offline tests at the public godox-mesh-bt client boundary. No radios or keys required."""
import asyncio
from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/gateway-adapters"))
import godox_driver as driver

MAC = "012345abcdef"


@dataclass(frozen=True)
class State:
    network_key: str
    app_key: str = ""
    device_address: str = ""
    device_key: str = "private-marker"
    provisioner_address: int = 1
    node_address: int = 2
    sequence_number: int = 1
    iv_index: int = 0
    num_elements: int = 2

    def to_dict(self):
        return asdict(self)

    def next_sequence(self, amount=1):
        return replace(self, sequence_number=self.sequence_number + amount)


class DriverTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.path = self.directory / ("le300bi-" + MAC + ".json")
        self.calls = []
        self.start = asyncio.Event()
        self.resume = asyncio.Event()
        self.resume.set()
        self.reply = SimpleNamespace(sub_command=0xa0, brightness=15, cct=4200, raw=b"private-marker")
        self.version = AsyncMock(return_value=102)
        self.write = AsyncMock()
        self.status = AsyncMock(return_value=self.reply)
        self.bind = AsyncMock()
        self.factory = Mock()
        test = self

        class Provisioner:
            def __init__(self, address, *, net_key, key_index, iv_index, unicast_address, client_factory):
                test.assertEqual((address, len(net_key), key_index, iv_index, unicast_address),
                                 (MAC, 16, 0, 0, 2))
                self.client = client_factory(address)
                self.result = State(net_key.hex())

            async def run(self):
                test.calls.append("provision")
                test.start.set()
                await test.resume.wait()
                return self.result

        class Controller:
            def __init__(self, address, *, state, client_factory, state_writer=None):
                self.state, self.save = state, state_writer
                self.client = client_factory(address)
                self.request_version = test.version
                self.set_params, self.request_status = test.write, test.status

            async def rebind(self):
                test.calls.append("bind")
                test.assertGreater(test.record()["mesh"]["sequence_number"], self.state.sequence_number)
                await test.bind()

            async def __aenter__(self):
                self.state = self.state.next_sequence()
                self.save(self.state)
                return self

            async def __aexit__(self, *args):
                test.calls.append("close")

            async def power_on(self):
                test.calls.append("on")

            async def power_off(self):
                test.calls.append("off")

        self.real_library = driver._library
        library = patch.object(driver, "_library", return_value=(Controller, State, Provisioner))
        self.addCleanup(library.stop)
        self.lib = library.start()
        delay = patch.object(driver.asyncio, "sleep", new_callable=AsyncMock)
        self.addCleanup(delay.stop)
        delay.start()

    def record(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    async def call(self, action, mac=MAC, **kwargs):
        return await driver.execute(action, mac, self.directory, self.factory, **kwargs)

    async def test_pair_then_set_through_bridge_only(self):
        self.assertEqual(await self.call("pair"), {"paired": True, "bleFirmware": 102})
        self.assertEqual([c.kwargs["service"] for c in self.factory.call_args_list],
                         ["1827", "1828", "1828"])
        self.assertTrue(all(c.args == (MAC,) for c in self.factory.call_args_list))
        self.assertEqual(self.record()["phase"], "ready")
        if os.name == "posix":
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        seq = self.record()["mesh"]["sequence_number"]
        result = await self.call("set", brightness=15, kelvin=4200)
        self.assertEqual(result, {"sent": True, "confirmed": True,
                                  "readback": {"brightness": 15, "kelvin": 4200}})
        self.assertGreater(self.record()["mesh"]["sequence_number"], seq)
        self.write.assert_awaited_once_with(brightness=15, cct=4200, min_kelvin=2800,
                                            max_kelvin=6500, circle=255)
        with self.assertRaisesRegex(driver.DriverError, "already_paired"):
            await self.call("pair")
        self.assertEqual(self.calls.count("provision"), 1)

    async def test_failed_bind_retains_pending_state_and_reserves_sequences(self):
        self.bind.side_effect = TimeoutError("private-marker")
        with self.assertRaisesRegex(driver.DriverError, "^pair_unconfirmed$"):
            await self.call("pair")
        record = self.record()
        self.assertEqual(record["phase"], "pending")
        with self.assertRaisesRegex(driver.DriverError, "pair_required"):
            await self.call("on")
        self.bind.side_effect = None
        self.version.side_effect = TimeoutError("private-marker")
        with self.assertRaisesRegex(driver.DriverError, "^pair_unconfirmed$"):
            await self.call("pair")
        self.version.side_effect = None
        self.assertTrue((await self.call("pair"))["paired"])
        self.assertEqual(self.calls.count("provision"), 1)
        self.assertGreater(self.record()["mesh"]["sequence_number"], record["mesh"]["sequence_number"])
        self.assertEqual(record["mesh"]["app_key"], self.record()["mesh"]["app_key"])

    async def test_cancel_during_provisioning_preserves_keys_without_binding(self):
        self.resume.clear()
        task = asyncio.create_task(self.call("pair"))
        await self.start.wait()
        task.cancel()
        self.resume.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.record()["phase"], "pending")
        self.bind.assert_not_awaited()

    async def test_unconfirmed_or_mismatched_writes_never_repeat(self):
        await self.call("pair")
        self.status.side_effect = TimeoutError("private-marker")
        self.assertEqual(await self.call("set", brightness=1, kelvin=2800),
                         {"sent": True, "confirmed": False, "readback": None})
        self.write.assert_awaited_once()
        self.status.side_effect = None
        reply = await self.call("set", brightness=100, kelvin=6500)
        self.assertEqual(reply["readback"], {"brightness": 15, "kelvin": 4200})
        self.assertFalse(reply["confirmed"])
        self.write.side_effect = OSError("private-marker")
        with self.assertRaisesRegex(driver.DriverError, "^operation_unconfirmed$"):
            await self.call("set", brightness=20, kelvin=3400)
        self.assertEqual(self.write.await_count, 3)

    async def test_status_and_power_are_separate(self):
        await self.call("pair")
        for action in ("on", "off"):
            self.assertEqual(await self.call(action), {"sent": True, "confirmed": False, "readback": None})
            self.assertEqual(self.calls.count(action), 1)
        self.status.assert_not_awaited()
        self.assertEqual((await self.call("status"))["readback"], {"brightness": 15, "kelvin": 4200})
        self.reply.cct = 7000
        self.assertIsNone((await self.call("status"))["readback"])
        self.write.assert_not_awaited()

    async def test_invalid_commands_rejected_before_radio(self):
        for bright, kelvin in [(0, 3000), (101, 3000), (True, 3000), (1, 2750), (2, 4999),
                               (1, None), (None, 2800), (1, 4000.0), (20, 6600)]:
            with self.assertRaises(driver.DriverError):
                await self.call("set", brightness=bright, kelvin=kelvin)
        for action, kwargs in [("reset", {}), ("pair", {"mac": "../invalid"}),
                               ("pair", {"brightness": 10}), ("off", {})]:
            with self.assertRaises(driver.DriverError):
                await self.call(action, **kwargs)
        self.lib.assert_not_called()
        self.factory.assert_not_called()

    async def test_mismatched_state_never_replaced_or_used(self):
        await self.call("pair")
        self.factory.reset_mock()
        original = self.record()
        for change in ({"model": "LE200Bi"}, {"radioId": "00ae"},
                       {"mesh": dict(original["mesh"], device_address="112345abcdef")},
                       {"mesh": dict(original["mesh"], node_address=65535)}):
            record = dict(original, **change)
            self.path.write_text(json.dumps(record), encoding="utf-8")
            for action in ("pair", "on"):
                with self.assertRaisesRegex(driver.DriverError, "invalid_state"):
                    await self.call(action)
            self.assertEqual(self.record(), record)
        self.factory.assert_not_called()

    def test_transport_and_dependency_guards(self):
        with self.assertRaisesRegex(driver.DriverError, "wrong_device"):
            driver._transport(self.factory, MAC, "1828")("01:23:45:ab:cd:00")
        self.factory.assert_not_called()
        with patch.object(driver.metadata, "version", return_value="0.3.2"):
            with self.assertRaisesRegex(driver.DriverError, "dependency_version"):
                self.real_library()
        with patch.object(driver.metadata, "version", side_effect=driver.metadata.PackageNotFoundError):
            with self.assertRaisesRegex(driver.DriverError, "dependency_missing"):
                self.real_library()


class PackageCompatibility(unittest.IsolatedAsyncioTestCase):
    async def test_pinned_library_with_fake_usb_only(self):
        """Optional integration check: actual controller, PB-GATT, and proxy client."""
        try:
            controller, mesh_type, _ = driver._library()
        except driver.DriverError as exc:
            if str(exc) == "dependency_missing":
                self.skipTest("Optional godox-mesh-bt 0.3.3 is not installed")
            raise

        from godox_bridge import Bridge

        class FakeNode:
            def __init__(self):
                self.links, self.writes = [], []
                self.frames = []

            def request(self, operation, *, action, session, **args):
                data = {"state": "ready", "mtu": 128}
                if action == "connect":
                    self.links.append((args["mac"], args["service"]))
                elif action == "write":
                    self.writes.append(len(bytes.fromhex(args["data"])))
                    if self.links[-1][1] == "1827":
                        # A negative provisioning reply must leave no partial identity.
                        self.frames.append("030901")
                elif action == "poll":
                    data["frames"], self.frames = self.frames, []
                elif action == "close":
                    data = {"state": "closed"}
                return {"extensions": {"fcs.godox": data}}

        bridge = Bridge(FakeNode())
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ("le300bi-" + MAC + ".json")
            with self.assertRaisesRegex(driver.DriverError, "operation_unconfirmed"):
                await driver.execute("pair", MAC, path.parent, bridge.factory)
            self.assertFalse(path.exists())
            self.assertEqual(bridge.node.links, [(MAC, "1827")])
            self.assertEqual(len(bridge.node.writes), 1)
            self.assertIsNone(bridge.client)

            state = mesh_type("11" * 16, "22" * 16, 1, 2, 1, 0,
                              device_key="33" * 16, device_address=MAC)
            proxy = driver._transport(bridge.factory, MAC, "1828")
            # The library can finish rebind without a response. The driver's
            # separate version check is essential before marking a pairing ready.
            initial = controller(MAC, state=state, client_factory=proxy)
            with patch("godox_mesh_bt.config_session.STATUS_TIMEOUT", 0.01):
                await initial.rebind()
            self.assertIsNone(bridge.client)
            self.assertGreater(initial.state.sequence_number, state.sequence_number)
            self.assertLess(initial.state.sequence_number, state.sequence_number + 32)
            state = state.next_sequence(32)
            writes_before_control = len(bridge.node.writes)
            driver._write(path, state, "ready")
            mesh, phase = driver._read(path, MAC)
            lamp = controller(MAC, state=mesh_type(**mesh), client_factory=proxy,
                              state_writer=lambda s: driver._write(path, s, phase),
                              beacon_wait_timeout=0.01, proxy_config_ack_timeout=0.01)
            # No peripheral returns a setting. A successfully queued write is not proof.
            result = await driver._control("set", lamp, 10, 3000)
            self.assertEqual(result, {"confirmed": False, "sent": True, "readback": None})
            self.assertEqual(bridge.node.links, [(MAC, "1827"), (MAC, "1828"), (MAC, "1828")])
            self.assertIsNone(bridge.client)
            self.assertGreaterEqual(len(bridge.node.writes) - writes_before_control, 4)
            saved, phase = driver._read(path, MAC)
            self.assertEqual(phase, "ready")
            self.assertEqual(saved["sequence_number"], lamp.state.sequence_number)
            self.assertGreater(saved["sequence_number"], state.sequence_number)
