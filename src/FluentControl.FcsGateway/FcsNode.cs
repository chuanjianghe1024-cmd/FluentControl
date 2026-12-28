using System.Text.Json;

// Closed operation set. Device capabilities can restrict it, never expand authority.
internal static class FcsNode
{
    public static bool ValidId(string? id) => id is { Length: > 0 and <= 100 } &&
        id.All(c => char.IsAsciiLetterOrDigit(c) || c is '-' or '_');
    public static readonly string[] Operations = { "node.info", "sensors.list", "operations.list",
        "data.read", "sampling.get", "sampling.set", "cache.read", "plugin.list", "storage.get", "plugin.begin", "plugin.chunk", "plugin.commit", "plugin.abort",
        "plugin.configure", "plugin.remove", "plugin.rollback", "plugin.recover", "plugin.run", "rules.list", "rules.set", "bridge.status", "bridge.configure", "gateway.snapshot",
        "module.list", "module.scan", "module.install", "module.test", "module.remove" };
    public static bool IsWrite(string op) => op is "sampling.set" or "plugin.begin" or "plugin.chunk" or "plugin.commit" or "plugin.abort"
        or "plugin.configure" or "plugin.remove" or "plugin.rollback" or "plugin.recover" or "plugin.run" or "rules.set" or "bridge.configure"
        or "module.install" or "module.remove";
    public static readonly Dictionary<string, string> Routes = new()
    { ["node.info"] = "/v2/node", ["sensors.list"] = "/v2/sensors", ["operations.list"] = "/v2/operations",
      ["data.read"] = "/v2/data", ["sampling.get"] = "/v2/sampling", ["bridge.status"] = "/v2/bridge/status",
      ["gateway.snapshot"] = "/v2/gateway" };
    public static JsonElement Arguments(string op, JsonElement args)
    {
        if (!Operations.Contains(op)) throw new InvalidDataException("Unsupported node operation.");
        if (args.ValueKind is JsonValueKind.Null or JsonValueKind.Undefined)
            args = JsonSerializer.SerializeToElement(new { });
        if (args.ValueKind != JsonValueKind.Object) throw new InvalidDataException("Invalid node arguments.");
        if (op.StartsWith("module.", StringComparison.Ordinal)) return ModuleArguments(op, args);
        if (op.StartsWith("plugin.") || op.StartsWith("rules.") || op == "storage.get" || op == "bridge.configure")
            return PluginArguments(op, args);
        string[] allowed = op switch {
            "data.read" => new[] { "sensorId", "signalId", "mode" },
            "sampling.get" => new[] { "sensorId" },
            "sampling.set" => new[] { "sensorId", "enabled", "intervalMs" },
            "cache.read" => new[] { "sensorId", "signalId", "limit", "afterSequence" },
            _ => Array.Empty<string>() };
        var seen = new HashSet<string>();
        foreach (var p in args.EnumerateObject())
        {
            if (!seen.Add(p.Name) || !allowed.Contains(p.Name)) throw new InvalidDataException("Unknown or repeated argument.");
            bool valid = p.Name switch {
                "sensorId" => p.Value.ValueKind == JsonValueKind.String && ValidId(p.Value.GetString()),
                "signalId" => p.Value.ValueKind == JsonValueKind.String && ValidId(p.Value.GetString()) && p.Value.GetString()!.Length <= 64,
                "mode" => p.Value.ValueKind == JsonValueKind.String && p.Value.GetString() is "fresh" or "latest",
                "enabled" => p.Value.ValueKind is JsonValueKind.True or JsonValueKind.False,
                "intervalMs" => p.Value.TryGetInt32(out var period) && period is >= 200 and <= 86400000,
                "limit" => p.Value.TryGetInt32(out var limit) && limit is >= 1 and <= 64,
                "afterSequence" => p.Value.TryGetInt64(out var after) && after >= -1,
                _ => false };
            if (!valid) throw new InvalidDataException("Invalid node argument.");
        }
        if (op == "sampling.set" && seen.Count != 3) throw new InvalidDataException("Missing sampling configuration.");
        return args;
    }

