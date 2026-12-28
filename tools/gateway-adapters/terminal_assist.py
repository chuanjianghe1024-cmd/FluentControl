"""Opt-in push-to-talk handler. No control transport or storage of conversations."""
import array
import base64
import http.client
import io
import json
import math
from pathlib import Path
import re
import secrets
import socket
import sys
import threading
import time
import wave

from common import fields, load

RATE = 16000
BUDGET_SECONDS = 10
MAX_AGE_MS = 5000
PATHS = {
    "transcription": "/v1/audio/transcriptions",
    "chat": "/v1/chat/completions",
    "speech": "/v1/audio/speech",
}
# Signal, physical unit, display name, spoken Chinese name and query words.
SIGNALS = {
    "illuminance": ("lx", "Light", "光照", r"光照|亮度|多亮|照度|lux|light|brightness"),
    "temperature": ("Cel", "Temp", "温度", r"温度|气温|温湿度|几度|temperature"),
    "humidity": ("%", "Humidity", "湿度", r"湿度|humidity"),
    "closed": ("1", "Closed", "触点闭合", r"门磁|门关|门开着|触点|door|contact"),
    "motion": ("1", "Motion", "有人活动", r"人体|有人|动静|motion|presence"),
}
FAILURES = (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError,
            RecursionError, http.client.HTTPException)


def require(ok):
    if not ok:
        raise ValueError("Invalid assistant configuration or data")


def _endpoint(kind, cfg):
    fields(cfg, ("port", "model"),
           {"speech": ("tokenFile", "voice", "pcmRate"), "chat": ("tokenFile", "includeReadings")}.get(
               kind, ("tokenFile",)))
    require(type(cfg["port"]) is int and 1 <= cfg["port"] <= 65535)
    for key in (("model", "voice") if kind == "speech" else ("model",)):
        require(isinstance(cfg.get(key), str) and re.fullmatch(r"[a-zA-Z0-9._:/-]{1,128}", cfg[key]))
    if "pcmRate" in cfg:
        require(type(cfg["pcmRate"]) is int and cfg["pcmRate"] in (RATE, 24000))
    if "includeReadings" in cfg:
        require(type(cfg["includeReadings"]) is bool)
    if "tokenFile" in cfg:
        require(isinstance(cfg["tokenFile"], str) and Path(cfg["tokenFile"]).is_absolute())


