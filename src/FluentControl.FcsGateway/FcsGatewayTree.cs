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
    private sealed record Label(string Kind, string Id, string Name, string Location);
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
            if (id.StartsWith("gw-", StringComparison.Ordinal) && Guid.TryParseExact(id[3..], "N", out var parsed) &&
                id == "gw-" + parsed.ToString("N")) gatewayId = id;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
        // A damaged or inaccessible identity must not rotate implicitly or stop local reads.
    }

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
        var label = Validate(JsonSerializer.Deserialize<Label>(arguments, Json));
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
            var label = labels.GetValueOrDefault(("device", row["deviceId"]!.GetValue<string>()));
            row["name"] = label?.Name ?? "";
            row["location"] = label?.Location ?? "";
            if (row["status"]!.GetValue<string>() == "online") online++;
        }
        var (signals, sources) = subscriptions?.Counts() ?? (0, 0);
        using var process = Process.GetCurrentProcess();
        return new
        {
            protocol = Protocol, labelsAvailable, devices = rows,
            mounts,
            gateway = new
            {
                gatewayId, name = root?.Name ?? "", location = root?.Location ?? "", platform, status = "online",
                version = typeof(FcsGatewayTree).Assembly.GetName().Version?.ToString(),
                uptimeSeconds = (long)uptime.Elapsed.TotalSeconds, cpuPercent = Cpu(process),
                workingSetBytes = process.WorkingSet64, privateBytes = process.PrivateMemorySize64,
                subscriptionSignals = signals, subscriptionDevices = sources, onlineDevices = online, totalDevices = rows.Count
            }
        };
    }
}
