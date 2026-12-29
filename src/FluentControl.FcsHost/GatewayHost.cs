using System.Collections.Concurrent;
using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;

internal sealed record HostNode(string DeviceId, string Ip);
internal sealed record HostConfig
{
    public HostNode[] Nodes { get; init; } = [];
    public int PollMilliseconds { get; init; } = 2000;
    public bool Discover { get; init; }
    public void Validate()
    {
        if (PollMilliseconds is < 1000 or > 60000 || Nodes.Length > 32 ||
            Nodes.Select(n => n.DeviceId).Distinct(StringComparer.Ordinal).Count() != Nodes.Length ||
            Nodes.Any(n => !FcsNode.ValidId(n.DeviceId) || FcsAdapters.IsExternal(n.DeviceId) || !LocalIp(n.Ip)))
            throw new InvalidDataException("Invalid nodes.json configuration.");
    }
    public static bool LocalIp(string value)
    {
        if (!IPAddress.TryParse(value, out var ip) || ip.AddressFamily != AddressFamily.InterNetwork) return false;
        var b = ip.GetAddressBytes();
        return b[0] == 10 || b[0] == 172 && b[1] is >= 16 and <= 31 || b[0] == 192 && b[1] == 168;
    }
}

// Bounded persistent history, independent of live state. Historical records are
// never restored into the live cache after a restart. At most one minute is lost
// on power failure; graceful shutdown flushes, atomic replacement preserves the old file.
internal sealed class HostHistory
{
    private const int MaxBytes = 8 * 1024 * 1024;
    private readonly Queue<string> records = new();
    private readonly object gate = new();
    private int bytes;
    private readonly string path;
    public HostHistory(string directory)
    {
        path = Path.Combine(directory, "history.jsonl");
        if (!File.Exists(path)) return;
        if (new FileInfo(path).Length > MaxBytes) throw new InvalidDataException("History exceeds storage limit.");
        foreach (var line in File.ReadLines(path))
        {
            try
            {
                using var doc = JsonDocument.Parse(line, new JsonDocumentOptions { MaxDepth = 20 });
                if (FcsNode.ValidId(doc.RootElement.GetProperty("deviceId").GetString()) &&
                    doc.RootElement.GetProperty("receivedAtUtc").TryGetDateTimeOffset(out _)) AddLine(line);
            }
            catch (Exception e) when (e is JsonException or KeyNotFoundException or InvalidOperationException) { }
        }
    }
    private void AddLine(string line)
    {
        var size = Encoding.UTF8.GetByteCount(line) + 1;
        if (size > 70000) return;
        lock (gate)
        {
            records.Enqueue(line); bytes += size;
            while (bytes > MaxBytes || records.Count > 4096) bytes -= Encoding.UTF8.GetByteCount(records.Dequeue()) + 1;
        }
    }
    public void Add(string id, DateTimeOffset received, JsonElement frame, FcsScope? scope = null)
    {
        if (FcsAccess.Protected(id) && scope?.StorageAllowed != true) return;
        AddLine(JsonSerializer.Serialize(new { deviceId = id, receivedAtUtc = received, frame,
            ownershipId = scope?.OwnershipId, readerId = scope?.ReaderId }));
    }
    public JsonElement[] Read(string id, FcsScope? scope = null)
    {
        if (FcsAccess.Protected(id) && scope?.StorageAllowed != true) return [];
        lock (gate) return records.Select(line => JsonSerializer.Deserialize<JsonElement>(line))
            .Where(r => r.GetProperty("deviceId").GetString() == id && (scope == null ||
                r.TryGetProperty("ownershipId", out var o) && o.ValueKind == JsonValueKind.String && o.GetString() == scope.OwnershipId &&
                r.TryGetProperty("readerId", out var g) && g.ValueKind == JsonValueKind.String && g.GetString() == scope.ReaderId))
            .TakeLast(64).ToArray();
    }
    public void Flush()
    {
        lock (gate)
        {
            using (var stream = new FileStream(path + ".tmp", FileMode.Create, FileAccess.Write, FileShare.None))
            {
                using var writer = new StreamWriter(stream, new UTF8Encoding(false), leaveOpen: true);
                writer.NewLine = "\n";
                foreach (var line in records) writer.WriteLine(line);
                writer.Flush(); stream.Flush(true);
            }
            File.Move(path + ".tmp", path, true);
        }
    }
}

