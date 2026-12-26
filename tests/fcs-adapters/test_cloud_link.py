from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/gateway-adapters"))
import cloud_link as link

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
except ImportError:
    ec = None

ORIGIN = "https://control.example"
TARGET = dict(mac="02:00:00:00:00:01", subnet="192.168.1.0/24")


class LocalPolicy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "worker"
        with redirect_stdout(io.StringIO()) as output, patch.object(link, "post") as post:
            link.init(self.home, ORIGIN, "c3-desk")
            post.assert_not_called()
        self.claim = output.getvalue().strip()
        self.client = link.Link(self.home)

    def test_init_claim_does_not_disclose_token_or_grant_actions(self):
        token = self.client.token
        self.assertEqual(self.claim, self.client.id + "." + link.sha(token.encode("ascii")).hex())
        self.assertNotIn(token, self.claim)
        self.assertFalse(self.client.cfg["allow"])
        self.assertFalse(self.client.cfg["telemetry"])
        with self.assertRaises(FileExistsError):
            link.init(self.home, ORIGIN, "c3-desk")
        with self.assertRaises(ValueError):
            self.client.poll()
        if os.name != "nt":
            self.home.chmod(0o755)
            with self.assertRaises(ValueError):
                link.Link(self.home)
            self.home.chmod(0o700)
            (self.home / "link.token").chmod(0o644)
            with self.assertRaises(ValueError):
                link.Link(self.home)

    def test_no_http_redirect_proxy_or_foreign_origin(self):
        for origin in ["http://control.example", "https://a@control.example", ORIGIN + "/path",
                       ORIGIN + "?token", ORIGIN + "#fragment", ORIGIN + "\n", "https://control.example:443"]:
            with self.assertRaises(ValueError):
                link.origin_host(origin)
        with patch.object(link.http.client, "HTTPSConnection") as connect:
            conn = connect.return_value
            conn.getresponse.return_value.status = 307
            with self.assertRaises(ValueError):
                self.client.request("pair")
            connect.assert_called_once()
            self.assertEqual(connect.call_args.args[0], "control.example")
            conn.request.assert_called_once()
            method, path, body, headers = conn.request.call_args.args
            self.assertEqual((method, path), ("POST", "/api/fcs/link"))
            self.assertEqual(json.loads(body), {"op": "pair", "id": self.client.id})
            self.assertEqual(headers["Authorization"], "Bearer " + self.client.token)

    def test_challenge_matches_website_vector(self):
        # Produced independently with the website's TypeScript intentChallenge().
        args = ("12345678-1234-4234-8234-123456789abc", "413", "00112233445566778899aabbccddeeff",
                "sampling.set", "5000")
        challenge = link.command_challenge(*args, "12345678-1234-4234-8234-123456789abd")
        self.assertEqual(challenge, "OYernrX-9BUDvFQXZbDnjLvkyiePUeONBvvRLmc9Q0w")
        for bad in (None, "", "12345678-1234-4234-8234-123456789ABC", "12345678-1234-1234-8234-123456789abc"):
            with self.assertRaises(ValueError):
                link.command_challenge(*args, bad)

    def test_deny_unknown_actions_invalid_targets_and_virtual_ids(self):
        for owner in (1, "", "01", "-42", "2147483648", "1\n2"):
            with self.assertRaises(ValueError):
                link.validate_owner(owner)
        for bad in [dict(allow=["plugin.run"]), dict(deviceId="ext-remote-01"),
                    dict(allow=["sampling.set"], gateway=None), dict(telemetry=True, gateway=None),
                    dict(allow=["wol.send"], desktop=dict(TARGET, mac="ff:ff:ff:ff:ff:ff")),
                    dict(allow=["wol.send"], desktop=dict(TARGET, subnet="8.8.8.0/24")),
                    dict(allow=["wol.send"], desktop=dict(TARGET, port=8000)), dict(tokenFile="../untrusted")]:
            with self.assertRaises(ValueError):
                link.validate(dict(self.client.cfg, **bad))

    def test_udp_is_one_fixed_local_packet(self):
        with patch.object(link.socket, "socket") as new:
            sock = new.return_value.__enter__.return_value
            sock.sendto.return_value = 102
            self.assertEqual(link.send_wol(TARGET), "sent")
            sock.sendto.assert_called_once_with(b"\xff"*6 + bytes.fromhex("020000000001")*16, ("192.168.1.255", 9))

    def test_sampling_windows_pipe_has_one_device_and_checked_usb_receipt(self):
        with patch.object(link.os, "name", "nt"), patch.object(link, "rpc") as rpc:
            cfg = dict(sensorId="ambient-01", enabled=True, intervalMs=5000)
            rpc.return_value = dict(protocol="fcs-gateway/1", transport="usb", result=dict(
                ok=True, protocol="fcs-node/2", deviceId="c3-desk", sampling=[cfg]))
            self.assertEqual(link.set_sampling({"pipe": True}, "c3-desk", "5000"), "applied")
            rpc.assert_called_once_with({"pipe": True}, dict(operation="node.request", deviceId="c3-desk",
                port="AUTO", command="sampling.set", arguments=cfg))
            rpc.return_value["transport"] = "lan"
            with self.assertRaises(ValueError):
                link.set_sampling({"pipe": True}, "c3-desk", "5000")
            with self.assertRaises(ValueError):
                link.set_sampling({"pipe": True}, "c3-desk", "200")
            self.assertEqual(rpc.call_count, 2)

    def test_local_lux_only_age_and_replay(self):
        row = dict(deviceId="c3-desk", sensorId="ambient-01", signalId="illuminance", fresh=True, valid=True,
                   status="ready", unit="lx", valueType="number", sampleAgeMilliseconds=40,
                   maxAgeMilliseconds=5000, sequence=2, uptimeMs=5000, value=54.5, extra="private")
        with patch.object(link, "subscriptions", return_value=[row]):
            sample = self.client.sample()
            self.assertEqual(set(sample), {"value", "ageMs", "sequence"})
            self.assertGreaterEqual(sample["ageMs"], 40)
            self.assertIsNone(self.client.sample())
            row.update(uptimeMs=5200, sequence=1)
            self.assertIsNone(self.client.sample())
            row.update(uptimeMs=100)
            self.assertEqual(self.client.sample()["sequence"], 1)
        for invalid in [dict(sequence=2**53), dict(sequence=True), dict(fresh=False), dict(value=float("nan")),
                        dict(sampleAgeMilliseconds=60001), dict(unit="Cel"), dict(status="stale"),
                        dict(sampleAgeMilliseconds=5001), dict(sensorId="unknown")]:
            with patch.object(link, "subscriptions", return_value=[dict(row, **invalid)]), self.assertRaises(ValueError):
                self.client.sample()


