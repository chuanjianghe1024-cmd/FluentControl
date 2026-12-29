"""USB-only LE300Bi adapter for a selected FCS C3 or S3. Never resets a light."""
import argparse
import asyncio
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import re
import stat
import sys

from common import fields, load, Publisher
from godox_bridge import Bridge, LightNode, DEVICE
from godox_driver import DriverError, execute
from terminal_usb import open_port, check, SetupError


def parse_mac(value):
    if not re.fullmatch(r"(?i:[a-f0-9]{12}|(?:[a-f0-9]{2}:){5}[a-f0-9]{2})", value):
        raise argparse.ArgumentTypeError("Check MAC against the lamp's Bluetooth menu")
    return value.lower().replace(":", "")


def valid_settings(brightness, kelvin):
    return 1 <= brightness <= 100 and 2800 <= kelvin <= 6500 and kelvin % 100 == 0


def commands(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--port", required=True, help="COM port or local USB serial path")
    parser.add_argument("--device", help="Exact bridge ID printed by scan (required after scan)")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("scan", help="Look for LE300Bi advertisements. Does not connect.")
    for action in ("pair", "status", "on", "off", "set", "watch", "follow"):
        command = sub.add_parser(action, allow_abbrev=False)
        command.add_argument("--mac", type=parse_mac, required=True)
        if action == "follow":
            command.add_argument("--sensor", required=True, help="Local lux sensor ID or trusted BOX-3 alias")
            for band in ("dark", "bright"):
                command.add_argument("--" + band, type=int, nargs=3, metavar=("LUX", "PERCENT", "K"), required=True)
            command.add_argument("--apply", action="store_true", help="Allow actual light changes (default: preview)")
            command.add_argument("--loop", action="store_true", help="Observe until interrupted, write on zone changes")
        if action == "pair":
            command.add_argument("--confirm-pair", required=True, choices=["LE300Bi"],
                                 help="Enroll a lamp into a new local mesh, or finish pending enrollment")
        if action == "set":
            command.add_argument("--brightness", required=True, type=int, help="1..100 percent")
            command.add_argument("--kelvin", required=True, type=int, help="2800..6500, increments of 100")
        if action in ("set", "status", "watch"):
            command.add_argument("--publish", metavar="JSON", help="Forward only measured settings to local Gateway")
    args = parser.parse_args(argv)
    if args.action != "scan" and not args.device:
        parser.error("Specify --device before the command. Use scan to check the bridge ID.")
    if args.device is not None and not re.fullmatch(DEVICE, args.device):
        parser.error("Expected a C3 SuperMini or S3 BOX-3 device ID")
    if args.action == "follow":
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,15}", args.sensor):
            parser.error("Expected one lux sensor ID")
        if not (0 <= args.dark[0] < args.bright[0] <= 200000 and
                valid_settings(*args.dark[1:]) and valid_settings(*args.bright[1:])):
            parser.error("Use increasing lux thresholds, 1..100% and 2800..6500 K in 100 K increments")
    if args.action == "set" and not valid_settings(args.brightness, args.kelvin):
        parser.error("Expected 1..100% and 2800..6500 K in 100 K increments")
    return args


def storage():
    if os.name == "nt":
        root = Path(os.environ["LOCALAPPDATA"])
    else:
        root = Path.home() / ".local" / "state"
    check(root.is_absolute(), "Missing local profile")
    folder = root / "FluentControl" / "Godox"
    folder.mkdir(mode=0o700, exist_ok=True, parents=True)
    info = folder.lstat()
    check(stat.S_ISDIR(info.st_mode) and not (getattr(info, 'st_file_attributes', 0) & 0x400),
          "Refusing linked storage")
    if os.name == "posix":
        check(info.st_uid == os.getuid() and info.st_mode & 0o077 == 0, "Require private state directory (0700)")
    return folder


@contextmanager
def owner(folder, mac):
    # Hold one OS lock for the entire sequence-number transaction, including rebind.
    path = folder / (mac + ".lock")
    with path.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SetupError("Lamp is in use by another local adapter") from None
        yield  # Closing the descriptor releases the lock even after a failed operation.


