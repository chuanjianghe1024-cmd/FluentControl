"""Exercise desk_light.py and notify.json without hardware or network effects."""
import argparse
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
HOST = ROOT / "src/FluentControl.FcsHost/bin/Release/net10.0/FluentControl.FcsHost.dll"
JOB = HERE / "notify.json"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def request(port_number, data=None, token=None):
    client = http.client.HTTPConnection("127.0.0.1", port_number, timeout=0.75 if data is None else 4)
    try:
        if data is None:
            client.request("GET", "/healthz")
        else:
            client.request("POST", "/rpc", json.dumps(data),
                           {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        response = client.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Host returned HTTP {response.status}")
        return json.loads(response.read())
    finally:
        client.close()


def until(host, check, description):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if host.poll() is not None:
            raise RuntimeError(f"Host stopped with exit code {host.returncode}")
        try:
            result = check()
            if result:
                return result
        except (ConnectionRefusedError, TimeoutError):
            # These polls are read-only. A cold Windows Host may not have bound its port yet.
            pass
        time.sleep(.15)
    raise TimeoutError(description)


def verify(directory, command):
    http_port, producer_port = port(), port()
    while http_port == producer_port:
        producer_port = port()
    config = read(HERE / "adapters.json")
    grant = config["adapters"][0]
    job = read(JOB)
    if grant["enabled"] or job["enabled"]:
        raise ValueError("Keep the example grants and jobs disabled in the repository.")
    config["listenPort"] = producer_port
    grant["enabled"] = True
    (directory / "adapters.json").write_text(json.dumps(config), encoding="utf-8")
    (directory / "nodes.json").write_text('{"Discover": false, "Nodes": []}', encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("FCS_", "ASPNETCORE_", "KESTREL__", "DOTNET_KESTREL__"))}
    env.update(FCS_DATA=str(directory), FCS_PYTHON=sys.executable,
               ASPNETCORE_URLS=f"http://127.0.0.1:{http_port}")

    def dry_run(*args):
        output = subprocess.check_output([*command, *args], env=env, cwd=directory, timeout=15)
        return json.loads(output)

    if not dry_run("--script-validate", JOB)["ok"]:
        raise AssertionError("Script validation failed")
    print("PASS script validation")
    # The job stays outside scripts/. Only the CLI evaluates it in dry-run mode.
    host = subprocess.Popen(command, cwd=directory, env=env, stdout=subprocess.DEVNULL)
    try:
        until(host, lambda: request(http_port)["running"], "Host startup")
        token = (directory / "gateway.token").read_text().strip()
        producer = directory / "adapter-tokens" / (grant["id"] + ".token")
        selector = job["inputs"][0].copy()
        name = selector.pop("name")
        body = {"operation": "subscriptions.read", "arguments": {
            "signals": [selector], "waitMilliseconds": 500}}

        def observe(expected):
            row = request(http_port, body, token)["samples"][0]
            valid = expected is not None
            if (row["valid"] is valid and row["fresh"] is valid and row["value"] == expected
                    and (not valid or row["unit"] == "lx" and row["status"] == "ready")):
                return row

        worker = [sys.executable, "-B", HERE / "desk_light.py", "--token-file", producer,
                  "--port", str(producer_port)]
        with subprocess.Popen(worker, cwd=directory, stdin=subprocess.PIPE, text=True,
                              stdout=subprocess.DEVNULL) as adapter:
            def publish(line):
                time.sleep(.15)
                adapter.stdin.write(line + "\n")
                adapter.stdin.flush()

            fixture = directory / "signals.json"
            for lux, actions in [(120, [{"action": "rearm"}]), (250, []),
                                 (450, [{"action": "https", "target": "notice", "data": {"lux": 450}}])]:
                publish(str(lux))
                sample = until(host, lambda: observe(lux), f"Expected {lux} lx")
                fixture.write_text(json.dumps({name: sample}), encoding="utf-8")
                result = dry_run("--script-test", JOB, fixture)
                if result["actions"] != actions:
                    raise AssertionError(result)
                print(f"PASS {lux} lx -> {json.dumps(actions)}")
            publish("?")
            until(host, lambda: observe(None), "Invalid input must not yield a valid reading")
            publish("0")
            until(host, lambda: observe(0), "Zero must remain valid")
            until(host, lambda: observe(None), "An expired sample must lose its value")
        if adapter.returncode:
            raise RuntimeError(f"Adapter stopped with exit code {adapter.returncode}")
        print("PASS invalid input, zero and expiry")
    finally:
        host.terminate()
        try:
            host.wait(timeout=5)
        except subprocess.TimeoutExpired:
            host.kill()
            host.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dotnet", default="dotnet")
    parser.add_argument("--host", type=Path, default=HOST)
    args = parser.parse_args()
    if not args.host.is_file():
        parser.error("Build src/FluentControl.FcsHost in Release mode or specify --host PATH_TO_DLL.")
    with tempfile.TemporaryDirectory() as temporary:
        verify(Path(temporary), [args.dotnet, str(args.host.resolve())])
