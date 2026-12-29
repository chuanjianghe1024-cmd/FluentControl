"""One owner-selected LE300Bi per private mesh, through an injected USB BLE client.

Optional MIT dependency: binary-person/ha-godox-mesh at
11002dd7e6474a132f2260f3e4abd2574878f327 (godox-mesh-bt 0.3.3).
The caller holds the directory lock and validates access to the physical bridge.
Only that bridge can open the approved MAC/service. No local Bluetooth fallback.
"""
import asyncio
from dataclasses import replace
from importlib import metadata
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile


class DriverError(RuntimeError):
    """Public code. Never surface library exceptions, mesh material or raw frames."""


def _library():
    try:
        if metadata.version("godox-mesh-bt") != "0.3.3":
            raise DriverError("dependency_version")
        from godox_mesh_bt import GodoxController, MeshState
        from godox_mesh_bt.provisioning import ProvisioningSession
        return GodoxController, MeshState, ProvisioningSession
    except ImportError:
        raise DriverError("dependency_missing") from None


def _transport(factory, mac, service):
    def open_client(address):
        if address not in (mac, ":".join(mac[i:i+2] for i in range(0, 12, 2))):
            raise DriverError("wrong_device")
        return factory(mac, service=service)
    return open_client


def _write(path, state, phase):
    # Store the phase and state together so a crash cannot mark another key set ready.
    record = {"model": "LE300Bi", "radioId": "00ad", "phase": phase, "mesh": state.to_dict()}
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".le300bi-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        if os.name == "posix":
            parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
    finally:
        Path(temp).unlink(missing_ok=True)


def _read(path, mac):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None, None
    if (not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 4096 or
            (os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077))):
        raise DriverError("invalid_state")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        mesh = record["mesh"]
        if (record["model"] != "LE300Bi" or record["radioId"] != "00ad" or
                record["phase"] not in ("pending", "ready") or mesh["device_address"] != mac or
                type(mesh["provisioner_address"]) is not int or mesh["provisioner_address"] != 1 or
                type(mesh["node_address"]) is not int or mesh["node_address"] != 2 or
                type(mesh["sequence_number"]) is not int or not 1 <= mesh["sequence_number"] < 2**24 or
                type(mesh["iv_index"]) is not int or mesh["iv_index"] != 0 or not mesh["device_key"]):
            raise DriverError("invalid_state")
        return mesh, record["phase"]
    except (KeyError, ValueError, TypeError):
        raise DriverError("invalid_state") from None


async def _provision(session_type, path, mac, factory):
    # Verify writable storage before changing the lamp. Never overwrite a prior binding.
    with tempfile.TemporaryFile(dir=path.parent):
        pass
    session = session_type(address=mac, net_key=secrets.token_bytes(16), key_index=0,
                           iv_index=0, unicast_address=2,
                           client_factory=_transport(factory, mac, "1827"))
    app_key = secrets.token_hex(16)
    state = replace(await session.run(), app_key=app_key, device_address=mac)
    _write(path, state, "pending")
    return state


async def _pair(path, state, mac, factory, controller, session_type):
    if state is None:
        # Finish an in-progress PB-GATT exchange and persist its result on Ctrl+C.
        # Do not start a subsequent bind on cancellation.
        task = asyncio.create_task(_provision(session_type, path, mac, factory))
        try:
            state = await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            raise

    proxy = _transport(factory, mac, "1828")
    # ConfigSession sends two config messages and only saves state on success.
    # Reserve a whole block before entering it, including segmented transmissions.
    reserved = state.next_sequence(32)
    _write(path, reserved, "pending")
    try:
        await asyncio.sleep(1)
        await controller(mac, state=state, client_factory=proxy).rebind()
        # The pinned library may return from rebind without an acknowledgment.
        # Require a separate read-only reply before enabling a control session.
        await asyncio.sleep(1)
        async with controller(mac, state=reserved, client_factory=proxy,
                              state_writer=lambda s: _write(path, s, "pending")) as lamp:
            version = await lamp.request_version(timeout=4)
            if type(version) is not int or not 0 <= version <= 255:
                raise DriverError("pair_unconfirmed")
        _write(path, lamp.state, "ready")
        return {"paired": True, "bleFirmware": version}
    except Exception:
        raise DriverError("pair_unconfirmed") from None


async def _control(action, lamp, brightness, kelvin):
    result = {"sent": False, "confirmed": False, "readback": None}
    try:
        async with lamp:
            if action in ("on", "off"):
                await (lamp.power_on() if action == "on" else lamp.power_off())
                # A saved CCT record cannot tell us whether the lamp is powered.
                result["sent"] = True
                return result
            if action == "set":
                await lamp.set_params(brightness=brightness, cct=kelvin, min_kelvin=2800,
                                      max_kelvin=6500, circle=0xff)
                result["sent"] = True
                await asyncio.sleep(0.35)
            reply = await lamp.request_status(timeout=4)
            if (reply.sub_command == 0xa0 and type(reply.brightness) is int and
                    0 <= reply.brightness <= 100 and type(reply.cct) is int and
                    2800 <= reply.cct <= 6500 and reply.cct % 100 == 0):
                result["readback"] = {"brightness": reply.brightness, "kelvin": reply.cct}
                result["confirmed"] = action == "status" or (
                    reply.brightness == brightness and reply.cct == kelvin)
    except Exception:
        if not result["sent"]:
            raise
        # Never resend after a failed readback/close. Preserve the fact of the write.
    return result


async def execute(action, mac, directory, factory, *, brightness=None, kelvin=None):
    """Perform one explicit command, returning only the lamp's public control fields."""
    if (action not in ("pair", "status", "on", "off", "set") or not callable(factory)
            or not isinstance(mac, str) or not re.fullmatch("[0-9a-f]{12}", mac)):
        raise DriverError("invalid_request")
    if action == "set":
        if (type(brightness) is not int or not 1 <= brightness <= 100 or type(kelvin) is not int
                or not 2800 <= kelvin <= 6500 or kelvin % 100):
            raise DriverError("invalid_set")
    elif brightness is not None or kelvin is not None:
        raise DriverError("unexpected_parameters")

    path = directory / ("le300bi-" + mac + ".json")
    try:
        mesh, phase = _read(path, mac)
        if action == "pair" and phase == "ready":
            raise DriverError("already_paired")
        if action != "pair" and phase != "ready":
            raise DriverError("pair_required")
        controller, mesh_type, session_type = _library()
        try:
            state = mesh_type(**mesh) if mesh is not None else None
        except (TypeError, ValueError):
            raise DriverError("invalid_state") from None
        if state is not None and state.sequence_number >= 2**24 - 64:
            raise DriverError("sequence_exhausted")
        if action == "pair":
            return await _pair(path, state, mac, factory, controller, session_type)
        lamp = controller(mac, state=state, client_factory=_transport(factory, mac, "1828"),
                          state_writer=lambda s: _write(path, s, "ready"))
        return await _control(action, lamp, brightness, kelvin)
    except DriverError:
        raise
    except Exception:
        raise DriverError("operation_unconfirmed") from None
