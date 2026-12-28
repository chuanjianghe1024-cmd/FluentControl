using System.Text.Json;

internal sealed record FcsSignalDescriptor(string Id, string Unit, double? Minimum = null,
    double? Maximum = null, int? MinIntervalMs = null);
internal sealed record FcsSensorDescriptor(string Id, string Kind, FcsSignalDescriptor[] Signals);
internal sealed record FcsDeviceCapabilities(string DeviceId, string Model, FcsSensorDescriptor[] Sensors,
    string[] Endpoints, string Source)
{
    [System.Text.Json.Serialization.JsonIgnore]
    public bool NodeV2 { get; init; }
}

internal static class FcsSignalCatalog
{
    private static string Id(JsonElement value, string key) =>
        value.TryGetProperty(key, out var property) && property.ValueKind == JsonValueKind.String &&
        FcsNode.ValidId(property.GetString()) ? property.GetString()! :
        throw new InvalidDataException("Invalid sensor or signal identifier.");

    private static string Text(JsonElement value, string key, int max = 64)
    {
        if (!value.TryGetProperty(key, out var property) || property.ValueKind != JsonValueKind.String)
            throw new InvalidDataException("Missing capability property.");
        var text = property.GetString() ?? "";
        if (text.Length is < 1 or > 64 || text.Length > max || text.Any(char.IsControl))
            throw new InvalidDataException("Invalid capability property.");
        return text;
    }

    private static double? OptionalDouble(JsonElement value, string key)
    {
        if (!value.TryGetProperty(key, out var item)) return null;
        if (item.ValueKind != JsonValueKind.Number || !item.TryGetDouble(out var number) || !double.IsFinite(number))
            throw new InvalidDataException("Invalid capability number.");
        return number;
    }

    private static FcsSignalDescriptor Signal(JsonElement signal)
    {
        if (signal.ValueKind != JsonValueKind.Object) throw new InvalidDataException("Invalid signal descriptor.");
        var id = Id(signal, "id");
        var unit = Text(signal, "unit", 24);
        var minimum = OptionalDouble(signal, "minimum");
        var maximum = OptionalDouble(signal, "maximum");
        if (minimum.HasValue && maximum.HasValue && minimum > maximum)
            throw new InvalidDataException("Invalid signal range.");
        int? interval = null;
        if (signal.TryGetProperty("minIntervalMs", out var item))
        {
            if (!item.TryGetInt32(out int delay) || delay is < 0 or > 86400000)
                throw new InvalidDataException("Invalid signal interval.");
            interval = delay;
        }
        return new(id, unit, minimum, maximum, interval);
    }

    public static FcsDeviceCapabilities ParseLan(JsonElement frame, string expected)
    {
        if (frame.ValueKind != JsonValueKind.Object || Text(frame, "protocol") != "fc-device/1" ||
            Id(frame, "sourceId") != expected ||
            !frame.TryGetProperty("device", out var device) || Id(device, "id") != expected)
            throw new InvalidDataException("Invalid device capabilities.");
        var node = frame.TryGetProperty("nodeProtocol", out var protocol) && protocol.GetString() == "fcs-node/2";
        return new(expected, Text(device, "model"), Sensors(frame, node), new[] { "lan" }, "lan-capabilities") { NodeV2 = node };
    }

    public static FcsDeviceCapabilities ParseUsbNode(JsonElement info, JsonElement inventory, string expected)
    {
        if (!FcsNode.Validate(info, expected).GetProperty("ok").GetBoolean() ||
            !FcsNode.Validate(inventory, expected).GetProperty("ok").GetBoolean() ||
            !info.TryGetProperty("device", out var device) || Id(device, "id") != expected)
            throw new InvalidDataException("Invalid USB node capabilities.");
        return new(expected, Text(device, "model"), Sensors(inventory, true), new[] { "usb" }, "usb-node") { NodeV2 = true };
    }

