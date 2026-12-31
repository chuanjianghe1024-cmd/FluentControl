using System.Diagnostics;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Threading.Channels;

// Nodes own one authenticated connection, never a Gateway credential or an RPC route.
// Readers see ordinary virtual resources. Only the separate manager surface can send a value.
internal sealed class FcsNetworkNodes(Func<string, bool> reserved, Action<string> changed)
{
    private const string Protocol = "fcs-gateway/1";
    private readonly object gate = new();
    private readonly Dictionary<string, Session> sessions = new(StringComparer.Ordinal);
    private readonly long started = Stopwatch.GetTimestamp();

    private static void Fields(JsonElement obj, params string[] allowed)
    {
        if (obj.ValueKind != JsonValueKind.Object) throw new InvalidDataException("Expected an object.");
        var seen = new HashSet<string>(StringComparer.Ordinal);
        foreach (var field in obj.EnumerateObject())
            if (!seen.Add(field.Name) || !allowed.Contains(field.Name))
                throw new InvalidDataException("Unexpected or duplicate field.");
    }

    private static string Text(JsonElement obj, string key, string? fallback = null)
    {
        if (fallback != null && !obj.TryGetProperty(key, out _)) return fallback;
        var field = obj.GetProperty(key);
        if (field.ValueKind != JsonValueKind.String || field.GetString() is not { } text ||
            text.Length > 64 || text.Any(char.IsControl)) throw new InvalidDataException("Invalid field.");
        return text;
    }

    private static IEnumerable<JsonElement> Catalog(JsonElement hello, string name)
    {
        if (!hello.TryGetProperty(name, out var rows)) yield break;
        if (rows.ValueKind != JsonValueKind.Array || rows.GetArrayLength() > 32)
            throw new InvalidDataException("Invalid capability list.");
        var ids = new HashSet<string>(StringComparer.Ordinal);
        foreach (var row in rows.EnumerateArray())
        {
            var id = Text(row, "id");
            if (!FcsNode.ValidId(id) || !ids.Add(id)) throw new InvalidDataException("Invalid capability id.");
            yield return row;
        }
    }

    private static string ScalarType(JsonElement row, bool control)
    {
        var type = Text(row, "valueType", "number");
        if (type is "number" or "integer" or "boolean" or "string" || control && type == "trigger") return type;
        throw new InvalidDataException("Invalid value type.");
    }

    private static FcsAdapters.Signal Signal(string deviceId, JsonElement row)
    {
        Fields(row, "id", "label", "valueType", "unit", "staleMilliseconds");
        var stale = 5000;
        if (row.TryGetProperty("staleMilliseconds", out var t) && (t.ValueKind != JsonValueKind.Number ||
            !t.TryGetInt32(out stale) || stale is < 500 or > 60000)) throw new InvalidDataException("Invalid sample lifetime.");
        return new() { DeviceId = deviceId, SensorId = "main", SignalId = Text(row, "id"),
            Label = row.TryGetProperty("label", out _) ? Text(row, "label") : null,
            ValueType = ScalarType(row, false), Unit = Text(row, "unit", ""), StaleMilliseconds = stale };
    }

    private static bool ValidScalar(JsonElement value, string type) =>
        FcsAdapters.ValidValue(value, type) && (type != "string" || value.GetString()!.Length <= 256);

