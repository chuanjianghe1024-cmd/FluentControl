using System.Diagnostics;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;

// Local manager projection. Labels and placement never become device or routing authority.
// Each host owns one instance for its data directory. Snapshot does no device I/O.
internal sealed class FcsGatewayTree
{
    private const string Protocol = "fcs-gateway/1";
    private const int MaxLabels = 256;
    private static readonly JsonSerializerOptions Json = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
        UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow
    };
    private sealed record Label(string Kind, string Id, string Name, string Location,
        string? OwnershipId = null, string? ReaderId = null);
    private readonly object gate = new();
    private readonly string directory, platform, labelsFile;
    private readonly string? gatewayId;
    private readonly Stopwatch uptime = Stopwatch.StartNew();
    private long previousTicks;
    private TimeSpan previousCpu;
    private double? cpuPercent;

    public FcsGatewayTree(string directory, string platform)
    {
        this.directory = directory;
        this.platform = platform;
        labelsFile = Path.Combine(directory, "labels.json");
        try
        {
            Directory.CreateDirectory(directory);
            var path = Path.Combine(directory, "gateway.id");
            if (!File.Exists(path))
            {
                try { Save(path, System.Text.Encoding.ASCII.GetBytes("gw-" + Guid.NewGuid().ToString("N")), false); }
                catch (IOException) when (File.Exists(path)) { } // Another instance created it first.
            }
            var id = new FileInfo(path).Length == 35 ? File.ReadAllText(path) : "";
            if (IsGatewayId(id)) gatewayId = id;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
        // A damaged or inaccessible identity must not rotate implicitly or stop local reads.
    }

    private static bool IsGatewayId(string id) => id.Length == 35 && id.StartsWith("gw-", StringComparison.Ordinal) &&
        Guid.TryParseExact(id[3..], "N", out var parsed) && id == "gw-" + parsed.ToString("N");

    private static void Save(string path, byte[] data, bool replace)
    {
        var temporary = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            var options = new FileStreamOptions { Mode = FileMode.CreateNew, Access = FileAccess.Write };
            if (!OperatingSystem.IsWindows()) options.UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite;
            using (var file = new FileStream(temporary, options))
            {
                file.Write(data);
                file.Flush(true);
            }
            File.Move(temporary, path, replace);
        }
        finally { File.Delete(temporary); }
    }

    private static Label Validate(Label? value)
    {
        if (value == null || value.Kind is not ("gateway" or "device") || !FcsNode.ValidId(value.Id) ||
            value.Name is not { Length: <= 64 } || value.Location is not { Length: <= 128 } ||
            value.Name.Any(char.IsControl) || value.Location.Any(char.IsControl))
            throw new InvalidDataException("Invalid label.");
        return value with { Name = value.Name.Trim(), Location = value.Location.Trim() };
    }

    private Dictionary<(string, string), Label> ReadLabels()
    {
        var result = new Dictionary<(string, string), Label>();
        if (!File.Exists(labelsFile)) return result;
        if (new FileInfo(labelsFile).Length > 512 * 1024) throw new InvalidDataException("Label file too large.");
        var labels = JsonSerializer.Deserialize<Label[]>(File.ReadAllBytes(labelsFile), Json);
        if (labels is null || labels.Length > MaxLabels) throw new InvalidDataException("Invalid label count.");
        foreach (var entry in labels)
        {
            var label = Validate(entry);
            if (!result.TryAdd((label.Kind, label.Id), label)) throw new InvalidDataException("Duplicate label.");
        }
        return result;
    }

    private static JsonArray DeviceRows(object[] devices) => JsonSerializer.SerializeToNode(devices, Json)!.AsArray();

    public object SetLabel(JsonElement arguments, object[] devices)
    {
        if (gatewayId == null || arguments.ValueKind != JsonValueKind.Object || arguments.EnumerateObject().Count() != 4)
            throw new InvalidDataException("Invalid label arguments.");
        if (arguments.EnumerateObject().Any(p => p.Name is not ("kind" or "id" or "name" or "location")))
            throw new InvalidDataException("Invalid label arguments.");
        var label = Validate(JsonSerializer.Deserialize<Label>(arguments, Json));
        if (label.Kind == "device" && FcsAccess.Protected(label.Id))
        {
            var scope = FcsAccess.Current(directory, label.Id);
            if (scope?.StorageAllowed != true) throw new InvalidDataException("Pair the device first.");
            label = label with { OwnershipId = scope.OwnershipId, ReaderId = scope.ReaderId };
        }
        var key = (label.Kind, label.Id);
        var clear = label.Name.Length == 0 && label.Location.Length == 0;
        lock (gate)
        {
            var labels = ReadLabels();
            if (label.Kind == "gateway" ? label.Id != gatewayId :
                !(clear && labels.ContainsKey(key)) && !DeviceRows(devices).Any(n => n!["deviceId"]!.GetValue<string>() == label.Id))
                throw new InvalidDataException("Unknown label target.");
            if (clear) labels.Remove(key);
            else labels[key] = label;
            if (labels.Count > MaxLabels) throw new InvalidDataException("Label limit reached.");
            Save(labelsFile, JsonSerializer.SerializeToUtf8Bytes(labels.Values, Json), true);
        }
        return new { protocol = Protocol, saved = true };
    }

    // The export worker owns the grants and the active controller. The manager can
    // only request a different permutation of the current candidates, or pause.
    private sealed record ControlState(int Revision, bool Paused, JsonElement Parents);

    private static JsonElement ControlFile(string path)
    {
        using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete);
        if (stream.Length is < 2 or > 16384) throw new InvalidDataException("Invalid control file size.");
        using var document = JsonDocument.Parse(stream, new JsonDocumentOptions { MaxDepth = 5 });
        return document.RootElement.Clone();
    }

    private static void Fields(JsonElement item, params string[] names)
    {
        // Exact shape also rejects duplicate keys and accidental credential fields.
        if (item.ValueKind != JsonValueKind.Object || item.EnumerateObject().Count() != names.Length ||
            names.Any(name => !item.TryGetProperty(name, out _)))
            throw new InvalidDataException("Invalid control fields.");
    }

    private static int Revision(JsonElement item)
    {
        var value = item.GetProperty("revision");
        if (value.ValueKind != JsonValueKind.Number || !value.TryGetInt32(out var revision) || revision < 0 ||
            item.GetProperty("paused").ValueKind is not (JsonValueKind.True or JsonValueKind.False))
            throw new InvalidDataException("Invalid control revision or pause flag.");
        return revision;
    }

    private ControlState? ReadControl()
    {
        try
        {
            var state = ControlFile(Path.Combine(directory, "mount-control-state.json"));
            Fields(state, "root", "updatedUtc", "revision", "paused", "parents");
            var stamp = state.GetProperty("updatedUtc");
            var parents = state.GetProperty("parents");
            if (state.GetProperty("root").GetString() != gatewayId || stamp.GetString() is not string utc ||
                !(utc.EndsWith('Z') || utc.EndsWith("+00:00", StringComparison.Ordinal)) ||
                !stamp.TryGetDateTimeOffset(out var updated) || (DateTimeOffset.UtcNow - updated).TotalSeconds is < -1 or > 15 ||
                parents.GetArrayLength() is < 1 or > 16) return null;
            var revision = Revision(state);
            var paused = state.GetProperty("paused").GetBoolean();
            var ids = new HashSet<string>(StringComparer.Ordinal);
            var primaryAllowed = !paused;
            foreach (var parent in parents.EnumerateArray())
            {
                Fields(parent, "gatewayId", "role", "actions");
                var id = parent.GetProperty("gatewayId").GetString();
                var role = parent.GetProperty("role").GetString();
                var actions = parent.GetProperty("actions");
                if (id == null || !IsGatewayId(id) || id == gatewayId || !ids.Add(id) ||
                    role is not ("primary" or "standby" or "offline") || actions.GetArrayLength() is < 1 or > 2) return null;
                if (role == "primary")
                {
                    if (!primaryAllowed) return null;
                    primaryAllowed = false;
                }
                var allowed = new HashSet<string>(StringComparer.Ordinal);
                foreach (var action in actions.EnumerateArray().Select(item => item.GetString()))
                    if (action is not ("wol.send" or "sampling.set") || !allowed.Add(action)) return null;
            }
            return new(revision, paused, parents);
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or JsonException or
            InvalidDataException or InvalidOperationException) { return null; }
    }

    public object SetControlOrder(JsonElement arguments)
    {
        Fields(arguments, "revision", "paused", "order");
        var revision = Revision(arguments);
        var paused = arguments.GetProperty("paused").GetBoolean();
        var order = arguments.GetProperty("order");
        lock (gate)
        {
            var state = ReadControl();
            if (gatewayId == null || state == null || revision != state.Revision || revision == int.MaxValue ||
                order.ValueKind != JsonValueKind.Array || order.GetArrayLength() != state.Parents.GetArrayLength())
                throw new InvalidDataException("Unavailable or outdated control order.");
            var remaining = state.Parents.EnumerateArray().Select(p => p.GetProperty("gatewayId").GetString()!)
                .ToHashSet(StringComparer.Ordinal);
            foreach (var id in order.EnumerateArray())
                if (id.ValueKind != JsonValueKind.String || !remaining.Remove(id.GetString()!))
                    throw new InvalidDataException("Expected each authorized parent exactly once.");
            var path = Path.Combine(directory, "mount-control-order.json");
            try
            {
                // A submitted order remains pending until the worker publishes its revision.
                var prior = ControlFile(path);
                Fields(prior, "root", "revision", "paused", "order");
                if (prior.GetProperty("root").GetString() != gatewayId || Revision(prior) > revision)
                    throw new InvalidDataException("Pending or foreign control order.");
            }
            catch (FileNotFoundException) { } // No order submitted yet.
            var request = new { root = gatewayId, revision = revision + 1, paused, order };
            Save(path, JsonSerializer.SerializeToUtf8Bytes(request, Json), true);
            return new { protocol = Protocol, ok = true, saved = true, request.revision };
        }
    }

    // A short burst of clients must not make the CPU interval approach zero. The first
    // sample is intentionally unknown. Only this process is measured, not child workers.
    private double? Cpu(Process process)
    {
        lock (gate)
        {
            var ticks = Stopwatch.GetTimestamp();
            var seconds = Stopwatch.GetElapsedTime(previousTicks, ticks).TotalSeconds;
            if (previousTicks != 0 && seconds < .5) return cpuPercent;
            var total = process.TotalProcessorTime;
            if (previousTicks != 0)
                cpuPercent = Math.Round(Math.Clamp(100 * (total - previousCpu).TotalSeconds /
                    (seconds * Environment.ProcessorCount), 0, 100), 2);
            previousCpu = total;
            previousTicks = ticks;
            return cpuPercent;
        }
    }

    public object Snapshot(object[] devices, FcsSubscriptions? subscriptions)
    {
        if (gatewayId == null) throw new InvalidDataException("Gateway identity unavailable.");
        Dictionary<(string, string), Label> labels;
        var labelsAvailable = true;
        try { lock (gate) labels = ReadLabels(); }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or JsonException or InvalidDataException)
        {
            labels = new();
            labelsAvailable = false; // Keep diagnostics usable without destroying a damaged file.
        }
        var root = labels.GetValueOrDefault(("gateway", gatewayId));
        var rows = DeviceRows(devices);
        var mounts = FcsMounts.Read(directory, gatewayId, rows);
        int online = 0;
        foreach (var item in rows)
        {
            var row = item!.AsObject();
            var id = row["deviceId"]!.GetValue<string>();
            var label = labels.GetValueOrDefault(("device", id));
            var scope = FcsAccess.Current(directory, id);
            if (FcsAccess.Protected(id) && (scope?.StorageAllowed != true ||
                scope.OwnershipId != label?.OwnershipId || scope.ReaderId != label?.ReaderId)) label = null;
            row["ownershipId"] = scope?.OwnershipId;
            row["readerId"] = scope?.ReaderId;
            row["controlAllowed"] = scope?.ControlAllowed ?? false;
            row["uploadAllowed"] = scope?.UploadAllowed ?? false;
            row["storageAllowed"] = scope?.StorageAllowed ?? !FcsAccess.Protected(id);
            row["name"] = label?.Name ?? "";
            row["location"] = label?.Location ?? "";
            if (row["status"]!.GetValue<string>() == "online") online++;
        }
        var (signals, sources) = subscriptions?.Counts() ?? (0, 0);
        using var process = Process.GetCurrentProcess();
        var gateway = new
        {
            gatewayId, name = root?.Name ?? "", location = root?.Location ?? "", platform, status = "online",
            version = typeof(FcsGatewayTree).Assembly.GetName().Version?.ToString(),
            uptimeSeconds = (long)uptime.Elapsed.TotalSeconds, cpuPercent = Cpu(process),
            workingSetBytes = process.WorkingSet64, privateBytes = process.PrivateMemorySize64,
            subscriptionSignals = signals, subscriptionDevices = sources, onlineDevices = online, totalDevices = rows.Count
        };
        var control = ReadControl();
        if (control == null) return new { protocol = Protocol, labelsAvailable, devices = rows, mounts, gateway };
        var mountControl = new { revision = control.Revision, paused = control.Paused, parents = control.Parents };
        return new { protocol = Protocol, labelsAvailable, devices = rows, mounts, gateway, mountControl };
    }
}
