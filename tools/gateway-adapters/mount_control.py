"""Opt-in, direct-parent control for Gateway mounts. No pass-through RPC or script execution."""
import hmac
import json
import os
from pathlib import Path
import sys
import secrets
import threading
import time

from common import ACCESS_PINS, fields, is_c3, load, require_access, utc
from gateway_mount import FAILURES, gateway_id, identifier, local_credentials, post, require, secret
from mount_authority import Authority
# Use the same restricted, local action implementations as the optional site client.
from cloud_link import PERIODS, desktop, send_wol, set_sampling, validate_device

PROTOCOL = "fcs-mount/2"
PATH = "/mount/control"
BASE = ("protocol", "source", "peer", "operation")


def permissions(rows, gateway):
    """Compile exact aliases to local actions. No peer-chosen device, address or port."""
    require(isinstance(rows, list) and 1 <= len(rows) <= 16)
    actions = {}
    for row in rows:
        alias = identifier(row["alias"])
        require(alias not in actions)
        if row["action"] == "wol.send":
            fields(row, ("alias", "action", "desktop"))
            desktop(row["desktop"])
        else:
            fields(row, ("alias", "action", "deviceId", "periods"), ACCESS_PINS)
            require(row["action"] == "sampling.set" and os.name == "nt" and gateway == {"pipe": True})
            validate_device(row["deviceId"])
            require_access(row)
            values = row["periods"]
            require(isinstance(values, list) and 1 <= len(values) <= len(PERIODS)
                    and all(v in PERIODS for v in values) and len(set(values)) == len(values))
        actions[alias] = row
    return actions


def replace_json(path, value):
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class Control:
    """The child owns all decisions. The manager can reorder existing grants or pause them."""
    def __init__(self, directory, export, grants):
        self.directory, self.export = directory, export
        self.order_file = directory / "mount-control-order.json"
        self.snapshot_file = directory / "mount-control-state.json"
        reserved = local_credentials(directory) | {item[0] for item in export.grants.values()}
        if "tokenFile" in export.gateway:
            reserved.add(secret(export.gateway["tokenFile"]))
        self.grants = {}
        for row in grants:
            if "control" not in row:
                continue
            control = row["control"]
            fields(control, ("tokenFile", "actions"))
            token = secret(control["tokenFile"])
            require(token not in reserved)
            reserved.add(token)
            actions = permissions(control["actions"], export.gateway)
            self.grants[row["peer"]] = (token, control["tokenFile"], actions)
        require(self.grants)
        self.lock = threading.Lock()
        self.authority = Authority(directory, [])
        self.revision = 0
        self.order = list(self.grants)
        self.paused = False
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self._run, daemon=True)
        self._update()

    def start(self):
        self.worker.start()

    def close(self):
        self.stop.set()
        if self.worker.is_alive():
            self.worker.join()
        with self.lock:
            self.authority.close()
            self.snapshot_file.unlink(missing_ok=True)

    def _run(self):
        while not self.stop.wait(1):
            self._update()

    def _update(self):
        try:
            self.refresh()
            self._reported = False
        except FAILURES:
            # The control boundary also checks policy on every call. A bad order
            # must never take the independent read-only exporter down with it.
            if not getattr(self, "_reported", False):
                print("Cannot update mount control. Check the local order and data directory.", file=sys.stderr)
                self._reported = True

    def active(self, peer):
        token, path, _ = self.grants[peer]
        read, _, read_path = self.export.grants[peer]
        try:
            return secret(path) == token and secret(read_path) == read
        except FAILURES:
            return False

    def policy(self):
        try:
            try:
                policy = load(self.order_file)
                require(isinstance(policy, dict))
            except FileNotFoundError:
                require(self.revision == 0)
                policy = None
            if policy is not None:
                fields(policy, ("root", "revision", "order", "paused"))
                revision, order = policy["revision"], policy["order"]
                require(policy["root"] == self.export.own and type(policy["paused"]) is bool
                        and type(revision) is int and max(1, self.revision) <= revision < 2**31
                        and isinstance(order, list) and len(order) == len(self.grants)
                        and set(order) == set(self.grants))
                require(revision > self.revision or (self.order == order and self.paused == policy["paused"]))
                self.order, self.paused, self.revision = order, policy["paused"], revision
            enabled = [] if self.paused else [p for p in self.order if self.active(p)]
        except FAILURES:
            self.authority.configure([])
            raise
        self.authority.configure(enabled)

    def refresh(self):
        with self.lock:
            self.policy()
            parents = []
            for peer in self.order:
                role = self.authority.status(peer)["role"] if self.authority.is_online(peer) else "offline"
                actions = sorted({row["action"] for row in self.grants[peer][2].values()})
                parents.append(dict(gatewayId=peer, role=role, actions=actions))
            replace_json(self.snapshot_file, dict(root=self.export.own, updatedUtc=utc(),
                         revision=self.revision, paused=self.paused, parents=parents))

    def handle(self, request, authorization):
        peer = gateway_id(request["peer"])
        token, _, actions = self.grants[peer]
        require(request["source"] == self.export.own and request["protocol"] == PROTOCOL
                and hmac.compare_digest("Bearer " + token, authorization))
        # Do not queue work for another lease or block the read-only /mount endpoint.
        require(self.lock.acquire(timeout=0.25))
        try:
            self.policy()
            require(self.active(peer))
            op = request["operation"]
            if op in ("status", "heartbeat"):
                fields(request, BASE)
                result = (self.authority.heartbeat(peer) if op == "heartbeat" and not self.paused
                          else self.authority.status(peer))
                public = [{k: entry[k] for k in ("alias", "action", "periods") if k in entry}
                          for entry in actions.values()]
                result = dict(result, paused=self.paused, actions=public)
            elif op == "receipt":
                fields(request, (*BASE, "commandId"))
                result = self.authority.receipt(peer, identifier(request["commandId"]))
            else:
                require(op == "invoke" and not self.paused)
                result = self.invoke(peer, request, actions)
            return dict(protocol=PROTOCOL, source=self.export.own, peer=peer, **result)
        finally:
            self.lock.release()

    def invoke(self, peer, req, actions):
        fields(req, (*BASE, "term", "leaseId", "commandId", "expiresMs", "target", "action", "value"))
        target, cmd = identifier(req["target"]), identifier(req["commandId"])
        entry = actions[target]
        action, value = entry["action"], req["value"]
        require(action == req["action"] and type(req["term"]) is int and type(req["expiresMs"]) is int)
        if action == "wol.send":
            require(value is None)
        else:
            require(value in entry["periods"])

        def run():
            require(self.active(peer))
            if action == "wol.send":
                return send_wol(entry["desktop"])
            if is_c3(entry["deviceId"]):
                # Use only the child's fixed policy. A parent can never supply pins.
                return set_sampling(self.export.gateway, entry["deviceId"], value, entry)
            return set_sampling(self.export.gateway, entry["deviceId"], value)

        return self.authority.execute(peer, req["term"], identifier(req["leaseId"]), cmd,
                                      req["expiresMs"], action, target, value, run)


