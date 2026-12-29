"""Local FCS USB transport for the LE300Bi. No host BLE fallback or general GATT RPC."""
import asyncio
import contextlib
import re
import secrets
from terminal_usb import UsbLink, SetupError, check, matches
from ownership_usb import C3, directory, signed_request

MODELS = {"c3": "fcs-c3-supermini", "s3": "esp32-s3-box-3"}
DEVICE = r"(?:c3-bh1750|s3)-[a-f0-9]{12}"
MAC = r"[0-9a-f]{12}"
ACTION = "light.godox"
SAFE_ERRORS = frozenset({
    "ble_busy", "busy", "wireless_disabled", "session_busy", "session_expired",
    "not_found", "invalid_arguments", "driver_unavailable", "usb_required",
    "overflow", "disconnected", "mtu_too_small", "wrong_model", "timeout",
    "connect_timeout", "connect_failed", "discovery_failed", "subscribe_failed",
    "write_failed", "unsupported", "model_mismatch", "scan_failed", "wrong_session",
    "service_missing", "characteristic_missing", "ambiguous_service", "cccd_missing",
    "invalid_handles", "not_ready", "radio_error", "low_memory", "wrong_device", "mtu_failed"
})


def fail(code):
    raise SetupError(code if isinstance(code, str) and code in SAFE_ERRORS else "BLE bridge failed")


class LightNode(UsbLink):
    device_pattern = DEVICE
    def request(self, operation, **arguments):
        if matches(self.device,C3) and (directory()/(self.device+".json")).exists():
            return signed_request(self, operation, arguments)
        return super().request(operation, **arguments)

    reply_limit = 32768  # Full C3 operations.list includes plugin and module descriptors.

    def rejected(self, reply):
        fail(reply.get("error", {}).get("code"))

    def identify(self):
        info = self.request("node.info")
        model = MODELS[self.device.split("-")[0]]
        check(info["hardware"]["model"] == model and info["device"]["id"] == self.device
              and info["device"]["model"] == model, "Unexpected board identity")
        operations = self.request("operations.list")["operations"]
        descriptors = [op for op in operations if op["id"] == ACTION]
        check(len(descriptors) == 1, "Firmware lacks a unique light.godox operation")
        op = descriptors[0]
        check(op["scope"] == "device" and op["access"] == "write"
              and op["state"] == "available" and op["transports"] == ["usb"],
              "Active USB light bridge unavailable")
        check({"action", "session", "mac", "service", "data"} <=
              {p["name"] for p in op["parameters"]}, "Incompatible light.godox arguments")
        return {"deviceId": self.device, "board": model, "model": "LE300Bi", "radioId": "00ad"}


class Bridge:
    def __init__(self, node):
        self.node = node
        self.session = secrets.token_hex(8)
        self.lock = asyncio.Lock()
        self.client = None

    async def call(self, action, **args):
        async with self.lock:
            # Serial reads have a bounded timeout. Never issue a second request while an
            # interrupted worker is still consuming bytes from the previous frame.
            future = asyncio.create_task(asyncio.to_thread(
                self.node.request, ACTION, action=action, session=self.session, **args))
            try:
                reply = await asyncio.shield(future)
            except asyncio.CancelledError:
                with contextlib.suppress(Exception):
                    await future
                raise
        data = reply["extensions"]["fcs.godox"]
        if data["state"] == "error":
            fail(data.get("code"))
        return data

    async def wait(self, action, goal, timeout, **args):
        end = asyncio.get_running_loop().time() + timeout
        result = await self.call(action, **args)
        while result["state"] != goal:
            check(result["state"] in ("scanning", "connecting"), "Unexpected bridge state")
            check(asyncio.get_running_loop().time() < end, "BLE operation timed out")
            await asyncio.sleep(.1)
            result = await self.call("poll")
        return result

    async def close(self):
        # A peripheral can leave 1827 as soon as provisioning finishes. A failed
        # disconnect must not prevent the caller from persisting the new mesh state.
        with contextlib.suppress(Exception):
            await self.call("close")

    async def scan(self):
        try:
            result = await self.wait("scan", "scanned", 10)
            rows = result["devices"]
            check(isinstance(rows, list) and len(rows) <= 6)
            devices = []
            for item in rows:
                check(matches(item["mac"], MAC) and item["radioId"] == "00ad"
                      and item["service"] in ("1827", "1828"), "Invalid lamp advertisement")
                devices.append({key: item[key] for key in ("mac", "radioId", "service")})
            return devices
        finally:
            await self.close()

    def factory(self, address, *, service):
        check(matches(address, MAC) and service in ("1827", "1828"))
        return Client(self, address, service)


def characteristic(code):
    return "0000" + code + "-0000-1000-8000-00805f9b34fb"


class Client:
    """Small Bleak client surface used by godox-mesh-bt 0.3.3."""
    def __init__(self, bridge, address, service):
        self.bridge, self.address, self.service = bridge, address, service
        self.tx, self.rx = (("2adb", "2adc") if service == "1827" else ("2add", "2ade"))
        self.mtu_size = 23
        self.callback = self.task = self.failure = None
        self.initial = []
        self.is_connected = False

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *_):
        await self.disconnect()

    async def connect(self):
        check(self.bridge.client is None, "BLE connection busy")
        self.bridge.client = self
        try:
            row = await self.bridge.wait("connect", "ready", 21, mac=self.address, service=self.service)
            mtu = row["mtu"]
            check(type(mtu) is int and 69 <= mtu <= 517, "Invalid BLE MTU")
            self.mtu_size = mtu
            # The connect-completing poll may already hold the first mesh beacon.
            self.initial = row.get("frames", [])
            self.is_connected = True
        except BaseException:
            await self.disconnect()
            raise

    async def start_notify(self, uuid, callback):
        check(uuid == characteristic(self.rx) and self.is_connected and self.task is None and callable(callback))
        self.callback = callback
        self.task = asyncio.create_task(self.receive())

    async def stop_notify(self, uuid):
        check(uuid == characteristic(self.rx))
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
        self.task = self.callback = None

    async def disconnect(self):
        self.is_connected = False
        await self.stop_notify(characteristic(self.rx))
        if self.bridge.client is self:
            try:
                await self.bridge.close()
            finally:
                self.bridge.client = None

    async def write_gatt_char(self, uuid, data, response=False):
        check(uuid == characteristic(self.tx) and response is False, "Unexpected characteristic")
        check(self.is_connected and self.failure is None, "BLE link lost")
        check(isinstance(data, (bytes, bytearray, memoryview))
              and 1 <= len(data) <= min(128, self.mtu_size - 3), "Invalid outbound frame")
        row = await self.bridge.call("write", data=bytes(data).hex())
        check(row["state"] == "ready", "Write not accepted")

    async def receive(self):
        try:
            frames, self.initial = self.initial, []
            while self.is_connected:
                check(isinstance(frames, list) and len(frames) <= 4)
                for raw in frames:
                    check(matches(raw, r"(?:[0-9a-f]{2}){1,128}") and len(raw) <= 2 * (self.mtu_size - 3))
                    self.callback(characteristic(self.rx), bytearray.fromhex(raw))
                await asyncio.sleep(.035)
                row = await self.bridge.call("poll")
                check(row["state"] == "ready", "BLE connection lost")
                frames = row["frames"]
        except Exception as exc:
            self.failure = exc
            self.is_connected = False
