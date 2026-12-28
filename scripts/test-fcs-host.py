"""Exercise the real HTTP boundary; accepts an executable command after the script."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

with tempfile.TemporaryDirectory(prefix="fcs-host-") as folder:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ, FCS_DATA=folder, ASPNETCORE_URLS=base)
    with open(Path(folder) / "host.log", "w+") as log:
        command = sys.argv[1:]
        if command[:1] == ["--docker"]:
            command = ["docker", "run", "--rm", "--network", "host", "--user", str(os.getuid()),
                       "-e", "FCS_DATA", "-e", "ASPNETCORE_URLS", "-v", f"{folder}:{folder}", command[1]]
        process = subprocess.Popen(command, env=env, stdout=log, stderr=log)
        try:
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError("Host exited during startup")
                try:
                    with urllib.request.urlopen(base + "/healthz", timeout=1) as response:
                        assert response.status == 200
                    break
                except (OSError, urllib.error.URLError):
                    time.sleep(0.1)
            else:
                raise RuntimeError("Host did not start")
            token = (Path(folder) / "gateway.token").read_text().strip()

            manager_token = (Path(folder) / "manager.token").read_text().strip()
            assert manager_token != token
            for path, content_type in [("/", "text/html"), ("/manager.js", "text/javascript")]:
                with urllib.request.urlopen(base + path) as reply:
                    assert content_type in reply.headers["Content-Type"]
                    assert reply.headers["Cache-Control"] == "no-store"
                    assert "frame-ancestors 'none'" in reply.headers["Content-Security-Policy"]
                    assert len(reply.read()) > 100

            def call(body, credential=None, origin=None):
                headers = {"Content-Type": "application/json"}
                if origin:
                    headers["Origin"] = origin
                if credential:
                    headers["Authorization"] = "Bearer " + credential
                request = urllib.request.Request(base + "/rpc", data=body, headers=headers)
                try:
                    with urllib.request.urlopen(request, timeout=6) as reply:
                        return reply.status, json.load(reply)
                except urllib.error.HTTPError as error:
                    return error.code, None

            assert call(b'{"operation":"status"}')[0] == 401
            assert call(b'{"operation":"status"}', "0" * 64)[0] == 401
            status, body = call(b'{"operation":"status"}', token)
            assert status == 200 and body["protocol"] == "fcs-gateway/1"
            assert call(b'{"operation":"usb.manage"}', token)[0] == 400
            assert call(b'{"operation":"shutdown"}', token)[0] == 400
            assert call(b'{"operation":"node.request","deviceId":"test","command":"sampling.set"}', token)[0] == 400
            assert call(b'{"operation":"status","operation":"list"}', token)[0] == 400
            assert call(b" " * 4097, token)[0] in (400, 413)
            assert call(b'{"operation":"manager.capabilities"}', token)[0] == 403
            status, body = call(b'{"operation":"manager.capabilities"}', manager_token, base)
            assert status == 200 and body["managerVersion"] == 1
            assert body["capabilities"]["nodeConfiguration"] and not body["capabilities"]["usbManagement"]
            assert call(b'{"operation":"manager.capabilities"}', manager_token, "https://evil.example")[0] == 403
            assert call(b'{"operation":"list"}', token, "https://evil.example")[0] == 403
            save = b'{"operation":"nodes.save","deviceId":"manual-c3","ip":"192.168.1.250"}'
            assert call(save, token)[0] == 403
            assert call(save, manager_token, "https://evil.example")[0] == 403
            assert call(save, manager_token, base)[0] == 200
            config = json.loads((Path(folder) / "nodes.json").read_text())
            assert config["Nodes"] == [{"DeviceId": "manual-c3", "Ip": "192.168.1.250"}]
            status, body = call(b'{"operation":"list"}', token)
            assert status == 200 and body["devices"][0]["deviceId"] == "manual-c3"
            tree = b'{"operation":"gateway.snapshot"}'
            detail = b'{"operation":"node.request","command":"gateway.snapshot","deviceId":"manual-c3"}'
            assert call(tree)[0] == 401 and call(tree, token)[0] == 403
            order = b'{"operation":"gateway.controlOrder","arguments":{"revision":0,"paused":true,"order":[]}}'
            assert call(order)[0] == 401 and call(order, token)[0] == 403
            assert call(order, manager_token, "https://evil.example")[0] == 403
            assert call(detail, token)[0] == 403
            assert call(tree, manager_token, "https://evil.example")[0] == 403
            status, snapshot = call(tree, manager_token, base)
            assert status == 200 and snapshot["labelsAvailable"] and not snapshot["mounts"]
            gateway = snapshot["gateway"]
            assert gateway["gatewayId"] == (Path(folder) / "gateway.id").read_text()
            assert gateway["workingSetBytes"] > 0 and gateway["totalDevices"] == 1
            assert gateway["subscriptionSignals"] == gateway["subscriptionDevices"] == 0
            assert token not in json.dumps(snapshot) and manager_token not in json.dumps(snapshot)

            def label(**patch):
                args = dict(kind="device", id="manual-c3", name=" 测试光照 ", location="书房")
                args.update(patch)
                return json.dumps({"operation": "gateway.label", "arguments": args}).encode()

            assert call(label(), token)[0] == 403
            assert call(label(), manager_token, "https://evil.example")[0] == 403
            for invalid in [label(id="absent"), label(kind="gateway"), label(name="a" * 65), label(location="a" * 129),
                            label(location="bad\nvalue"), label(name=None), label(ip="192.168.1.77"), label(kind="mounted")]:
                assert call(invalid, manager_token, base)[0] == 400
            assert call(label(), manager_token, base)[1]["saved"]
            assert call(label(kind="gateway", id=gateway["gatewayId"], name="家庭网关"), manager_token, base)[1]["saved"]
            updated = call(tree, manager_token, base)[1]
            assert updated["gateway"]["name"] == "家庭网关" and updated["devices"][0]["name"] == "测试光照"
            assert "location" not in call(b'{"operation":"list"}', token)[1]["devices"][0]
            assert call(label(name="", location=""), manager_token, base)[1]["saved"]
            assert call(tree, manager_token, base)[1]["devices"][0]["location"] == ""
            for ip in ["127.0.0.1", "8.8.8.8", "http://192.168.1.1", "169.254.169.254"]:
                assert call(json.dumps({"operation": "nodes.save", "deviceId": "bad", "ip": ip}).encode(), manager_token)[0] == 400
            assert call(b'{"operation":"scripts.list"}', manager_token)[0] == 200
            assert call(b'{"operation":"usb.manage"}', manager_token)[0] == 400
            assert call(b'{"operation":"recovery.start"}', manager_token)[0] == 400
            assert call(b'{"operation":"node.request","deviceId":"manual-c3","command":"sampling.set"}', manager_token)[0] == 400
            assert call(b'{"operation":"node.request","deviceId":"manual-c3","command":"module.scan"}', manager_token)[0] == 400
            assert call(b'{"operation":"node.request","deviceId":"manual-c3","command":"module.remove","arguments":{"sensorId":"ambient-01"}}', manager_token)[0] == 400
            assert call(b'{"operation":"node.request","deviceId":"manual-c3","command":"operations.list","transport":"usb"}', manager_token)[0] == 400
            assert call(b'{"operation":"nodes.remove","deviceId":"manual-c3"}', token)[0] == 403
            assert call(b'{"operation":"nodes.remove","deviceId":"manual-c3"}', manager_token)[0] == 200
            assert json.loads((Path(folder) / "nodes.json").read_text())["Nodes"] == []
            print("Manager assets, split credentials, origin checks and persistent node registration passed.")
            print("HTTP boundary passed: authentication, protocol, USB/write/shutdown rejection, duplicate and size limits.")
        except BaseException:
            log.flush()
            log.seek(0)
            print(log.read()[-12000:], file=sys.stderr)
            raise
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