internal sealed record HostSample(JsonElement Frame, DateTimeOffset ReceivedAtUtc, long ReceivedTicks,
    FcsScope? Scope, IReadOnlyDictionary<string, JsonElement> Metadata);
internal sealed class GatewayHost : IDisposable
{
    private sealed class State(HostNode node)
    {
        public readonly HostNode Node = node;
        public HostSample? Latest;
        public bool Failed = true;
        public int ReadingGateway;
    }
    private readonly ConcurrentDictionary<string, State> nodes = new(StringComparer.Ordinal);
    private readonly HttpClient client;
    private HostConfig config;
    private readonly string configPath, dataDirectory;
    private readonly object configurationGate = new();
    private readonly SemaphoreSlim discoveryGate = new(1, 1);
    public readonly HostHistory History;
    public readonly FcsGatewayTree Tree;
    public readonly FcsAdapters Adapters;
    public readonly FcsSubscriptions Subscriptions;
    public TimeSpan Freshness => TimeSpan.FromMilliseconds(config.PollMilliseconds * 3 + 4000);
    public GatewayHost(HostConfig config, string directory, HttpMessageHandler? handler = null)
    {
        config.Validate(); this.config = config; configPath = Path.Combine(directory, "nodes.json");
        dataDirectory = directory;
        client = new HttpClient(handler ?? new HttpClientHandler { AllowAutoRedirect = false, UseCookies = false, UseProxy = false })
            { Timeout = TimeSpan.FromSeconds(3) };
        foreach (var node in config.Nodes) nodes[node.DeviceId] = new State(node);
        History = new(directory);
        Tree = new(directory, "linux-host");
        Adapters = new(directory);
        Subscriptions = new((id, cancel) => Task.FromResult(JsonSerializer.SerializeToElement(Node(id, "data.read", default))),
            id => FcsAccess.Current(dataDirectory, id));
        Adapters.Changed += Subscriptions.Notify;
    }
    public static async Task<JsonElement> ReadJsonAsync(Stream stream, int maximum, CancellationToken cancel)
    {
        using var bytes = new MemoryStream(); var chunk = new byte[2048]; int count;
        while ((count = await stream.ReadAsync(chunk, cancel)) > 0)
        { if (bytes.Length + count > maximum) throw new InvalidDataException("Frame too large."); bytes.Write(chunk, 0, count); }
        using var doc = JsonDocument.Parse(bytes.ToArray(), new JsonDocumentOptions { MaxDepth = 20 });
        return doc.RootElement.Clone();
    }
    private async Task<JsonElement> ReadAsync(HostNode node, string op, FcsAccess? access, CancellationToken cancel)
    {
        var path = FcsNode.Routes[op] + (op == "data.read" ? "?mode=fresh" : "");
        var frame = FcsNode.Validate(await FcsAccess.GetAsync(client, node.Ip, node.DeviceId, path, access, cancel), node.DeviceId);
        if (!frame.GetProperty("ok").GetBoolean()) throw new InvalidDataException("Node operation failed.");
        return frame;
    }
    private async Task PollAsync(State state, CancellationToken cancel)
    {
        try
        {
            // Identity and available operations are rechecked on every collection.
            var id = state.Node.DeviceId;
            var access = FcsAccess.Load(dataDirectory, id);
            var metadata = new Dictionary<string, JsonElement>();
            var info = await ReadAsync(state.Node, "node.info", access, cancel);
            var operations = await ReadAsync(state.Node, "operations.list", access, cancel);
            FcsNode.Require(operations, "data.read", "lan");
            foreach (var op in new[] { "sensors.list", "sampling.get" })
            {
                FcsNode.Require(operations, op, "lan");
                metadata[op] = await ReadAsync(state.Node, op, access, cancel);
            }
            var frame = await ReadAsync(state.Node, "data.read", access, cancel);
            if (frame.GetProperty("data").ValueKind != JsonValueKind.Array) throw new InvalidDataException("Invalid data frame.");
            if (access != null && (access.Scope != FcsAccess.Current(dataDirectory, id) ||
                frame.GetProperty("data").EnumerateArray().Any(row => row.GetProperty("valid").GetBoolean() && !access.Scope.Matches(row))))
                throw new InvalidDataException("Observation authorization changed.");
            if (!nodes.TryGetValue(id, out var current) || !ReferenceEquals(current, state)) return;
            metadata["node.info"] = info; metadata["operations.list"] = operations;
            var received = DateTimeOffset.UtcNow;
            // Publish metadata and data from the same authenticated collection atomically.
            Volatile.Write(ref state.Latest, new(frame, received, Stopwatch.GetTimestamp(), access?.Scope, metadata));
            if (access == null || frame.GetProperty("data").EnumerateArray().All(access.Scope.Matches))
                History.Add(id, received, frame, access?.Scope);
            Volatile.Write(ref state.Failed, false);
            Subscriptions.Notify(state.Node.DeviceId);
        }
        catch (Exception e) when (e is HttpRequestException or InvalidDataException or IOException or OperationCanceledException or
            JsonException or InvalidOperationException or KeyNotFoundException or FormatException)
        { Volatile.Write(ref state.Failed, true); Subscriptions.Notify(state.Node.DeviceId); }
    }
    private HostSample? Live(State state) =>
        !Volatile.Read(ref state.Failed) && Volatile.Read(ref state.Latest) is { } s &&
        Stopwatch.GetElapsedTime(s.ReceivedTicks) <= Freshness && s.Scope == FcsAccess.Current(dataDirectory, state.Node.DeviceId) ? s : null;
    public JsonElement[] ReadHistory(string id)
    {
        if (!FcsAccess.Protected(id)) return History.Read(id);
        return nodes.TryGetValue(id, out var state) && Live(state)?.Scope is { } scope ? History.Read(id, scope) : [];
    }
    public object[] Snapshot() => nodes.Values.OrderBy(s => s.Node.DeviceId).Select(s =>
    {
        var sample = Live(s);
        var scope = FcsAccess.Current(dataDirectory, s.Node.DeviceId);
        return (object)new { deviceId = s.Node.DeviceId, ip = s.Node.Ip, status = sample != null ? "online" : "offline",
            ownershipId = scope?.OwnershipId, readerId = scope?.ReaderId,
            storageAllowed = scope?.StorageAllowed ?? !FcsAccess.Protected(s.Node.DeviceId),
            lux = (double?)null, lastSampleUtc = sample?.ReceivedAtUtc, transport = "lan" };
    }).Concat(Adapters.Snapshot()).ToArray();
    // Selection-only C3 diagnostics: never add another request to the periodic collector.
    // Only a registered, online node with the exact read-only operation is eligible.
    public async Task<object> ReadGatewayAsync(string id, JsonElement arguments, CancellationToken cancel,
        FcsPin? expected = null)
    {
        const string op = "gateway.snapshot";
        FcsNode.Arguments(op, arguments);
        if (!nodes.TryGetValue(id, out var state) || Live(state) is not { } sample ||
            !sample.Metadata.TryGetValue("operations.list", out var catalog))
            throw new IOException("Device unavailable.");
        expected?.Require(sample.Scope);
        FcsNode.Require(catalog, op, "lan");
        if (Interlocked.Exchange(ref state.ReadingGateway, 1) != 0) throw new IOException("Node busy.");
        try
        {
            var access = FcsAccess.Load(dataDirectory, id);
            if (access?.Scope != sample.Scope) throw new IOException("Authorization changed.");
            var frame = await ReadAsync(state.Node, op, access, cancel);
            if (!nodes.TryGetValue(id, out var current) || !ReferenceEquals(state, current) ||
                Live(state) is not { } live || live.Scope != sample.Scope)
                throw new IOException("Gateway route changed.");
            return new { protocol = "fcs-gateway/1", result = frame, transport = "lan" };
        }
        finally { Volatile.Write(ref state.ReadingGateway, 0); }
    }
    internal static JsonElement[] FilterData(JsonElement frame, JsonElement arguments)
    {
        string? Filter(string name) => arguments.TryGetProperty(name, out var p) ? p.GetString() : null;
        var sensor = Filter("sensorId"); var signal = Filter("signalId");
        var filtered = frame.GetProperty("data").EnumerateArray().Where(d =>
            (sensor == null || d.GetProperty("sensorId").GetString() == sensor) &&
            (signal == null || d.GetProperty("signalId").GetString() == signal)).ToArray();
        // A healthy, unconfigured C3 has no signals until the first binding.
        if (filtered.Length == 0 && (sensor != null || signal != null)) throw new InvalidDataException("Unknown signal.");
        return filtered;
    }
    public object Node(string id, string op, JsonElement arguments, FcsPin? expected = null)
    {
        if (FcsAdapters.IsExternal(id)) return Adapters.Node(id, op, arguments);
        arguments = FcsNode.Arguments(op, arguments);
        if (!FcsNode.Routes.ContainsKey(op)) throw new InvalidDataException("USB required.");
        if (!nodes.TryGetValue(id, out var state) || Live(state) is not { } sample) throw new IOException("Device unavailable.");
        expected?.Require(sample.Scope);
        if (op != "data.read")
        {
            // Filtered sampling metadata is not represented as an unfiltered reply.
            if (arguments.EnumerateObject().Any()) throw new InvalidDataException("Filtered metadata is unavailable.");
            return new { protocol = "fcs-gateway/1", result = sample.Metadata[op], transport = "lan" };
        }
        // Preserve every node envelope field and its sequence; transport timestamps
        // belong to the Gateway envelope, never fabricate a node sample timestamp.
        var result = sample.Frame.EnumerateObject().ToDictionary(p => p.Name, p => (object)p.Value);
        result["data"] = FilterData(sample.Frame, arguments);
        return new { protocol = "fcs-gateway/1", result, transport = "lan", receivedAtUtc = sample.ReceivedAtUtc,
            sampleAgeMilliseconds = (int)Math.Max(0, Stopwatch.GetElapsedTime(sample.ReceivedTicks).TotalMilliseconds),
            maxAgeMilliseconds = (int)Freshness.TotalMilliseconds };
    }
    // Serializes manual and scheduled discovery with configuration changes.
    public async Task ScanAsync(CancellationToken cancel)
    {
        await discoveryGate.WaitAsync(cancel);
        try { await DiscoverAsync(cancel); }
        finally { discoveryGate.Release(); }
    }
    private void Persist(HostConfig next)
    {
        next.Validate();
        var temporary = configPath + ".tmp";
        using (var stream = new FileStream(temporary, FileMode.Create, FileAccess.Write, FileShare.None))
        {
            JsonSerializer.Serialize(stream, next, new JsonSerializerOptions { WriteIndented = true });
            stream.Flush(true);
        }
        File.Move(temporary, configPath, true);
        Volatile.Write(ref config, next);
    }
    public object SaveNode(string id, string ip)
    {
        if (!FcsNode.ValidId(id) || FcsAdapters.IsExternal(id) || !HostConfig.LocalIp(ip)) throw new InvalidDataException("Invalid node.");
        lock (configurationGate)
        {
            if (!nodes.ContainsKey(id) && nodes.Count >= 32) throw new InvalidDataException("Node limit reached.");
            var node = new HostNode(id, ip);
            Persist(config with { Nodes = config.Nodes.Where(n => n.DeviceId != id).Append(node).ToArray() });
            // A changed route must not reuse old live samples or metadata.
            nodes.AddOrUpdate(id, _ => new State(node), (_, old) => old.Node == node ? old : new State(node));
        }
        return new { protocol = "fcs-gateway/1", devices = Snapshot() };
    }
    public object RemoveNode(string id)
    {
        if (!FcsNode.ValidId(id) || FcsAdapters.IsExternal(id)) throw new InvalidDataException("Invalid node.");
        lock (configurationGate)
        {
            Persist(config with { Nodes = config.Nodes.Where(n => n.DeviceId != id).ToArray() });
            nodes.TryRemove(id, out _);
        }
        // Removes the registration, not device settings or saved history.
        // A subsequent explicit/automatic discovery may find the device again.
        return new { protocol = "fcs-gateway/1", devices = Snapshot() };
    }
    private async Task DiscoverAsync(CancellationToken cancel)
    {
        using var udp = new UdpClient(0) { EnableBroadcast = true };
        await udp.SendAsync(Encoding.ASCII.GetBytes("FC-DISCOVER/1"), new IPEndPoint(IPAddress.Broadcast, 42735), cancel);
        using var deadline = CancellationTokenSource.CreateLinkedTokenSource(cancel); deadline.CancelAfter(1500);
        try
        {
            while (nodes.Count < 32)
            {
                var reply = await udp.ReceiveAsync(deadline.Token);
                if (reply.Buffer.Length > 1024 || !HostConfig.LocalIp(reply.RemoteEndPoint.Address.ToString())) continue;
                try
                {
                    using var doc = JsonDocument.Parse(reply.Buffer);
                    var root = doc.RootElement; var id = root.GetProperty("sourceId").GetString();
                    if (root.GetProperty("protocol").GetString() == "fc-device/1" && FcsNode.ValidId(id) && !FcsAdapters.IsExternal(id!))
                    {
                        var candidate = new HostNode(id!, reply.RemoteEndPoint.Address.ToString());
                        // The subsequent v2 poll validates identity before exposing anything online.
                        // Explicitly configured IPs always take precedence.
                        lock (configurationGate)
                        {
                            if (nodes.Count < 32 && !config.Nodes.Any(n => n.DeviceId == id))
                                nodes.AddOrUpdate(id!, _ => new State(candidate), (_, old) => old.Node == candidate ? old : new State(candidate));
                        }
                    }
                }
                catch (Exception e) when (e is JsonException or KeyNotFoundException or InvalidOperationException) { }
            }
        }
        catch (OperationCanceledException) when (!cancel.IsCancellationRequested) { }
    }
    public async Task RunAsync(CancellationToken cancel)
    {
        var discoveryAt = DateTimeOffset.MinValue; var flushAt = DateTimeOffset.UtcNow;
        try
        {
            while (!cancel.IsCancellationRequested)
            {
                if (config.Discover && DateTimeOffset.UtcNow - discoveryAt > TimeSpan.FromSeconds(30))
                {
                    try { await ScanAsync(cancel); } catch (SocketException) { }
                    discoveryAt = DateTimeOffset.UtcNow;
                }
                await Parallel.ForEachAsync(nodes.Values, new ParallelOptions { MaxDegreeOfParallelism = 4, CancellationToken = cancel },
                    async (state, token) => await PollAsync(state, token));
                if (DateTimeOffset.UtcNow - flushAt >= TimeSpan.FromMinutes(1)) { History.Flush(); flushAt = DateTimeOffset.UtcNow; }
                await Task.Delay(config.PollMilliseconds, cancel);
            }
        }
        catch (OperationCanceledException) when (cancel.IsCancellationRequested) { }
        finally { History.Flush(); }
    }
    public void Dispose() => client.Dispose();
}