@unittest.skipUnless(ec, "Requires cryptography")
class OwnerProof(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "owner"
        with redirect_stdout(io.StringIO()):
            link.init(self.home, ORIGIN, "c3-desk")
        self.client = link.Link(self.home)
        self.private = ec.generate_private_key(ec.SECP256R1())
        raw = self.private.public_key().public_bytes(serialization.Encoding.DER,
                                                      serialization.PublicFormat.SubjectPublicKeyInfo)
        self.owner = dict(publicKey=link.b64(raw), ownerId="413")
        self.digest = hashlib.sha256(raw).hexdigest()
        with patch.object(link, "post", side_effect=[self.owner, dict(ok=True)]) as post, \
             patch("builtins.input", return_value=self.digest), redirect_stdout(io.StringIO()):
            self.client.pair()
            self.assertEqual([c.args[2] for c in post.call_args_list],
                [dict(op="pair", id=self.client.id),
                 dict(op="confirm", id=self.client.id, ownerId="413", keyHash=self.digest)])
        self.client.cfg.update(allow=["wol.send"], desktop=TARGET)
        self.client.activate()

    def test_no_local_pin_without_fingerprint_and_server_confirmation(self):
        home = self.home.parent / "another"
        with redirect_stdout(io.StringIO()):
            link.init(home, ORIGIN, "c3-desk")
            client = link.Link(home)
            with patch.object(link, "post", return_value=self.owner) as post, \
                 patch("builtins.input", return_value="0"*64), self.assertRaises(ValueError):
                client.pair()
            post.assert_called_once()
            self.assertFalse(client.pin.exists())
            for response in [OSError(), dict(ok=False), dict(ok=1), dict(ok=True, extra=True)]:
                with patch.object(link, "post", side_effect=[self.owner, response]), \
                     patch("builtins.input", return_value=self.digest), self.assertRaises((OSError, ValueError)):
                    client.pair()
                self.assertFalse(client.pin.exists())

    def command(self, *, origin=ORIGIN, host="control.example", nonce=None, flag=5, cross=False, owner="413",
                value="desktop", action="wol.send", link_id=None, key=None):
        nonce = self.client.nonce if nonce is None else nonce
        command_id = str(uuid.uuid4())
        payload = "\n".join(["fcs-control/1", link_id or self.client.id, owner, nonce, action, value, command_id]).encode()
        data = json.dumps(dict(type="webauthn.get", origin=origin, challenge=link.b64(link.sha(payload)),
                               crossOrigin=cross)).encode()
        auth = link.sha(host.encode()) + bytes([flag]) + bytes(4)
        signature = (key or self.private).sign(auth + link.sha(data), ec.ECDSA(hashes.SHA256()))
        return dict(id=command_id, nonce=nonce, action=action, value=value, clientDataJSON=link.b64(data),
                    authenticatorData=link.b64(auth), signature=link.b64(signature))

    def run_command(self, cmd):
        responses = [dict(ownerId="413", command=cmd), dict(ok=True)]
        with patch.object(self.client, "request", side_effect=responses) as request, redirect_stdout(io.StringIO()):
            self.client.poll()
            self.assertEqual(request.call_args.args[0], "ack")
            self.assertEqual(set(request.call_args.kwargs), {"commandId", "status"})
            self.assertEqual(request.call_args.kwargs["commandId"], cmd["id"])
            return request.call_args.kwargs["status"]

    def test_no_rebinding_or_unsolicited_telemetry(self):
        with patch.object(link, "post") as post:
            with self.assertRaises(ValueError):
                self.client.pair()
            post.assert_not_called()
        fresh = link.Link(self.home)
        with self.assertRaises(ValueError):
            fresh.activate()  # Local policy remains disabled after pairing.
        with patch.object(self.client, "sample") as read, patch.object(self.client, "request",
                return_value=dict(ownerId="413", command=None)):
            self.client.poll()
            self.client.poll()
            read.assert_not_called()
        config = self.home / "link.json"
        config.write_text(json.dumps(dict(self.client.cfg, deviceId="c3-other")))
        with self.assertRaises(ValueError):
            link.Link(self.home).activate()

    def test_polls_bind_telemetry_to_pinned_owner_and_key(self):
        der = self.private.public_key().public_bytes(serialization.Encoding.DER,
                                                   serialization.PublicFormat.SubjectPublicKeyInfo)
        self.client.cfg["telemetry"] = True
        sample = dict(value=1, sequence=2, ageMs=100)
        reply = dict(ownerId="413", command=None)
        expected = dict(op="poll", id=self.client.id, nonce=self.client.nonce,
                        ownerId="413", keyHash=hashlib.sha256(der).hexdigest())
        with patch.object(self.client, "sample", return_value=sample) as read, \
             patch.object(link, "post", side_effect=[reply, reply, ValueError(), reply]) as post:
            self.client.poll()
            read.assert_not_called()
            self.assertEqual(post.call_args.args[2], expected)
            self.client.poll()
            self.assertEqual(post.call_args.args[2], dict(expected, sample=sample))
            with self.assertRaises(ValueError):
                self.client.poll()
            self.assertNotEqual(self.client.nonce, expected["nonce"])
            self.client.poll()
            self.assertEqual(post.call_args.args[2], dict(expected, nonce=self.client.nonce))
            self.assertEqual(read.call_count, 2)

    def test_valid_signature_nonce_consumed_before_action_replay_and_cooldown(self):
        command = self.command()
        def dispatch(_):
            self.assertNotEqual(self.client.nonce, command["nonce"])
            return "sent"
        with patch.object(link, "send_wol", side_effect=dispatch) as wol:
            self.assertEqual(self.run_command(command), "sent")
            self.assertEqual(self.run_command(command), "rejected")
            self.assertEqual(self.run_command(self.command()), "rejected")
            wol.assert_called_once()

    def test_reprepared_identical_action_in_same_session_requires_new_proof(self):
        first, newer = self.command(), self.command()
        self.assertEqual(first["nonce"], newer["nonce"])
        with patch.object(link, "send_wol") as wol:
            self.assertEqual(self.run_command(dict(first, id=newer["id"])), "rejected")
            wol.assert_not_called()

    def test_other_keys_origins_flags_or_payloads_fail_closed(self):
        cases = [dict(origin="https://evil.example"), dict(host="other.example"), dict(flag=1), dict(flag=4),
                 dict(flag=0x15), dict(cross=True), dict(owner="414"), dict(value="other"),
                 dict(action="sampling.set", value="5000"), dict(nonce="f"*32), dict(link_id=str(uuid.uuid4())),
                 dict(key=ec.generate_private_key(ec.SECP256R1()))]
        with patch.object(link, "send_wol") as wol, patch.object(link, "set_sampling") as sample:
            for params in cases:
                self.assertEqual(self.run_command(self.command(**params)), "rejected")
            self.assertEqual(self.run_command(dict(self.command(), mac="02:00:00:00:00:02")), "rejected")
            self.assertEqual(self.run_command(dict(self.command(value="different"), value="desktop")), "rejected")
            self.assertEqual(self.run_command(dict(self.command(), signature="invalid=")), "rejected")
            wol.assert_not_called()
            sample.assert_not_called()

    def test_expiry_disconnect_or_new_owner_discards_challenge(self):
        with patch.object(link, "send_wol") as wol:
            expiring = self.command()
            self.client.started = (link.time.monotonic() - 61, link.time.time() - 61)
            self.assertEqual(self.run_command(expiring), "rejected")
            for bad in [OSError(), dict(ownerId="999", command=self.command())]:
                before = self.client.nonce
                with patch.object(self.client, "request", side_effect=[bad]), self.assertRaises((ValueError, OSError)):
                    self.client.poll()
                self.assertNotEqual(before, self.client.nonce)
                self.assertIsNone(self.client.last_poll)
            wol.assert_not_called()

    def test_dispatch_and_ack_failures_are_never_retried(self):
        with patch.object(link, "send_wol", side_effect=OSError()) as wol:
            self.assertEqual(self.run_command(self.command()), "unknown")
            wol.assert_called_once()
        self.client.cooldowns.clear()
        sent = self.command()
        with patch.object(link, "send_wol", return_value="sent") as wol:
            with patch.object(self.client, "request", side_effect=[dict(ownerId="413", command=sent), OSError()]):
                with self.assertRaises(OSError):
                    self.client.poll()
            self.assertEqual(self.run_command(sent), "rejected")
            wol.assert_called_once()