def _shutdown(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _post(cfg, kind, payload, deadline, limit, content_type="application/json"):
    """Fixed loopback routes. No inherited proxy, redirects, retries or vendor errors."""
    headers = {"Content-Type": content_type, "Connection": "close"}
    if "tokenFile" in cfg:
        with open(cfg["tokenFile"], "rb") as credential:
            raw = credential.read(4097)
        require(len(raw) <= 4096 and re.fullmatch(rb"[!-~]+", raw.strip()))
        headers["Authorization"] = "Bearer " + raw.strip().decode("ascii")
    if not isinstance(payload, bytes):
        payload = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
    remaining = deadline - time.monotonic()
    require(remaining > 0)
    conn = http.client.HTTPConnection("127.0.0.1", cfg["port"], timeout=remaining)
    try:
        conn.connect()
        # read() timeouts alone could be kept alive by a slow, trickling response.
        timer = threading.Timer(max(0, deadline-time.monotonic()), _shutdown, args=(conn.sock,))
        timer.daemon = True
        timer.start()
        try:
            conn.request("POST", PATHS[kind], payload, headers)
            with conn.getresponse() as reply:
                require(reply.status == 200 and reply.getheader("Content-Encoding") in (None, "identity"))
                require(reply.length is None or 0 < reply.length <= limit)
                expected = reply.length
                body = reply.read(limit + 1)
                require(time.monotonic() < deadline and 0 < len(body) <= limit)
                require(expected is None or len(body) == expected)
                if kind == "speech":
                    require(reply.headers.get_content_type() in ("audio/pcm", "application/octet-stream"))
                    return body
                return json.loads(body)
        finally:
            timer.cancel()
    finally:
        conn.close()


def _transcribe(cfg, pcm, deadline):
    wav = io.BytesIO()
    with wave.open(wav, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        # Input is signed little-endian PCM on the wire, even on a big-endian host.
        f.writeframes(_swap(pcm))
    boundary = secrets.token_hex(20)
    data = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{cfg["model"]}\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="ptt.wav"\r\n'
        'Content-Type: audio/wav\r\n\r\n'
    ).encode() + wav.getvalue() + f'\r\n--{boundary}--\r\n'.encode()
    result = _post(cfg, "transcription", data, deadline, 16384, "multipart/form-data; boundary=" + boundary)
    require(isinstance(result["text"], str))
    text = " ".join(result["text"].split())
    require(0 < len(text) <= 512 and text.isprintable())
    return text


def _swap(data):
    if sys.byteorder == "little":
        return data
    samples = array.array("h", data)
    samples.byteswap()
    return samples.tobytes()


def _speak(cfg, spoken, deadline):
    rate = cfg.get("pcmRate", 24000)
    raw = _post(cfg, "speech", dict(model=cfg["model"], voice=cfg["voice"], input=spoken,
                                   response_format="pcm"), deadline, rate * 2 * 6)
    require(len(raw) % 2 == 0 and len(raw) >= 6 and not raw.startswith((b"RIFF", b"ID3", b"OggS")))
    if rate == RATE:
        return raw
    # Weighted averages of each 1.5 source samples, no audioop dependency.
    samples = array.array("h", _swap(raw))
    out = array.array("h")
    for i in range(0, len(samples)-2, 3):
        a, b, c = samples[i:i+3]
        out.append((2*a + b) // 3)
        out.append((b + 2*c) // 3)
    return _swap(out.tobytes())


def _reading(row, elapsed):
    """Project only approved scalar aliases. Never narrate identifiers or stale data."""
    kind = row["signalId"]
    unit = SIGNALS[kind][0]
    require(re.fullmatch(r"[a-z][a-z0-9-]{0,15}", row["alias"]) and row["unit"] == unit)
    require(type(row["ageMs"]) is int and row["ageMs"] >= 0)
    require(row.get("valid", True) is True and row.get("fresh", True) is True)
    value = row["value"]
    if unit == "1":
        require(row["valueType"] == "boolean" and type(value) is bool)
    else:
        require(row["valueType"] == "number" and type(value) in (float, int) and math.isfinite(value))
    if elapsed + row["ageMs"] >= MAX_AGE_MS:
        return None
    return dict(alias=row["alias"], signalId=kind, unit=unit, value=value)


def _summary(rows, chinese):
    if not rows:
        return "No fresh reading", "暂无有效读数。" if chinese else "No fresh reading."
    display, speech = [], []
    for row in rows:
        unit, label, name, _ = SIGNALS[row["signalId"]]
        value = row["value"]
        if unit == "1":
            number, zh = ("yes", "是") if value else ("no", "否")
        else:
            n = f"{value:.2f}".rstrip("0").rstrip(".")
            number = n + {"lx": " lx", "Cel": " C", "%": "%"}[unit]
            zh = {"lx": n + "勒克斯", "Cel": n + "摄氏度", "%": "百分之" + n}[unit]
        line = f'{row["alias"]} {label} {number}'
        if display and len(" / ".join(display + [line])) > 64:
            break
        display.append(line)
        prefix = row["alias"] + " " if len(rows) > 1 else ""
        speech.append(prefix + name + zh if chinese else line)
    return " / ".join(display), "，".join(speech) if chinese else ". ".join(speech)


def _answer(text, rows, known_aliases, chat, deadline, voice):
    chinese = bool(re.search(r"[\u3400-\u9fff]", text))
    q = text.casefold()
    # This is a user-facing explanation. The actual control boundary is that
    # no caller or model is given any write tool, device RPC, target or secret.
    if re.search(r"唤醒|开机|打开电脑|wake\b|power on|wol\b", q):
        return ("Wake requires owner action in Gateway. Not sent.",
                "请由所有者在网关操作，未发送唤醒请求。" if chinese else "Wake not sent. Use the Gateway.")
    if re.search(r"开门|解锁|开锁|关机|重启|设置|调整|修改|unlock|open .*door|shut ?down|restart|reboot|turn (on|off)", q):
        return "Read only. No action taken.", "只读助手，没有执行操作。" if chinese else "No action taken."
    selections = [kind for kind, spec in SIGNALS.items() if re.search(spec[3], q)]
    if selections or re.search(r"环境|概况|怎么样|传感器|summary|sensors|readings", q):
        selected = [r for r in rows if not selections or r["signalId"] in selections]
        aliases = set(re.findall(r"[a-z][a-z0-9-]{0,15}", q)) & known_aliases
        if aliases:
            selected = [r for r in selected if r["alias"] in aliases]
        return _summary(selected, chinese)
    if chat is None:
        return "Ask about light, climate or motion.", "可以问我光照或温湿度。" if chinese else "Ask me about light or climate."
    prompt = ("You are a read-only desktop assistant. Only give advice. Never claim to control "
              "devices or know unavailable readings. Use no tools. " +
              ("Answer in at most 18 Chinese characters." if chinese and voice else "Reply in English, in at most 55 ASCII characters."))
    question = {"question": text}
    if chat.get("includeReadings", False):
        question["readings"] = rows
    messages = [dict(role="system", content=prompt),
                dict(role="user", content=json.dumps(question, ensure_ascii=False, allow_nan=False))]
    body = _post(chat, "chat", dict(model=chat["model"], messages=messages, stream=False), deadline, 32768)
    message = body["choices"][0]["message"]
    require(message["role"] == "assistant" and not message.get("tool_calls") and not message.get("function_call"))
    require(isinstance(message["content"], str))
    answer = " ".join(message["content"].split())
    require(0 < len(answer) <= 512 and answer.isprintable())
    return ("AI: " + answer if answer.isascii() else "AI: Voice reply"), answer[:80]


class Assistant:
    """Only constructed by the parent when the operator configured an assistFile."""
    def __init__(self, path):
        spec = load(path)
        fields(spec, ("transcription",), ("chat", "speech"))
        for kind, cfg in spec.items():
            _endpoint(kind, cfg)
        self.spec = spec

    def respond(self, pcm_bytes, samples):
        start = time.monotonic()
        deadline = start + BUDGET_SECONDS
        try:
            require(isinstance(pcm_bytes, bytes) and 6400 <= len(pcm_bytes) <= 160000 and len(pcm_bytes) % 2 == 0)
            require(isinstance(samples, list) and len(samples) <= 8)
            question = _transcribe(self.spec["transcription"], pcm_bytes, deadline)
            rows = [_reading(r, (time.monotonic()-start)*1000) for r in samples]
            text, spoken = _answer(question, [r for r in rows if r], {r["alias"] for r in samples},
                                   self.spec.get("chat"), deadline, "speech" in self.spec)
            audio = b""
            if "speech" in self.spec:
                try:
                    audio = _speak(self.spec["speech"], spoken, deadline)
                except FAILURES:
                    pass  # Local synthesis is optional. The screen still works.
            if text == "AI: Voice reply" and not audio:
                text = "AI: Non-ASCII reply. Voice unavailable."
            return dict(text=text[:64], audio=base64.b64encode(audio).decode("ascii"))
        except FAILURES:
            raise ValueError("Assistant unavailable") from None