def publication(path, mac):
    config = load(path)
    fields(config, ("adapterId", "endpoint", "mac", "inputs"))
    check(config["mac"] == mac, "Grant is for a different lamp")
    check(isinstance(config["inputs"], list) and len(config["inputs"]) == 2)
    device = config["inputs"][0]["deviceId"]
    for key, item in zip(("brightness", "colorTemperature"), config["inputs"]):
        fields(item, ("deviceId", "sensorId", "signalId", "staleMilliseconds"))
        check(item["deviceId"] == device and item["sensorId"] == "le300bi" and item["signalId"] == key,
              "Grant must describe one LE300Bi brightness and color temperature pair")
    return Publisher(config), config["inputs"]


def publish(binding, readback):
    publisher, items = binding
    # Missing readback must never become an observed brightness or temperature.
    for key, item in zip(("brightness", "kelvin"), items):
        publisher.put(item, None if readback is None else readback[key])
    return publisher.flush() is True


def scene(args, node):
    rows = node.request("data.read", sensorId=args.sensor, signalId="illuminance", mode="fresh")["data"]
    check(isinstance(rows, list) and len(rows) == 1, "Expected one illuminance reading")
    row = rows[0]
    value = row["value"]
    check(row["sensorId"] == args.sensor and row["signalId"] == "illuminance"
          and row["unit"] == "lx" and row["valueType"] == "number"
          and row["status"] == "ready" and row["valid"] is True and row["fresh"] is True
          and type(value) in (int, float) and 0 <= value <= 200000,
          "No fresh illuminance. Leaving lamp unchanged")
    zone = "dark" if value <= args.dark[0] else "bright" if value >= args.bright[0] else None
    target = None
    if zone:
        _, brightness, kelvin = getattr(args, zone)
        target = {"brightness": brightness, "kelvin": kelvin}
    return dict(lux=value, zone=zone, target=target, preview=not args.apply, sent=False)


async def transaction(args, node, directory, previous=None):
    report = await asyncio.to_thread(node.identify)
    bridge = Bridge(node)
    if args.action == "scan":
        report["devices"] = await bridge.scan()
    else:
        action = "status" if args.action == "watch" else args.action
        settings = {}
        if action == "follow":
            report.update(await asyncio.to_thread(scene, args, node))
            if report["preview"] or not report["zone"] or report["zone"] == previous:
                return report
            action, settings = "set", report["target"]
        elif action == "set":
            settings = dict(brightness=args.brightness, kelvin=args.kelvin)
        try:
            outcome = await execute(action, args.mac, directory, bridge.factory, **settings)
        finally:
            if bridge.client is not None:
                await bridge.client.disconnect()
        report.update(outcome)
    return report


async def once(args, previous=None):
    preview = args.action == "scan" or (args.action == "follow" and not args.apply)
    folder = None if preview else storage()
    with open_port(args.port) as connection:
        if os.name == "posix":
            connection.exclusive = True
        node = LightNode(connection, args.device)
        if folder is None:
            return await transaction(args, node, None)
        with owner(folder, args.mac):
            return await transaction(args, node, folder, previous)


async def run(args):
    binding = publication(args.publish, args.mac) if getattr(args, "publish", None) else None
    previous = None
    while True:
        report = await once(args, previous)
        if binding:
            report["published"] = publish(binding, report["readback"])
        print(json.dumps(report, ensure_ascii=True, separators=(",", ":")), flush=True)
        if args.action == "follow":
            # Keep the previous zone across the dead band. Never retry an unverified write.
            if report["sent"] and not report["confirmed"]:
                return 3
            previous = report["zone"] or previous
            if not args.loop:
                return 0
            await asyncio.sleep(15)
        elif args.action == "watch":
            await asyncio.sleep(10)
        elif report.get("published") is False:
            return 4
        elif args.action in ("status", "set") and not report["confirmed"]:
            return 3
        else:
            return 0


def main(argv=None):
    args = commands(argv)
    # Do not include address-bearing exceptions, BLE payloads or private material in logs.
    driver_log = logging.getLogger("godox_mesh_bt")
    driver_log.propagate = False
    driver_log.setLevel(logging.CRITICAL + 1)
    if not driver_log.handlers:
        driver_log.addHandler(logging.NullHandler())
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130
    except (SetupError, DriverError) as exc:
        print(str(exc), file=sys.stderr)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, UnicodeError, RecursionError):
        print("Invalid local settings or USB response", file=sys.stderr)
    except OSError:
        print("Check local profile and USB port availability", file=sys.stderr)
    except Exception:
        print("Unexpected transport error. Check lamp status before retrying.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