    // The package selects a trusted firmware driver. A file, script, pin number
    // or raw I2C transaction is never a valid installation argument.
    private static JsonElement ModuleArguments(string op, JsonElement args)
    {
        static string? Text(JsonElement obj, string key) =>
            obj.TryGetProperty(key, out var value) && value.ValueKind == JsonValueKind.String ? value.GetString() : null;
        static bool ModuleId(string? s) => s is { Length: >= 1 and <= 32 } && s[0] is >= 'a' and <= 'z'
            && s.All(c => c is >= 'a' and <= 'z' or >= '0' and <= '9' or '-');
        var count = args.EnumerateObject().Count();
        if (op is ("module.list" or "module.scan") && count == 0) return args;
        if (op is ("module.test" or "module.remove") && count == 1 && ModuleId(Text(args, "sensorId"))) return args;
        if (op != "module.install" || count != 1 || !args.TryGetProperty("module", out var m) ||
            m.ValueKind != JsonValueKind.Object || System.Text.Encoding.UTF8.GetByteCount(m.GetRawText()) > 512 ||
            m.EnumerateObject().Count() != 5 || Text(m, "protocol") != "fcs-module/1" || !ModuleId(Text(m, "id")))
            throw new InvalidDataException("Invalid module arguments.");
        var driver = Text(m, "driver");
        var port = Text(m, "port");
        if (Text(m, "id") == "ambient-01" && driver != "bh1750")
            throw new InvalidDataException("Reserved ambient light identity.");
        // All five distinct properties are required. The exact count rules out
        // duplicate names and unrecognized extension fields.
        if (driver is ("bh1750" or "sht40") && port == "i2c0" && m.TryGetProperty("address", out var address)
            && address.ValueKind == JsonValueKind.Number && address.TryGetInt32(out var n)
            && (driver == "bh1750" ? n is 35 or 92 : n == 68)) return args;
        if (driver is ("contact" or "pir") && port is ("d1" or "d2") && m.TryGetProperty("activeLow", out var low)
            && low.ValueKind is JsonValueKind.True or JsonValueKind.False) return args;
        throw new InvalidDataException("Unknown hardware module or port.");
    }
    private static JsonElement PluginArguments(string op, JsonElement args)
    {
        string[] fields = op switch {
            "plugin.begin" => new[] { "id", "size", "sha256" },
            "plugin.chunk" => new[] { "token", "offset", "hex" },
            "plugin.commit" or "plugin.abort" => new[] { "token" },
            "plugin.configure" => new[] { "id", "enabled", "settings" },
            "plugin.remove" or "plugin.rollback" => new[] { "id" },
            "plugin.run" => new[] { "id", "arguments" },
            "bridge.configure" => new[] { "configuration" },
            "rules.set" => new[] { "rules" }, _ => Array.Empty<string>() };
        var seen = new HashSet<string>();
        foreach (var p in args.EnumerateObject())
        {
            if (!fields.Contains(p.Name) || !seen.Add(p.Name)) throw new InvalidDataException("Unknown or duplicate plugin argument.");
            var valid = p.Name switch {
                "id" => p.Value.ValueKind == JsonValueKind.String && p.Value.GetString() is { Length: > 0 and <= 48 } id && id.All(c => c is >= 'a' and <= 'z' or >= '0' and <= '9' or '-' or '_'),
                "token" => Hex(p.Value, 32, 32), "sha256" => Hex(p.Value, 64, 64), "hex" => Hex(p.Value, 2, 1024),
                "size" => p.Value.ValueKind == JsonValueKind.Number && p.Value.TryGetInt32(out var size) && size is > 0 and <= 12288,
                "offset" => p.Value.ValueKind == JsonValueKind.Number && p.Value.TryGetInt32(out var offset) && offset is >= 0 and <= 12288,
                "enabled" => p.Value.ValueKind is JsonValueKind.True or JsonValueKind.False,
                "configuration" => p.Value.ValueKind == JsonValueKind.Object && p.Value.GetRawText().Length <= 1700,
                "settings" or "arguments" => p.Value.ValueKind == JsonValueKind.Object && p.Value.GetRawText().Length <= 1024,
                "rules" => p.Value.ValueKind == JsonValueKind.Array && p.Value.GetArrayLength() <= 8,
                _ => false };
            if (!valid) throw new InvalidDataException("Invalid plugin argument.");
        }
        if (seen.Count != fields.Length || System.Text.Encoding.UTF8.GetByteCount(JsonSerializer.Serialize(args)) > 1800)
            throw new InvalidDataException("Missing or oversized plugin arguments.");
        return args;
    }
    private static bool Hex(JsonElement value, int min, int max) => value.ValueKind == JsonValueKind.String &&
        value.GetString() is { } s && s.Length >= min && s.Length <= max && s.Length % 2 == 0 && s.All(c => c is >= '0' and <= '9' or >= 'a' and <= 'f');
    public static JsonElement Validate(JsonElement frame, string id)
    {
        if (frame.GetProperty("protocol").GetString() != "fcs-node/2" ||
            frame.GetProperty("deviceId").GetString() != id ||
            frame.GetProperty("ok").ValueKind is not (JsonValueKind.True or JsonValueKind.False))
            throw new InvalidDataException("Unexpected node identity or envelope.");
        return frame;
    }
    public static void Require(JsonElement catalog, string operation, string transport)
    {
        if (operation.StartsWith("module.", StringComparison.Ordinal) && transport != "usb")
            throw new InvalidDataException("Module management requires USB.");
        if (!catalog.GetProperty("ok").GetBoolean() || !catalog.GetProperty("operations").EnumerateArray().Any(item =>
            item.GetProperty("id").GetString() == operation && item.GetProperty("state").GetString() == "available" &&
            item.GetProperty("access").GetString() == (IsWrite(operation) ? "write" : "read") &&
            item.GetProperty("transports").EnumerateArray().Any(t => t.GetString() == transport)))
            throw new InvalidDataException("Node operation unavailable on this transport.");
    }
}
