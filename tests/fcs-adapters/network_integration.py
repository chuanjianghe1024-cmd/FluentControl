"""Check a real Gateway Host with the sample lamp on loopback. Pass the host command as arguments."""
import json
from pathlib import Path
import sys
import tempfile
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "examples/network-nodes"))
from lab import DEVICE, HTTP, laboratory, running, wait_for


def main(folder, command):
    def call(operation, *, admin=False, expected=200, **params):
        body = json.dumps({"operation": operation, **params}).encode()
        headers = {"Content-Type": "application/json", "Origin": base,
                   "Authorization": "Bearer " + (manager if admin else reader)}
        try:
            with HTTP.open(urllib.request.Request(base + "/rpc", body, headers), timeout=6) as response:
                assert response.status == expected, operation
                return json.load(response)
        except urllib.error.HTTPError as error:
            assert error.code == expected, (operation, error.code)
            return None

    def online():
        return any(row["deviceId"] == DEVICE and row["status"] == "online" for row in call("list")["devices"])

    def reading():
        frame = call("node.request", deviceId=DEVICE, command="data.read",
                     arguments={"mode": "latest", "signalId": "illuminance"})
        return frame["result"]["data"][0]["value"]

    def subscribed():
        signals = [{"deviceId": DEVICE, "sensorId": "main", "signalId": "illuminance"}]
        return call("subscriptions.read", arguments={"signals": signals, "waitMilliseconds": 500})["samples"][0]["value"]

    with laboratory(folder, command) as (base, host, lamp):
        manager = (folder / "manager.token").read_text().strip()
        reader = (folder / "gateway.token").read_text().strip()
        with running(lamp) as node:
            wait_for(online, node)
            wait_for(lambda: reading() == 120 and subscribed() == 120, node)
            tree = call("gateway.snapshot", admin=True)
            assert any(d["deviceId"] == DEVICE and d["adapterKind"] == "network" for d in tree["devices"])
            sensors = call("node.request", deviceId=DEVICE, command="sensors.list")["result"]["sensors"]
            assert sensors[0]["signals"][0]["label"] == "环境照度"
            call("network.controls", deviceId=DEVICE, expected=403)
            caps = call("network.controls", deviceId=DEVICE, admin=True)
            assert caps["enabled"] and caps["controls"][0]["id"] == "level"
            change = {"id": "level", "revision": caps["revision"], "value": 65}
            call("network.invoke", deviceId=DEVICE, arguments=change, expected=403)
            call("network.invoke", deviceId=DEVICE, arguments={**change, "value": 101}, admin=True, expected=400)
            result = call("network.invoke", deviceId=DEVICE, arguments=change, admin=True)
            assert result["status"] == "confirmed"
            wait_for(lambda: reading() == 182.5 and subscribed() == 182.5, node)
        wait_for(lambda: not online() and reading() is None and subscribed() is None, host)
        with running(lamp) as node:
            wait_for(online, node)
            call("network.invoke", deviceId=DEVICE, arguments=change, admin=True, expected=400)
            wait_for(lambda: reading() == 120 and subscribed() == 120, node)
    print("PASS: TLS lamp, read, subscription, manager grant, control, readback, disconnect, reconnect")


if __name__ == "__main__":
    if not sys.argv[1:]:
        sys.exit("Pass the Gateway Host executable command as arguments")
    with tempfile.TemporaryDirectory(prefix="fcs-net-") as temp:
        main(Path(temp), sys.argv[1:])
