"""Run the real FCS Host and an in-memory lamp. No hardware, pairing or cloud account needed."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile
import time
import urllib.request

from lab import DEVICE, HTTP, ROOT, laboratory, running, wait_for

HOST = ROOT / "src/FluentControl.FcsHost/bin/Release/net10.0/FluentControl.FcsHost.dll"
SIGNALS = [{"deviceId": DEVICE, "sensorId": "main", "signalId": s} for s in ("level", "illuminance")]


def rpc(base, token_file):
    """Use only with this lab's loopback HTTP origin. The token never goes in the URL."""
    token = token_file.read_text(encoding="ascii").strip()

    def call(operation, **fields):
        body = json.dumps({"operation": operation, **fields}, allow_nan=False).encode()
        request = urllib.request.Request(base + "/rpc", body, {
            "Origin": base, "Content-Type": "application/json", "Authorization": "Bearer " + token,
        })
        with HTTP.open(request, timeout=6) as response:
            return json.load(response)
    return call


def observations(read):
    """Each cursor belongs to this signal set. Do not reuse the old values after reset or expiry."""
    cursor = None
    while True:
        frame = read("subscriptions.read", arguments={
            "signals": SIGNALS, "cursor": cursor, "waitMilliseconds": 1000,
        })
        cursor = frame["cursor"]
        if frame["reset"]:
            raise RuntimeError("Gateway restarted. Check device identity and reopen the subscription.")
        values, counters = {}, {}
        for sample in frame["samples"]:
            key = {k: sample[k] for k in ("deviceId", "sensorId", "signalId")}
            if key in SIGNALS and sample["status"] == "ready" and sample["valid"] and sample["fresh"]:
                values[key["signalId"]] = sample["value"]
                counters[key["signalId"]] = sample["sequence"]
        yield values, counters


def check_readback(stream, level, previous=None):
    # Only this simulator defines a deterministic conversion between percent and lux.
    expected = {"level": level, "illuminance": 20 + 2.5 * level}
    deadline = time.monotonic() + 12
    for values, counters in stream:
        if values == expected and (previous is None or all(counters[k] > previous[k] for k in expected)):
            print(f"Readback: {level}% / {values['illuminance']:g} lx", flush=True)
            return counters
        if time.monotonic() > deadline:
            raise RuntimeError("No matching fresh readings. Inspect the device before sending another command.")


def demo(folder, dotnet, level, interactive):
    with laboratory(folder, [dotnet, str(HOST)], control=level is not None) as (base, host, lamp):
        read = rpc(base, folder / "gateway.token")
        with running(lamp) as node:
            wait_for(lambda: any(d["deviceId"] == DEVICE and d["status"] == "online"
                                 for d in read("list")["devices"]), node)
            stream = observations(read)
            initial = check_readback(stream, 40)
            if level is not None:
                manage = rpc(base, folder / "manager.token")
                caps = manage("network.controls", deviceId=DEVICE)
                controls = {item["id"] for item in caps["controls"]}
                if not caps["online"] or not caps["enabled"] or "level" not in controls:
                    raise RuntimeError("Lamp control is not available")
                reply = manage("network.invoke", deviceId=DEVICE, arguments={
                    "id": "level", "revision": caps["revision"], "value": level,
                })
                print("Action:", reply["status"], flush=True)
                if reply["status"] != "confirmed":
                    raise RuntimeError("Check the device. No automatic retry.")
                check_readback(stream, level, initial)
            if interactive:
                print(f"Manager: {base}/\nTemporary management token file: {folder / 'manager.token'}")
                input("Press Enter to stop and remove the temporary files. ")
    print("PASS: isolated network node demo")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--read-only", action="store_true", help="Disable the lamp control grant")
    mode.add_argument("--level", type=int, default=65, help="Simulated brightness, 0..100 (default 65)")
    parser.add_argument("--interactive", action="store_true", help="Keep the temporary manager available until Enter")
    args = parser.parse_args()
    if not 0 <= args.level <= 100:
        parser.error("--level must be between 0 and 100")
    dotnet = shutil.which("dotnet")
    if not dotnet or not HOST.is_file():
        parser.error("Install the .NET 10 SDK and run: dotnet build src/FluentControl.FcsHost -c Release")
    with tempfile.TemporaryDirectory(prefix="fcs-lamp-") as temp:
        demo(Path(temp), dotnet, None if args.read_only else args.level, args.interactive)