    internal sealed record Control(string Id, string Label, string ValueType, string Unit,
        [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] JsonElement? Min,
        [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] JsonElement? Max,
        [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string[]? Options)
    {
        private static int Compare(string type, JsonElement a, JsonElement b) =>
            type == "integer" ? a.GetInt64().CompareTo(b.GetInt64()) : a.GetDouble().CompareTo(b.GetDouble());

        public static Control Parse(JsonElement row)
        {
            Fields(row, "id", "label", "valueType", "unit", "min", "max", "options");
            var id = Text(row, "id");
            var type = ScalarType(row, true);
            var hasMin = row.TryGetProperty("min", out var min);
            var hasMax = row.TryGetProperty("max", out var max);
            if (hasMin != hasMax || hasMin && (type is not ("number" or "integer") ||
                !ValidScalar(min, type) || !ValidScalar(max, type) || Compare(type, min, max) > 0))
                throw new InvalidDataException("Invalid control bounds.");
            string[]? options = null;
            if (row.TryGetProperty("options", out var choices))
            {
                if (type != "string" || choices.ValueKind != JsonValueKind.Array || choices.GetArrayLength() is < 1 or > 32 ||
                    choices.EnumerateArray().Any(v => !ValidScalar(v, "string") || string.IsNullOrWhiteSpace(v.GetString())))
                    throw new InvalidDataException("Invalid control choices.");
                options = choices.EnumerateArray().Select(v => v.GetString()!).ToArray();
                if (options.Distinct().Count() != options.Length) throw new InvalidDataException("Repeated choice.");
            }
            return new(id, Text(row, "label", id), type, Text(row, "unit", ""),
                hasMin ? min.Clone() : null, hasMax ? max.Clone() : null, options);
        }

        public bool Accepts(JsonElement value) => ValueType == "trigger" ? value.ValueKind == JsonValueKind.Null :
            ValidScalar(value, ValueType) && (Options == null || Options.Contains(value.GetString())) &&
            (Min == null || Compare(ValueType, value, Min.Value) >= 0 && Compare(ValueType, value, Max!.Value) <= 0);
    }

    internal Session Connect(string id, bool allowControl, JsonElement hello)
    {
        var deviceId = "ext-net-" + id;
        Fields(hello, "protocol", "type", "id", "token", "signals", "controls", "extensions");
        if (!FcsNode.ValidId(id) || id.Length > 32 || reserved(deviceId) || Text(hello, "id") != id ||
            Text(hello, "protocol") != "fcs-network/1" || Text(hello, "type") != "hello")
            throw new InvalidDataException("Invalid or reserved network identity.");
        var signals = Catalog(hello, "signals").Select(s => Signal(deviceId, s)).ToArray();
        var controls = Catalog(hello, "controls").Select(Control.Parse).ToArray();
        if (signals.Length + controls.Length == 0) throw new InvalidDataException("No capabilities.");
        var session = new Session(this, deviceId, id, allowControl, signals, controls);
        lock (gate)
        {
            if (sessions.TryGetValue(deviceId, out var existing) && existing.Online)
                throw new InvalidDataException("Node already connected.");
            sessions[deviceId] = session;
        }
        changed(deviceId);
        return session;
    }

    internal object[] Snapshot()
    {
        lock (gate) return sessions.Values.OrderBy(s => s.DeviceId, StringComparer.Ordinal).Select(s => (object)new {
            deviceId = s.DeviceId, ip = "", usbPort = (string?)null, status = s.Online ? "online" : "offline",
            lux = (double?)null, lastSampleUtc = s.LastSample, transport = "adapter", adapterId = s.Id, adapterKind = "network"
        }).ToArray();
    }

    private Session Lookup(string deviceId) => sessions.TryGetValue(deviceId, out var node) ? node :
        throw new InvalidDataException("Network device unavailable.");

    internal object Read(string deviceId, string operation, JsonElement arguments)
    {
        lock (gate)
        {
            var node = Lookup(deviceId);
            return FcsAdapters.ReadFrame(deviceId, operation, arguments, node.Id, "network", node.Signals, node.Samples);
        }
    }

    internal object Controls(string deviceId)
    {
        lock (gate)
        {
            var s = Lookup(deviceId);
            return new { protocol = Protocol, deviceId, online = s.Online, enabled = s.AllowControl,
                revision = s.Revision, controls = s.Controls };
        }
    }

    internal async Task<object> InvokeAsync(string deviceId, JsonElement arguments, CancellationToken cancel)
    {
        Fields(arguments, "revision", "id", "value");
        var revision = Text(arguments, "revision");
        var id = Text(arguments, "id");
        var value = arguments.GetProperty("value");
        var requestId = Guid.NewGuid().ToString("N");
        Session session;
        Pending pending;
        lock (gate)
        {
            cancel.ThrowIfCancellationRequested();
            session = Lookup(deviceId);
            if (!session.Online || !session.AllowControl || session.Revision != revision || session.Current != null ||
                !session.Controls.Any(c => c.Id == id && c.Accepts(value)))
                throw new InvalidDataException("Operation not available.");
            pending = new(requestId, JsonSerializer.SerializeToUtf8Bytes(new { type = "invoke", requestId, id, value }));
            session.Current = pending;
            if (!session.Outbound.Writer.TryWrite(pending.Frame))
            {
                session.Current = null;
                throw new InvalidDataException("Node busy.");
            }
        }
        string status;
        try { status = await pending.Result.Task.WaitAsync(TimeSpan.FromSeconds(2), cancel); }
        catch (Exception e) when (e is TimeoutException or OperationCanceledException) { status = "unconfirmed"; }
        finally { lock (gate) if (session.Current == pending) session.Current = null; }
        return new { protocol = Protocol, requestId, status };
    }

    internal sealed class Pending(string requestId, byte[] frame)
    {
        private readonly long created = Stopwatch.GetTimestamp();
        internal bool Live => Stopwatch.GetElapsedTime(created) < TimeSpan.FromSeconds(2);
        internal readonly string RequestId = requestId;
        internal readonly byte[] Frame = frame;
        internal readonly TaskCompletionSource<string> Result = new(TaskCreationOptions.RunContinuationsAsynchronously);
    }

    internal sealed class Session(FcsNetworkNodes owner, string deviceId, string id, bool allowControl,
        FcsAdapters.Signal[] signals, Control[] controls) : IDisposable
    {
        internal readonly string DeviceId = deviceId, Id = id, Revision = Guid.NewGuid().ToString("N");
        internal readonly bool AllowControl = allowControl;
        internal readonly FcsAdapters.Signal[] Signals = signals;
        internal readonly Control[] Controls = controls;
        internal readonly Dictionary<string, FcsAdapters.Sample> Samples = new(StringComparer.Ordinal);
        internal readonly Channel<byte[]> Outbound = Channel.CreateBounded<byte[]>(1);
        internal Pending? Current;
        internal DateTimeOffset? LastSample;
        internal bool Online = true;
        private long sequence = -1;
        public ChannelReader<byte[]> Commands => Outbound.Reader;
        public bool IsPending(byte[] command)
        {
            lock (owner.gate) return Online && Current is { Live: true } p && p.Frame == command && !p.Result.Task.IsCompleted;
        }

        public void Receive(JsonElement message)
        {
            lock (owner.gate)
            {
                if (!Online) throw new InvalidDataException("Session closed.");
                switch (Text(message, "type"))
                {
                    case "ping": Fields(message, "type"); return;
                    case "result":
                        Fields(message, "type", "requestId", "ok");
                        var requestId = Text(message, "requestId");
                        var ok = message.GetProperty("ok").GetBoolean();
                        if (Current is { Live: true } p && requestId == p.RequestId)
                            p.Result.TrySetResult(ok ? "confirmed" : "rejected");
                        return; // A late acknowledgement must not resolve the next request.
                    case "data": Update(message); break;
                    default: throw new InvalidDataException("Unsupported network frame.");
                }
            }
            owner.Notify(DeviceId);
        }

        private void Update(JsonElement message)
        {
            Fields(message, "type", "sequence", "values");
            var seq = message.GetProperty("sequence");
            if (seq.ValueKind != JsonValueKind.Number || !seq.TryGetInt64(out var next) || next <= sequence)
                throw new InvalidDataException("Invalid sequence.");
            var values = message.GetProperty("values");
            var batch = new Dictionary<string, FcsAdapters.Sample>(StringComparer.Ordinal);
            var now = DateTimeOffset.UtcNow;
            long ticks = Stopwatch.GetTimestamp();
            foreach (var pair in values.EnumerateObject())
            {
                var signal = Signals.FirstOrDefault(s => s.SignalId == pair.Name);
                var valid = pair.Value.ValueKind != JsonValueKind.Null;
                if (signal == null || valid && !ValidScalar(pair.Value, signal.ValueType) ||
                    !batch.TryAdd(signal.Key, new(pair.Value.Clone(), valid, next, now, ticks, 0, owner.Uptime)))
                    throw new InvalidDataException("Invalid network value.");
            }
            if (batch.Count == 0) throw new InvalidDataException("No data.");
            foreach (var item in batch) Samples[item.Key] = item.Value;
            sequence = next;
            LastSample = now;
        }

        public void Dispose()
        {
            lock (owner.gate)
            {
                if (!Online) return;
                Online = false;
                Samples.Clear();
                Current?.Result.TrySetResult("unconfirmed");
                Outbound.Writer.TryComplete();
            }
            owner.Notify(DeviceId);
        }
    }

    private long Uptime => (long)Stopwatch.GetElapsedTime(started).TotalMilliseconds;
    private void Notify(string deviceId) => changed(deviceId);
}
