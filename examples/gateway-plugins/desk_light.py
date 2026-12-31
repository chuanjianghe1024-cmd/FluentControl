"""Publish live lux readings from stdin, one line per sample, to a local Gateway."""
import argparse
import math
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "tools" / "gateway-adapters"))
from common import Publisher, load


def parse_lux(line):
    """A failed read must not be interpreted as darkness."""
    try:
        value = float(line)
    except ValueError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


def main():
    config = load(HERE / "adapters.json")
    grant = config["adapters"][0]
    signal = grant["signals"][0]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--token-file", required=True, type=Path)
    parser.add_argument("--port", type=int, default=config["listenPort"])
    args = parser.parse_args()
    publisher = Publisher({
        "adapterId": grant["id"],
        "endpoint": {"port": args.port, "tokenFile": str(args.token_file.resolve())},
        "inputs": [signal],
    })
    for line in sys.stdin:
        received = time.time()
        lux = parse_lux(line)
        publisher.put(signal, lux, received=received)
        # Preserve the original timestamp if two manual inputs arrive together.
        time.sleep(max(0, publisher.next_send - time.monotonic()))
        if not publisher.flush():
            raise SystemExit("Sample not confirmed. Check the local port, grant, token and age.")
        print("accepted invalid" if lux is None else f"accepted {lux:g} lx", flush=True)


if __name__ == "__main__":
    main()
