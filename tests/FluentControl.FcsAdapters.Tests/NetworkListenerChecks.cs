using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Text.Json;

internal static class NetworkListenerChecks
{
    public static async Task RunAsync(string root, Action<bool, string> check, Action<Action, string> reject)
    {
        var dir = Directory.CreateDirectory(Path.Combine(root, "network-tls")).FullName;
        check(!new FcsAdapters(dir).Listener.Enabled, "network listener is opt-in");
        using var key = RSA.Create(2048);
        var req = new CertificateRequest("CN=localhost", key, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
        using var cert = req.CreateSelfSigned(DateTimeOffset.UtcNow.AddMinutes(-1), DateTimeOffset.UtcNow.AddHours(1));
        const string certificate = "gateway.pfx";
        var path = Path.Combine(dir, certificate);
        var options = new FileStreamOptions { Mode = FileMode.CreateNew, Access = FileAccess.Write };
        if (!OperatingSystem.IsWindows()) options.UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite;
        using (var file = new FileStream(path, options)) file.Write(cert.Export(X509ContentType.Pfx, ""));
        using var probe = new TcpListener(IPAddress.Loopback, 0);
        probe.Start();
        int listenPort = ((IPEndPoint)probe.LocalEndpoint).Port;
        probe.Stop();
        void Configure(string id, string listenAddress = "127.0.0.1") =>
            File.WriteAllText(Path.Combine(dir, "network-nodes.json"), JsonSerializer.Serialize(new {
                listenAddress, listenPort, certificate, nodes = new object[] { new { id = "desk", allowControl = true }, new { id } }
            }));
        Configure("Desk");
        reject(() => new FcsAdapters(dir), "case aliases cannot reuse a token file");
        Configure("../other");
        reject(() => new FcsAdapters(dir), "node IDs cannot select a credential path");
        Configure("lamp", "0.0.0.0");
        reject(() => new FcsAdapters(dir), "no wildcard network listener");
        Configure("lamp");
        var gateway = new FcsAdapters(dir);
        string Token(string id) => File.ReadAllText(Path.Combine(dir, "network-tokens", id + ".token"));
        check(Token("lamp") != Token("desk"), "each network node receives a separate credential");
        using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(20));
        var cancel = deadline.Token;
        var server = gateway.Listener.RunAsync(cancel);
        if (server.IsFaulted) await server;
        async Task<SslStream> ConnectAsync()
        {
            var client = new TcpClient();
            await client.ConnectAsync(IPAddress.Loopback, listenPort, cancel);
            var tls = new SslStream(client.GetStream(), false, (_, peer, _, _) => cert.Equals(peer));
            await tls.AuthenticateAsClientAsync(new SslClientAuthenticationOptions { TargetHost = "localhost" }, cancel);
            return tls;
        }
        static byte[] Hello(string token) => Encoding.UTF8.GetBytes(JsonSerializer.Serialize(new {
            protocol = "fcs-network/1", type = "hello", id = "desk", token,
            signals = new[] { new { id = "custom" } }, controls = new[] { new { id = "switch", valueType = "boolean" } }
        }) + "\r\n");
        try
        {
            using (var wrong = await ConnectAsync())
            {
                await wrong.WriteAsync(Hello(Token("lamp")), cancel);
                int bytes;
                try { bytes = await wrong.ReadAsync(new byte[1], cancel); }
                catch (IOException) { bytes = 0; } // Some TLS implementations reset instead of sending EOF.
                check(bytes == 0 && gateway.Snapshot().Length == 0, "wrong node credential denied");
            }
            using var stream = await ConnectAsync();
            using var input = new StreamReader(stream);
            var hello = Hello(Token("desk"));
            await stream.WriteAsync(hello.AsMemory(0, 7), cancel);
            await stream.WriteAsync(hello.AsMemory(7), cancel);
            const string device = "ext-net-desk";
            async Task<JsonElement> ReadAsync() =>
                JsonSerializer.Deserialize<JsonElement>(await input.ReadLineAsync(cancel) ?? throw new EndOfStreamException());
            var ready = await ReadAsync();
            check(ready.GetProperty("type").GetString() == "ready" && ready.GetProperty("deviceId").GetString() == device,
                "split CRLF hello accepted over pinned TLS");
            var revision = JsonSerializer.SerializeToElement(gateway.Network.Controls(device)).GetProperty("revision").GetString();
            var pending = gateway.Network.InvokeAsync(device,
                JsonSerializer.SerializeToElement(new { revision, id = "switch", value = true }), cancel);
            var command = await ReadAsync();
            check(command.GetProperty("type").GetString() == "invoke" && command.GetProperty("value").GetBoolean(),
                "authorised command arrives over the same connection");
            var result = new { type = "result", requestId = command.GetProperty("requestId").GetString(), ok = true };
            await stream.WriteAsync(Encoding.UTF8.GetBytes("{\"type\":\"data\",\"sequence\":1,\"values\":{\"custom\":25}}\n" +
                JsonSerializer.Serialize(result) + "\n"), cancel);
            var outcome = JsonSerializer.SerializeToElement(await pending);
            JsonElement Sample() => JsonSerializer.SerializeToElement(gateway.Node(device, "data.read", default))
                .GetProperty("result").GetProperty("data")[0];
            check(outcome.GetProperty("status").GetString() == "confirmed" && Sample().GetProperty("value").GetInt32() == 25,
                "coalesced data and reply reach their respective consumers");
        }
        finally { deadline.Cancel(); await server.WaitAsync(TimeSpan.FromSeconds(5)); }
        check(JsonSerializer.SerializeToElement(gateway.Snapshot())[0].GetProperty("status").GetString() == "offline",
            "shutdown retires the network session");
    }
}
