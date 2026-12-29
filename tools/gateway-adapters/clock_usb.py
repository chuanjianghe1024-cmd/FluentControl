"""Set a verified C3's sample UTC anchor using the local PC clock. No Internet needed."""
import argparse
import sys
import time

from terminal_usb import SetupError, UsbLink, check, matches, open_port
from ownership_usb import C3, directory, signed_request


class ClockNode(UsbLink):
    device_pattern = r"c3-bh1750-[0-9a-f]{12}"
    def request(self, operation, **arguments):
        if matches(self.device,C3) and (directory()/(self.device+".json")).exists():
            return signed_request(self, operation, arguments)
        return super().request(operation, **arguments)

    reply_limit = 32768

    def sync(self):
        check(matches(self.device, self.device_pattern), "Specify the exact C3 ID")
        info = self.request("node.info")
        check(info["hardware"]["model"] == info["device"]["model"] == "fcs-c3-supermini"
              and info["device"]["id"] == self.device, "Unexpected clock source")
        actions = [op for op in self.request("operations.list")["operations"] if op["id"] == "clock.sync"]
        check(len(actions) == 1 and actions[0]["transports"] == ["usb"]
              and actions[0]["state"] == "available" and actions[0]["access"] == "write"
              and actions[0]["scope"] == "device" and
              {(p["name"], p["type"], p["required"]) for p in actions[0]["parameters"]} ==
              {("deviceId","string",True), ("utcMs","integer",True)}, "Missing USB clock support")
        ms = time.time_ns() // 1000000
        check(1704067200000 <= ms < 4102444800000, "Check the computer clock")
        started = time.monotonic()
        answer = self.request("clock.sync", deviceId=self.device, utcMs=ms)["extensions"]["fcs.clock"]
        elapsed = round((time.monotonic()-started)*1000)
        check(answer["utcMs"] == ms and answer["validForMs"] == 86400000
              and matches(answer["bootId"], r"[a-f0-9]{32}"), "Invalid clock receipt")
        return elapsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True)
    parser.add_argument("--device", required=True)
    args = parser.parse_args()
    with open_port(args.port) as port:
        elapsed = ClockNode(port, args.device).sync()
    print("C3 UTC anchor accepted for this boot, up to 24 hours. Round trip (ms):", elapsed)
    if elapsed > 500:
        print("USB latency is high. Check host time and resync before comparing seconds.", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except (SetupError, OSError, KeyError, ValueError, TypeError, AttributeError):
        sys.exit("Clock sync not confirmed. Check the serial port, firmware, device ID and host time.")
