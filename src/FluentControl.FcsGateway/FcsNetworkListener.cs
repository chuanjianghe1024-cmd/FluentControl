using System.Diagnostics;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.AccessControl;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;

// Opt-in, node-initiated TLS connections. No manager, reader or adapter RPCs on this socket.
internal sealed class FcsNetworkListener
{
    private const int MaxFrame = 32768;
    private const UnixFileMode PrivateFile = UnixFileMode.UserRead | UnixFileMode.UserWrite;
    private sealed record Grant(string Id, bool AllowControl = false);
    private sealed record Configuration(int ListenPort, string Certificate, Grant[] Nodes, string ListenAddress = "127.0.0.1");
    private readonly FcsNetworkNodes nodes;
    private readonly IPEndPoint? endpoint;
    private readonly string certificatePath = "";
    private readonly Dictionary<string, (byte[] Token, bool Control)> grants = new(StringComparer.Ordinal);
    public bool Enabled => endpoint != null;

    public FcsNetworkListener(string directory, FcsNetworkNodes nodes)
    {
        this.nodes = nodes;
        var file = new FileInfo(Path.Combine(directory, "network-nodes.json"));
        if (!file.Exists) return;
        if (file.Length > 65536 || file.Attributes.HasFlag(FileAttributes.ReparsePoint)) throw InvalidConfig();
        using var json = JsonDocument.Parse(File.ReadAllText(file.FullName), new JsonDocumentOptions { MaxDepth = 5 });
        CheckKeys(json.RootElement);
        var config = json.RootElement.Deserialize<Configuration>(new JsonSerializerOptions
        {
            PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
            UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow
        }) ?? throw InvalidConfig();
        if (config.Nodes is not { Length: >= 1 and <= 32 } || config.ListenPort is < 1 or > 65535 ||
            !IPAddress.TryParse(config.ListenAddress, out var ip) || ip.IsIPv6Multicast || ip.IsIPv4MappedToIPv6 ||
            ip.GetAddressBytes().All(b => b == 0) || ip.AddressFamily == AddressFamily.InterNetwork &&
               (ip.GetAddressBytes()[0] is 0 or >= 224 || ip.ToString() != config.ListenAddress))
            throw InvalidConfig();
        endpoint = new IPEndPoint(ip, config.ListenPort);
        if (config.Certificate is not { Length: > 4 and <= 128 } ||
            !config.Certificate.EndsWith(".pfx", StringComparison.OrdinalIgnoreCase) ||
            !config.Certificate.All(c => char.IsAsciiLetterOrDigit(c) || c is '.' or '_' or '-') ||
            Reserved(config.Certificate.Split('.')[0])) throw InvalidConfig();
        certificatePath = Path.Combine(directory, config.Certificate);
        CheckPrivate(certificatePath);

        var ids = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var grant in config.Nodes)
            if (grant == null || !FcsNode.ValidId(grant.Id) || grant.Id.Length > 32 || Reserved(grant.Id) || !ids.Add(grant.Id))
                throw InvalidConfig();
        var folder = Path.Combine(directory, "network-tokens");
        if (OperatingSystem.IsWindows()) Directory.CreateDirectory(folder);
        else Directory.CreateDirectory(folder, PrivateFile | UnixFileMode.UserExecute);
        CheckPrivate(folder);
        var used = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var name in new[] { "gateway.token", "manager.token" })
        {
            var existing = Path.Combine(directory, name);
            if (File.Exists(existing)) used.Add(File.ReadAllText(existing).Trim());
        }
        foreach (var grant in config.Nodes)
        {
            var path = Path.Combine(folder, grant.Id + ".token");
            if (!File.Exists(path))
            {
                using var output = CreateToken(path);
                output.Write(Encoding.ASCII.GetBytes(Convert.ToHexString(RandomNumberGenerator.GetBytes(32)).ToLowerInvariant()));
            }
            CheckPrivate(path);
            if (new FileInfo(path).Length > 256) throw InvalidConfig();
            var secret = File.ReadAllText(path).Trim();
            if (secret.Length != 64 || !secret.All(char.IsAsciiHexDigitLower) || !used.Add(secret)) throw InvalidConfig();
            grants.Add(grant.Id, (Encoding.ASCII.GetBytes(secret), grant.AllowControl));
        }
    }

    private static InvalidDataException InvalidConfig() => new("Invalid network node configuration or private files.");
    private static bool Reserved(string id) => id.ToUpperInvariant() is "CON" or "AUX" or "NUL" or "PRN"
        or ['C', 'O', 'M', >= '1' and <= '9'] or ['L', 'P', 'T', >= '1' and <= '9'];

    private static void CheckPrivate(string path)
    {
        var attributes = File.GetAttributes(path);
        if (attributes.HasFlag(FileAttributes.ReparsePoint) || !OperatingSystem.IsWindows() &&
            (File.GetUnixFileMode(path) & ~(PrivateFile | UnixFileMode.UserExecute)) != 0) throw InvalidConfig();
    }

    private static FileStream CreateToken(string path)
    {
        if (!OperatingSystem.IsWindows())
            return new FileStream(path, new FileStreamOptions { Mode = FileMode.CreateNew, Access = FileAccess.Write,
                Share = FileShare.None, UnixCreateMode = PrivateFile });
        using var identity = WindowsIdentity.GetCurrent();
        var acl = new FileSecurity();
        acl.SetAccessRuleProtection(true, false);
        acl.AddAccessRule(new FileSystemAccessRule(identity.User ?? throw InvalidConfig(), FileSystemRights.FullControl, AccessControlType.Allow));
        return new FileInfo(path).Create(FileMode.CreateNew, FileSystemRights.FullControl, FileShare.None, 4096, FileOptions.None, acl);
    }

    public async Task RunAsync(CancellationToken cancel)
    {
        if (endpoint == null) return;
        var flags = OperatingSystem.IsWindows() ? X509KeyStorageFlags.UserKeySet : X509KeyStorageFlags.EphemeralKeySet;
#if NET9_0_OR_GREATER
        using var certificate = X509CertificateLoader.LoadPkcs12FromFile(certificatePath, "", flags);
#else
        using var certificate = new X509Certificate2(certificatePath, "", flags);
#endif
        if (!certificate.HasPrivateKey || certificate.NotBefore > DateTime.Now || certificate.NotAfter <= DateTime.Now) throw InvalidConfig();
        using var stop = CancellationTokenSource.CreateLinkedTokenSource(cancel);
        using var listener = new TcpListener(endpoint);
        listener.Start(8);
        var clients = new List<Task>();
        try
        {
            while (!cancel.IsCancellationRequested)
            {
                // Allow a few extra connections for handshakes, even when every node is online.
                if (clients.Count >= grants.Count + 8) await Task.WhenAny(clients);
                foreach (var completed in clients.Where(t => t.IsCompleted).ToArray())
                {
                    clients.Remove(completed);
                    await completed;
                }
                var client = await listener.AcceptTcpClientAsync(cancel);
                clients.Add(ServeAsync(client, certificate, stop.Token));
            }
        }
        catch (OperationCanceledException) when (cancel.IsCancellationRequested) { }
        finally
        {
            listener.Stop();
            stop.Cancel();
            await Task.WhenAll(clients);
        }
    }

    private async Task ServeAsync(TcpClient client, X509Certificate2 certificate, CancellationToken cancel)
    {
        using (client)
        using (var lifetime = CancellationTokenSource.CreateLinkedTokenSource(cancel))
        try
        {
            lifetime.CancelAfter(10000);
            using var tls = new SslStream(client.GetStream());
            await tls.AuthenticateAsServerAsync(new SslServerAuthenticationOptions
            {
                ServerCertificate = certificate, EnabledSslProtocols = SslProtocols.Tls12 | SslProtocols.Tls13,
                AllowRenegotiation = false
            }, lifetime.Token);
            var frames = new Lines(tls);
            using var session = await HandshakeAsync(frames, tls, lifetime.Token);
            lifetime.CancelAfter(Timeout.Infinite);
            var read = ReceiveAsync(session, frames, lifetime.Token);
            var write = WriteAsync(session, tls, lifetime.Token);
            await Task.WhenAny(read, write);
            lifetime.Cancel();
            await Task.WhenAll(read, write);
        }
        catch (Exception ex) when (ex is IOException or AuthenticationException or SocketException or OperationCanceledException
            or InvalidDataException or InvalidOperationException or JsonException or FormatException or ArgumentException
            or OverflowException or KeyNotFoundException or CryptographicException)
        { /* Reject only this connection. Never log a frame or credential. */ }
    }

    private async Task<FcsNetworkNodes.Session> HandshakeAsync(Lines frames, SslStream tls, CancellationToken cancel)
    {
        using var hello = await frames.ReadAsync(cancel);
        var root = hello.RootElement;
        var id = root.GetProperty("id").GetString();
        var secret = root.GetProperty("token").GetString();
        if (root.GetProperty("protocol").GetString() != "fcs-network/1" || root.GetProperty("type").GetString() != "hello" ||
            id == null || !grants.TryGetValue(id, out var grant) || secret is not { Length: 64 } ||
            !CryptographicOperations.FixedTimeEquals(Encoding.ASCII.GetBytes(secret), grant.Token)) throw new InvalidDataException();
        var session = nodes.Connect(id, grant.Control, root);
        try
        {
            var ready = new { protocol = "fcs-network/1", type = "ready", deviceId = "ext-net-" + id };
            await tls.WriteAsync(Encoding.UTF8.GetBytes(JsonSerializer.Serialize(ready) + "\n"), cancel);
            return session;
        }
        catch { session.Dispose(); throw; }
    }

    private static async Task ReceiveAsync(FcsNetworkNodes.Session session, Lines frames, CancellationToken cancel)
    {
        using var idle = CancellationTokenSource.CreateLinkedTokenSource(cancel);
        var start = Stopwatch.GetTimestamp();
        int count = 0;
        while (true)
        {
            idle.CancelAfter(30000);
            using var frame = await frames.ReadAsync(idle.Token);
            if (Stopwatch.GetElapsedTime(start).TotalSeconds >= 1) { start = Stopwatch.GetTimestamp(); count = 0; }
            if (++count > 20) throw new InvalidDataException();
            session.Receive(frame.RootElement);
        }
    }

    private static async Task WriteAsync(FcsNetworkNodes.Session session, SslStream tls, CancellationToken cancel)
    {
        await foreach (var command in session.Commands.ReadAllAsync(cancel))
        {
            if (command.Length is < 1 or > MaxFrame) throw new InvalidDataException();
            using var deadline = CancellationTokenSource.CreateLinkedTokenSource(cancel);
            deadline.CancelAfter(3000);
            byte[] line = [.. command, (byte)'\n'];
            if (!cancel.IsCancellationRequested && session.IsPending(command)) await tls.WriteAsync(line, deadline.Token);
        }
    }

    private static void CheckKeys(JsonElement item)
    {
        if (item.ValueKind == JsonValueKind.Object)
        {
            var names = new HashSet<string>(StringComparer.Ordinal);
            foreach (var property in item.EnumerateObject())
            {
                if (!names.Add(property.Name)) throw new InvalidDataException("Repeated JSON property.");
                CheckKeys(property.Value);
            }
        }
        else if (item.ValueKind == JsonValueKind.Array)
            foreach (var value in item.EnumerateArray()) CheckKeys(value);
        else if (item.ValueKind == JsonValueKind.String) _ = item.GetString(); // Validate even unconsumed UTF-8 strings.
    }

    // Bound bytes before decoding. Consume a single LF or CRLF line, keeping coalesced frames.
    // The document borrows this buffer and must be disposed before the next read.
    private sealed class Lines(SslStream tls)
    {
        private readonly byte[] buffer = new byte[MaxFrame + 2];
        private int from, to;
        public async Task<JsonDocument> ReadAsync(CancellationToken cancel)
        {
            if (from > 0)
            {
                Buffer.BlockCopy(buffer, from, buffer, 0, to - from);
                Array.Clear(buffer, to - from, from); // Do not keep the hello credential in an idle receive buffer.
                to -= from;
                from = 0;
            }
            int scanned = 0;
            while (true)
            {
                cancel.ThrowIfCancellationRequested();
                int end = Array.IndexOf(buffer, (byte)'\n', scanned, to - scanned);
                if (end >= 0)
                {
                    int size = end > 0 && buffer[end - 1] == '\r' ? end - 1 : end;
                    if (size is < 1 or > MaxFrame) throw new InvalidDataException();
                    from = end + 1;
                    var doc = JsonDocument.Parse(buffer.AsMemory(0, size), new JsonDocumentOptions { MaxDepth = 12 });
                    try { CheckKeys(doc.RootElement); return doc; }
                    catch { doc.Dispose(); throw; }
                }
                if (to == buffer.Length) throw new InvalidDataException();
                scanned = to;
                int read = await tls.ReadAsync(buffer.AsMemory(to), cancel);
                if (read == 0) throw new EndOfStreamException();
                to += read;
            }
        }
    }
}