    private static FcsSensorDescriptor[] Sensors(JsonElement frame, bool allowEmpty)
    {
        if (!frame.TryGetProperty("sensors", out var sensors) || sensors.ValueKind != JsonValueKind.Array ||
            sensors.GetArrayLength() > 16 || (!allowEmpty && sensors.GetArrayLength() == 0))
            throw new InvalidDataException("Invalid sensor list.");
        var found = new List<FcsSensorDescriptor>();
        foreach (var sensor in sensors.EnumerateArray())
        {
            var id = Id(sensor, "id");
            var kind = Text(sensor, "kind");
            if (!sensor.TryGetProperty("signals", out var signals) || signals.ValueKind != JsonValueKind.Array ||
                signals.GetArrayLength() is < 1 or > 16)
                throw new InvalidDataException("Invalid device signals.");
            var parsed = signals.EnumerateArray().Select(Signal).ToArray();
            if (parsed.Select(s => s.Id).Distinct(StringComparer.Ordinal).Count() != parsed.Length ||
                found.Any(s => s.Id == id))
                throw new InvalidDataException("Duplicate sensor or signal.");
            found.Add(new(id, kind, parsed));
        }
        return found.ToArray();
    }

    // Only legacy nodes without sensors.list need the flat PING adapter.
    public static FcsDeviceCapabilities ParseUsb(JsonElement frame, string expected)
    {
        if (frame.ValueKind != JsonValueKind.Object || Text(frame, "protocol") != "fc-light-usb/1" ||
            Id(frame, "sourceId") != expected || !frame.TryGetProperty("signals", out var signals) ||
            signals.ValueKind != JsonValueKind.Array || signals.GetArrayLength() is < 1 or > 16)
            throw new InvalidDataException("USB firmware does not declare signals.");
        var parsed = signals.EnumerateArray().Select(Signal).ToArray();
        if (parsed.Select(s => s.Id).Distinct(StringComparer.Ordinal).Count() != parsed.Length)
            throw new InvalidDataException("Duplicate USB signals.");
        return new(expected, "usb-legacy", new[] {
            new FcsSensorDescriptor("ambient-01", "usb-legacy", parsed)
        }, new[] { "usb" }, "usb-hello-adapter");
    }

    public static bool Supports(FcsDeviceCapabilities catalog, string sensorId, string signalId) =>
        catalog.Sensors.Any(s => s.Id == sensorId && s.Signals.Any(x => x.Id == signalId));

    // READ and /v1/sample carry no sensorId. They cannot identify a second BH1750.
    public static bool LegacyLight(string sensorId, string signalId) =>
        sensorId == "ambient-01" && signalId == "illuminance";

    public static JsonElement SignalValue(JsonElement frame, FcsDeviceCapabilities catalog, string sensorId, string signalId)
    {
        if (!FcsNode.Validate(frame, catalog.DeviceId).GetProperty("ok").GetBoolean())
            throw new InvalidDataException("Node read failed.");
        var descriptor = catalog.Sensors.Single(s => s.Id == sensorId).Signals.Single(s => s.Id == signalId);
        var row = frame.GetProperty("data").EnumerateArray().Single();
        if (Id(row, "sensorId") != sensorId || Id(row, "signalId") != signalId ||
            !row.GetProperty("valid").GetBoolean() || !row.GetProperty("fresh").GetBoolean() ||
            Text(row, "unit", 24) != descriptor.Unit)
            throw new InvalidDataException("Unexpected signal sample.");
        var value = row.GetProperty("value");
        var valid = Text(row, "valueType") switch
        {
            "number" => value.ValueKind == JsonValueKind.Number && value.TryGetDouble(out var n) && double.IsFinite(n),
            "integer" => value.ValueKind == JsonValueKind.Number && value.TryGetInt64(out _),
            "boolean" => value.ValueKind is JsonValueKind.True or JsonValueKind.False,
            "string" => value.ValueKind == JsonValueKind.String && value.GetString()!.Length <= 1024,
            _ => false
        };
        if (!valid || signalId == "illuminance" && (descriptor.Unit != "lx" ||
            value.ValueKind != JsonValueKind.Number || value.GetDouble() is < 0 or > 200000))
            throw new InvalidDataException("Invalid signal value.");
        return row;
    }
}
