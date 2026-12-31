"""A simulated lamp speaking fcs-network/1. Python 3.10+, standard library only."""
import argparse
import asyncio
import json
from pathlib import Path
import re
import ssl
import sys


PROTOCOL = "fcs-network/1"
LIMIT = 32768


def hello(node_id, token):
    return {
        "protocol": PROTOCOL, "type": "hello", "id": node_id, "token": token,
        "signals": [
            {"id": "illuminance", "label": "环境照度", "unit": "lx", "valueType": "number"},
            {"id": "level", "label": "灯光亮度", "unit": "%", "valueType": "integer"},
        ],
        "controls": [
            {"id": "level", "label": "亮度", "valueType": "integer",
             "min": 0, "max": 100, "unit": "%"},
        ],
    }


class Lamp:
    def __init__(self):
        self.level = 40
        self.sequence = 0

    def sample(self):
        # Replace with a fresh sensor reading and actual output feedback.
        self.sequence += 1
        return {"type": "data", "sequence": self.sequence,
                "values": {"illuminance": 20 + 2.5 * self.level, "level": self.level}}

    def invoke(self, command):
        request = command.get("requestId")
        if command.get("type") != "invoke" or not isinstance(request, str) or not request:
            raise ValueError("Invalid command envelope")
        level = command.get("value")
        # Validate again at the device. Python bool is a subclass of int.
        ok = command.get("id") == "level" and type(level) is int and 0 <= level <= 100
        if ok:
            self.level = level
        return {"type": "result", "requestId": request, "ok": ok}


async def receive(reader):
    line = await reader.readline()
    if not line:
        raise EOFError
    if not line.endswith(b"\n") or len(line) > LIMIT + 1:
        raise ValueError("Missing or oversized frame")
    message = json.loads(line.decode("utf-8"))
    if not isinstance(message, dict):
        raise ValueError("Expected a JSON object")
    return message


async def send(writer, message):
    payload = json.dumps(message, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(payload) > LIMIT:
        raise ValueError("Oversized frame")
    writer.write(payload + b"\n")
    await asyncio.wait_for(writer.drain(), 3)


async def run(args):
    token = args.token_file.read_text(encoding="ascii").strip()
    if not re.fullmatch("[0-9a-f]{64}", token):
        raise ValueError("Invalid token file")
    context = ssl.create_default_context(cafile=str(args.ca))
    reader, writer = await asyncio.wait_for(asyncio.open_connection(
        args.host, args.port, ssl=context, server_hostname=args.host, limit=LIMIT), 10)
    try:
        await send(writer, hello(args.id, token))
        try:
            ready = await asyncio.wait_for(receive(reader), 10)
        except EOFError as exc:
            raise ValueError("Connection refused before ready") from exc
        if (ready.get("type") != "ready" or ready.get("protocol") != PROTOCOL
                or ready.get("deviceId") != "ext-net-" + args.id):
            raise ValueError("Gateway did not accept this node")
        print(f"Ready: {ready['deviceId']} (simulated)", flush=True)
        lamp = Lamp()
        while True:
            await send(writer, lamp.sample())
            try:
                request = await asyncio.wait_for(receive(reader), 1)
            except asyncio.TimeoutError:
                continue
            result = lamp.invoke(request)
            await send(writer, result)
            print(f"Accepted: {result['ok']}, level: {lamp.level}%", flush=True)
    finally:
        writer.close()
        await asyncio.wait_for(writer.wait_closed(), 3)


def self_test():
    lamp = Lamp()
    first = lamp.sample()
    change = {"type": "invoke", "requestId": "demo", "id": "level", "value": 65}
    if lamp.invoke(change) != {"type": "result", "requestId": "demo", "ok": True}:
        raise RuntimeError("Expected an acknowledgement")
    for invalid in (True, 101, -1, None, 4.5, "42"):
        if lamp.invoke({**change, "value": invalid})["ok"]:
            raise RuntimeError("Unexpected value accepted")
    if lamp.invoke({**change, "id": "unknown"})["ok"]:
        raise RuntimeError("Unexpected control accepted")
    if first["sequence"] != 1 or lamp.sample() != {
            "type": "data", "sequence": 2, "values": {"illuminance": 182.5, "level": 65}}:
        raise RuntimeError("Unexpected readback")
    print("PASS: simulated readings, controls and rejection checks (offline)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="Offline, no connection or files")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9444)
    parser.add_argument("--id", default="desk")
    parser.add_argument("--ca", type=Path, help="Gateway CA certificate in PEM format")
    parser.add_argument("--token-file", type=Path, help="Private token file for this node only")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return
    if not args.ca or not args.token_file:
        parser.error("Specify --ca and --token-file or use --self-test")
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass
    except EOFError:
        print("Gateway closed the connection.")
    except ssl.SSLCertVerificationError:
        sys.exit("Gateway certificate check failed. Check the trusted CA and host name.")
    except (OSError, ValueError, OverflowError, RecursionError, asyncio.TimeoutError) as exc:
        sys.exit(f"Node disconnected ({type(exc).__name__}). Check gateway, ID, grant and files.")


if __name__ == "__main__":
    main()
