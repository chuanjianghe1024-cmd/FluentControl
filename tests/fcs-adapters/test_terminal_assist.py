"""Push-to-talk integration with local stub providers. No device or credentials needed."""
import base64
import contextlib
import io
import json
import struct
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/gateway-adapters"))
import terminal_assist as ta
import terminal_gateway as tg


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        service = self.server
        body = self.rfile.read(int(self.headers["Content-Length"]))
        service.calls.append((self.path, self.headers, body))
        status, mime = 200, "application/json"
        if self.path == "/v1/audio/transcriptions":
            reply = json.dumps({"text": service.phrase}).encode()
        elif self.path == "/v1/audio/speech":
            reply, mime = service.pcm, "audio/pcm"
        elif self.path == "/v1/chat/completions":
            reply = json.dumps({"choices": [{"message": service.chat}]}).encode()
        else:
            self.send_error(404)
            return
        if service.override:
            status, mime, reply = service.override
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/v1/audio/speech")
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        try:
            if service.drip:
                for b in reply:
                    self.wfile.write(bytes((b,)))
                    time.sleep(0.03)
            else:
                self.wfile.write(reply)
        except OSError:
            pass


class TerminalVoice(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        worker.start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(worker.join, 2)
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        s = self.server
        s.calls, s.phrase, s.override, s.drip = [], "书房有多亮？", None, False
        s.pcm = struct.pack("<hhh", -300, 0, 300) * 100
        s.chat = dict(role="assistant", content="Check your desk lamp.")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "assist.json"
        self.cfg = {
            "transcription": {"port": s.server_port, "model": "local/stt"},
            "speech": {"port": s.server_port, "model": "local-tts", "voice": "demo"},
            "chat": {"port": s.server_port, "model": "local:chat"},
        }
        self.pcm = b"\x01\x00" * 3200
        self.row = dict(alias="desk", signalId="illuminance", valueType="number", unit="lx",
                        value=223.2, ageMs=120, sequence=10)

    def new(self):
        self.path.write_text(json.dumps(self.cfg), encoding="utf-8")
        return ta.Assistant(self.path)

    def ask(self, *rows):
        result = self.new().respond(self.pcm, list(rows))
        self.assertEqual(set(result), {"text", "audio"})
        self.assertTrue(result["text"].isascii())
        self.assertTrue(0 < len(result["text"]) <= 64)
        self.assertLessEqual(len(base64.b64decode(result["audio"], validate=True)), 192000)
        return result

    def test_link_to_assistant_round_trip_with_real_provider_and_pairing(self):
        self.new()
        root = self.path.parent
        (root / "gateway.id").write_text("gw-" + "1"*32)
        (root / "link.token").write_text("a"*64)
        (root / "share.token").write_text("b"*64)
        link = tg.Link(root, {
            "enabled": True, "gatewayId": "gw-" + "2"*32,
            "listen": dict(address="127.0.0.1", port=18771, certificateFile="test.crt", keyFile="test.key"),
            "mount": dict(port=18772, status=["microphone"], tokenFile=root/"share.token"),
            "imports": [dict(alias="desk", signalId="illuminance")], "exports": [],
            "tokenFile": root/"link.token", "assistFile": self.path,
        })
        body = dict(protocol=tg.PROTOCOL, gatewayId=link.child, parentId=link.parent, bootId="f"*32,
                    sequence=1, muted=False, modules=["display", "touch", "microphone", "speaker"], samples=[self.row])
        auth = "Bearer " + "a"*64
        self.assertTrue(link.sync(body, auth, time.monotonic())["voice"])
        self.assertIn("223.2 lx", link.voice(self.pcm, auth, body["bootId"], "1")["text"])
        with self.assertRaises(ValueError):
            link.voice(self.pcm, auth, body["bootId"], "1")
        self.assertFalse(link.sync(dict(body, sequence=2, muted=True), auth, time.monotonic())["voice"])
        with self.assertRaises(ValueError):
            link.voice(self.pcm, auth, body["bootId"], "2")
        self.assertEqual(len(self.server.calls), 2)

    def test_local_transcription_wav_chinese_query_and_speech_resampling(self):
        result = self.ask(self.row)
        self.assertEqual(result["text"], "desk Light 223.2 lx")
        self.assertEqual(base64.b64decode(result["audio"]), struct.pack("<hh", -200, 200)*100)
        stt, tts = self.server.calls
        self.assertEqual(stt[0], "/v1/audio/transcriptions")
        self.assertIn("multipart/form-data; boundary=", stt[1]["Content-Type"])
        self.assertIn(b'filename="ptt.wav"', stt[2])
        self.assertIn(b"local/stt", stt[2])
        with wave.open(io.BytesIO(stt[2][stt[2].index(b"RIFF"):]), "rb") as wav:
            self.assertEqual(wav.getparams()[:4], (1, 2, 16000, 3200))
            self.assertEqual(wav.readframes(3200), self.pcm)
        self.assertEqual(tts[0], "/v1/audio/speech")
        self.assertEqual(json.loads(tts[2])["input"], "光照223.2勒克斯")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_data_only_intents_invalid_or_stale_readings_and_16k_audio(self):
        self.cfg["speech"]["pcmRate"] = 16000
        s = self.server
        s.phrase = "motion"
        motion = dict(self.row, alias="entry", signalId="motion", unit="1", valueType="boolean", value=False)
        result = self.ask(motion, self.row)
        self.assertEqual(result["text"], "entry Motion no")
        self.assertEqual(base64.b64decode(result["audio"]), s.pcm)
        self.assertEqual(self.ask(dict(motion, ageMs=5001))["text"], "No fresh reading")
        for invalid in [dict(motion, value=1), dict(motion, fresh=False), dict(motion, ageMs=-1),
                        dict(motion, alias="private\nfield"), dict(self.row, value=float("nan"))]:
            with self.assertRaises(ValueError):
                self.ask(invalid)
        s.phrase = "desk light"
        self.assertEqual(self.ask(dict(self.row, ageMs=5000), dict(self.row, alias="hall"))["text"],
                         "No fresh reading")
        s.phrase = "温湿度"
        temp = dict(self.row, signalId="temperature", unit="Cel", value=20.25)
        humidity = dict(self.row, signalId="humidity", unit="%", value=54)
        self.assertEqual(self.ask(temp, humidity)["text"], "desk Temp 20.25 C / desk Humidity 54%")
        self.assertNotIn("/v1/chat/completions", [c[0] for c in s.calls])

    def test_publish_only_opted_in_context_and_reject_tool_calls(self):
        s = self.server
        s.phrase = "Is this a good place to study?"
        secret_path = self.path.with_name("test.token")
        secret_path.write_text("example-token", encoding="ascii")
        self.cfg["chat"]["tokenFile"] = str(secret_path)
        self.assertIn("Check your desk lamp.", self.ask(self.row)["text"])
        self.assertEqual([c[1].get("Authorization") for c in s.calls], [None, "Bearer example-token", None])
        self.assertNotIn(b"223.2", s.calls[1][2])
        self.cfg["chat"]["includeReadings"] = True
        self.ask(dict(self.row, deviceId="never-expose"), dict(self.row, alias="old", ageMs=6000))
        payload = s.calls[-2][2]
        self.assertIn(b"223.2", payload)
        self.assertNotIn(b"never-expose", payload)
        self.assertNotIn(b"old", payload)
        self.assertNotIn(b"example-token", payload)
        s.chat["tool_calls"] = [{"name": "send_packet"}]
        with self.assertRaises(ValueError):
            self.ask(self.row)
        self.assertEqual(s.calls[-1][0], "/v1/chat/completions")
        secret_path.write_text("invalid\nextra")
        with self.assertRaises(ValueError):
            self.ask(self.row)
        self.assertEqual(s.calls[-1][0], "/v1/audio/transcriptions")

    def test_voice_has_no_write_path_and_does_not_call_chat_for_known_actions(self):
        for phrase in ("打开电脑", "请唤醒书房电脑", "wake up my computer", "帮我开门", "unlock", "reboot"):
            self.server.phrase = phrase
            result = self.ask()
            self.assertRegex(result["text"], r"Not sent|No action taken")
        self.assertEqual({c[0] for c in self.server.calls}, {"/v1/audio/transcriptions", "/v1/audio/speech"})

    def test_text_only_and_oversize_or_encoded_speech_fallback(self):
        for clip in (b"RIFF" + bytes(48), b"ID3" + bytes(33), bytes(11), bytes(288002)):
            self.server.pcm = clip
            self.assertEqual(self.ask(self.row), {"text": "desk Light 223.2 lx", "audio": ""})
        self.cfg = {"transcription": self.cfg["transcription"]}
        self.server.phrase = "something else"
        self.assertEqual(self.ask()["audio"], "")
        self.assertEqual(self.server.calls[-1][0], "/v1/audio/transcriptions")

    def test_bounded_audio_and_strict_local_routes(self):
        assistant = self.new()
        for bad in [b"", bytes(6398), bytes(6401), bytes(160002), "audio"]:
            with self.assertRaises(ValueError):
                assistant.respond(bad, [])
        for bad in [dict(port=True, model="x"), dict(port=0, model="x"),
                    dict(port=443, model="x", url="https://example.org/"),
                    dict(port=8000, model="injected\r\nextra")]:
            self.cfg["transcription"] = bad
            with self.assertRaises(ValueError):
                self.new()
        self.assertFalse(self.server.calls)

    def test_no_redirect_or_sensitive_error_and_overall_timeout(self):
        assistant = self.new()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            for reply in [(302, "text/plain", b"private"), (500, "text/plain", b"private"),
                          (200, "text/plain", b"private"), (200, "text/plain", bytes(16385))]:
                self.server.override = reply
                with self.assertRaisesRegex(ValueError, "^Assistant unavailable$"):
                    assistant.respond(self.pcm, [])
        self.assertEqual(len(self.server.calls), 4)
        self.assertFalse(buf.getvalue())
        self.server.override = None
        self.server.drip = True
        with patch.object(ta, "BUDGET_SECONDS", .1), self.assertRaises(ValueError):
            assistant.respond(self.pcm, [])
