"""Exercise only the bundled, trusted light-event example. No USB device or network needed."""
import argparse
import hashlib
import json
from pathlib import Path
import os
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from pack import package

EXAMPLE = Path(__file__).resolve().parent / "light-event"


def load(name):
    return json.loads((EXAMPLE / name).read_text(encoding="utf-8"))


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def verify():
    path, raw = package(EXAMPLE)
    check(load(path.name) == json.loads(raw) and path.stat().st_size <= 12288, "Rebuild the package")
    scope = {}
    exec(compile((EXAMPLE / "plugin.py").read_text(encoding="utf-8"), "light-event", "exec"), scope)
    messages = []
    ctx = SimpleNamespace(settings=load("settings.example.json"), sample=None, emit=messages.append)
    run = scope["run"]
    check(run(ctx, {}) == {"status": "manual", "name": "desk"} and not messages, "Manual run")
    ctx.sample = {"valid": False, "value": None}
    check(run(ctx, {}) == {"status": "ignored"} and not messages, "Invalid sample")
    ctx.sample = {"valid": True, "value": 350}
    rule, = load("rules.example.json")["rules"]
    check(rule["pluginId"] == "light-event" and rule["signalId"] == "illuminance", "Rule binding")
    check(run(ctx, rule["arguments"]) == {"status": "recorded"}, "Rule result")
    check(messages == [{"event": "bright", "name": "desk", "lux": 350}], "Event payload")
    print("PASS: package, manual run, invalid sample and event", messages[0])
    return path.read_bytes()


class Clock:
    ms = 0

    def now(self):
        return self.ms

    def elapsed(self, start):
        return self.ms - start

    def random_key(self):
        return os.urandom(32).hex()

    def plugin_execution_ready(self):
        return True


def check_runtime(raw, firmware):
    """Optional firmware checkout. Emulate flash capacity, rename semantics and clock on a PC."""
    sys.path.insert(0, str((firmware / "common/device-v1").resolve(strict=True)))
    import fc_plugins

    clock = Clock()
    filesystem = SimpleNamespace(mkdir=os.mkdir, stat=os.stat, remove=os.remove, rename=os.replace,
                                 statvfs=lambda _: (4096, 4096, 512, 256))
    with tempfile.TemporaryDirectory() as folder, patch.object(fc_plugins, "os", filesystem):
        rt = fc_plugins.Runtime(clock, folder)
        cmd = rt.command
        plugin = {"id": "light-event"}
        session = cmd("plugin.begin", {**plugin, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        token = {"token": session["token"]}
        for offset in range(0, len(raw), 512):
            cmd("plugin.chunk", {**token, "offset": offset, "hex": raw[offset:offset+512].hex()})
        check(cmd("plugin.commit", token)["enabled"] is False, "Install must not enable code")
        cmd("plugin.configure", {**plugin, "enabled": True, "settings": load("settings.example.json")})
        cmd("rules.set", load("rules.example.json"))
        check(cmd("plugin.run", plugin)["result"]["status"] == "manual", "Manual mode")

        def tick(values, count):
            for value in values:
                clock.ms += 1000
                rt.tick({"valid": value is not None, "value": value, "uptimeMs": clock.ms, "sequence": clock.ms})
            events = cmd("plugin.list", {})["events"]
            check(sum(e["result"].get("event") == "bright" for e in events) == count, "Threshold rule")

        tick([350, 350, 350, 200, 350, 350, 350], 0)  # Startup and equality do not arm.
        tick([150, 310, None, 350, 350, 350], 0)      # Loss disarms.
        tick([150, 310, 300, 310, 330], 0)            # Equality interrupts the hold.
        tick([350], 1)
        tick([150, 310, 330, 350], 1)                # Cooldown.
        clock.ms += 31000
        tick([350, 350, 350], 1)                     # Gap disarms.
        tick([150, 310, 330, 350], 2)
        cmd("plugin.remove", plugin)
        check(not cmd("rules.list", {})["rules"], "Removing a plugin clears its rules")
    print("PASS: firmware runtime, staged install, rules, cooldown, loss, restart of sampling and removal")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--firmware", type=Path, help="Optional path to a trusted FluentControl-Sensors checkout")
    args = parser.parse_args()
    data = verify()
    if args.firmware:
        check_runtime(data, args.firmware)