class Parent:
    """A single direct mount. Its read key never authorizes controller operations."""
    def __init__(self, mount, reserved):
        src = mount.cfg["source"]
        self.path = Path(src["controlTokenFile"])
        self.token = secret(self.path)
        require(self.token not in reserved and mount.own == mount.header["parentId"])
        reserved.add(self.token)
        self.mount = mount
        self.url = src["url"] + "/control"

    def call(self, operation, **args):
        peer, source = self.mount.own, self.mount.header["gatewayId"]
        require(self.token == secret(self.path) and self.mount.token == secret(self.mount.cfg["source"]["tokenFile"]))
        request = dict(protocol=PROTOCOL, peer=peer, source=source, operation=operation, **args)
        reply = post(self.url, self.token, request, control=True, **self.mount.access)
        require(reply["protocol"] == PROTOCOL and reply["peer"] == peer and reply["source"] == source)
        return reply

    def heartbeat(self):
        try:
            self.call("heartbeat")
        except FAILURES:
            pass  # Loss of the independent control channel must not interrupt telemetry.

    def command(self, args):
        if args.mode == "receipt":
            return self.call("receipt", commandId=identifier(args.command_id))
        current = self.call("status")
        if args.mode == "status":
            current.pop("leaseId", None)
            return current
        require(args.mode == "invoke" and current["role"] == "primary" and not current["paused"])
        action = "wol.send" if args.interval is None else "sampling.set"
        target = identifier(args.target)
        require(any(row["alias"] == target and row["action"] == action for row in current["actions"]))
        cmd = identifier(args.command_id) if args.command_id else secrets.token_hex(16)
        # The operator can look up this ID even if the reply is lost. Never retry a write.
        print(json.dumps(dict(commandId=cmd)), flush=True)
        return self.call("invoke", term=current["term"], leaseId=current["leaseId"], commandId=cmd,
                         expiresMs=int(time.time()*1000) + 5000, target=target, action=action, value=args.interval)
