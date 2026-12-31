"""Temporary loopback fixture for the demo and the real-Host integration test."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DEVICE = "ext-net-desk"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# Neither a proxy nor a redirect should receive a local credential.
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def certificate(folder, filename):
    """Create a one-day, loopback-only certificate without changing system trust."""
    if sys.platform == "win32":
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", r"""
$ErrorActionPreference = 'Stop'
$key = [Security.Cryptography.RSA]::Create(2048)
$req = [Security.Cryptography.X509Certificates.CertificateRequest]::new(
    'CN=FCS Demo', $key, [Security.Cryptography.HashAlgorithmName]::SHA256,
    [Security.Cryptography.RSASignaturePadding]::Pkcs1)
$san = [Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder]::new()
$san.AddIpAddress([Net.IPAddress]::Loopback)
$req.CertificateExtensions.Add($san.Build())
$now = [DateTimeOffset]::UtcNow
$cert = $req.CreateSelfSigned($now.AddMinutes(-5), $now.AddDays(1))
try {
    [IO.File]::WriteAllBytes($env:LAB_PFX, $cert.Export(
        [Security.Cryptography.X509Certificates.X509ContentType]::Pfx, ''))
    $encoded = [Convert]::ToBase64String($cert.RawData, [Base64FormattingOptions]::InsertLineBreaks)
    [IO.File]::WriteAllLines($env:LAB_PEM,
        @('-----BEGIN CERTIFICATE-----', $encoded, '-----END CERTIFICATE-----'), [Text.Encoding]::ASCII)
} finally { $cert.Dispose(); $key.Dispose() }
"""], env=dict(os.environ, LAB_PFX=str(folder / filename), LAB_PEM=str(folder / "server.pem")), check=True)
    else:
        subprocess.run(["openssl", "req", "-new", "-newkey", "rsa:2048", "-x509", "-days", "1",
                        "-nodes", "-keyout", "key.pem", "-out", "server.pem", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=IP:127.0.0.1"], cwd=folder, check=True)
        subprocess.run(["openssl", "pkcs12", "-export", "-inkey", "key.pem", "-in", "server.pem",
                        "-out", filename, "-passout", "pass:"], cwd=folder, check=True)
        (folder / filename).chmod(0o600)


@contextmanager
def running(command, **kwargs):
    process = subprocess.Popen(command, **kwargs)
    try:
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)


def wait_for(test, process):
    for _ in range(150):
        if process.poll() is not None:
            raise RuntimeError(f"Process exited early ({process.returncode})")
        if test():
            return
        time.sleep(0.1)
    raise RuntimeError("Timed out waiting for network node state")


@contextmanager
def laboratory(folder, command, *, control=True):
    """Yield (HTTP origin, host process, simulated node command) inside a caller-owned temp dir."""
    with socket.socket() as http, socket.socket() as tls:
        http.bind(("127.0.0.1", 0))
        tls.bind(("127.0.0.1", 0))
        base = "http://127.0.0.1:" + str(http.getsockname()[1])
        port = tls.getsockname()[1]
    config = json.loads((HERE / "network-nodes.json").read_text(encoding="utf-8"))
    if (config["listenAddress"] != "127.0.0.1" or config["certificate"] != "network-server.pfx"
            or config["nodes"] != [{"id": "desk", "allowControl": True}]):
        raise ValueError("Lab requires the original loopback network-nodes.json example")
    config["listenPort"] = port
    config["nodes"][0]["allowControl"] = control
    (folder / "network-nodes.json").write_text(json.dumps(config), encoding="utf-8")
    certificate(folder, config["certificate"])
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("FCS_", "ASPNETCORE_", "KESTREL__", "DOTNET_KESTREL__"))}
    env.update(FCS_DATA=str(folder), ASPNETCORE_URLS=base)
    lamp = [sys.executable, "-B", str(ROOT / "tools/gateway-adapters/network_node.py"),
            "--ca", str(folder / "server.pem"), "--token-file", str(folder / "network-tokens/desk.token"),
            "--port", str(port)]

    def ready():
        try:
            with HTTP.open(base + "/healthz", timeout=1) as response:
                return response.status == 200
        except OSError:
            return False

    with running(command, env=env, stdout=subprocess.DEVNULL) as host:
        wait_for(ready, host)
        yield base, host, lamp
