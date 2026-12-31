using System.Net.Http;
using System.Text.Json;

internal sealed record GatewayCommandResult(object Payload, bool Shutdown = false);

// A small typed IPC control plane. No arbitrary serial command, LAN URL or executable
// can be supplied by the caller. Generic network actions have separate per-node grants.
internal static class FcsGatewayCommands
{
    private const string Protocol = "fcs-gateway/1";
    private static string Field(JsonElement root, string name, string fallback = "")
    {
        if (!root.TryGetProperty(name, out var p) ||
            p.ValueKind is JsonValueKind.Null or JsonValueKind.Undefined) return fallback;
        if (p.ValueKind != JsonValueKind.String) throw new InvalidDataException("Invalid " + name);
        var value = p.GetString() ?? fallback;
        if (value.Length > 120) throw new InvalidDataException("Field too long.");
        return value;
    }
    private static async Task<(UsbReading Sample, string Transport)> ReadSampleAsync(
        string deviceId, string port, GatewayRegistry registry, FcsUsb usb, CancellationToken cancel)
    {
        if (!GatewayRegistry.ValidId(deviceId)) throw new InvalidDataException("Invalid device identity.");
        // Prefer LAN once USB is no longer recently seen, avoiding stale COM probes.
        if (registry.HasLan(deviceId) && !registry.HasRecentUsb(deviceId))
        {
            try { return (await registry.ReadPublicAsync(deviceId, cancel), "lan"); }
            catch (InvalidDataException) when (FcsAccess.Protected(deviceId)) { throw; }
            catch (Exception ex) when (ex is IOException or HttpRequestException or
                InvalidDataException or TaskCanceledException) { }
        }
        try
        {
            var sample = await usb.ReadAsync(port, deviceId, cancel);
            registry.ReportUsbSample(sample, sample.Port ?? port);
            return (sample, "usb");
        }
        catch (Exception ex) when (ex is IOException or TimeoutException or
            UnauthorizedAccessException or InvalidDataException)
        {
            return (await registry.ReadPublicAsync(deviceId, cancel), "lan");
        }
    }

    private static async Task<FcsDeviceCapabilities> CapabilitiesAsync(
        string deviceId, string port, GatewayRegistry registry, FcsUsb usb, CancellationToken cancel)
    {
        if (!GatewayRegistry.ValidId(deviceId)) throw new InvalidDataException("Invalid device identity.");
        try { return await registry.ReadCapabilitiesAsync(deviceId, cancel); }
        catch (InvalidDataException) when (FcsAccess.Protected(deviceId)) { throw; }
        catch (Exception ex) when (ex is IOException or HttpRequestException or
            InvalidDataException or TaskCanceledException)
        {
            return await usb.CapabilitiesAsync(port, deviceId, cancel);
        }
    }

    private static object SafeStatus(JsonElement frame, string expected)
    {
        string? Str(string key) => frame.TryGetProperty(key, out var value) &&
            value.ValueKind == JsonValueKind.String ? value.GetString() : null;
        bool? Flag(string key) => frame.TryGetProperty(key, out var value) &&
            value.ValueKind is JsonValueKind.True or JsonValueKind.False ? value.GetBoolean() : null;
        if (Str("sourceId") != expected) throw new InvalidDataException("Unexpected USB identity.");
        // Never disclose bindingKey, setupPassword, networks, credentials or raw
        // management payloads through generic/AI read-only endpoints.
        return new { deviceId = expected, state = Str("state"), ip = Str("ip"),
            apActive = Flag("apActive"), bleEnabled = Flag("bleEnabled"),
            bleSupported = Flag("bleSupported") };
    }
    public static async Task<GatewayCommandResult> RunAsync(string json, GatewayRegistry registry, FcsUsb usb, CancellationToken cancel)
    {
        try
        {
            using var document = JsonDocument.Parse(json, new JsonDocumentOptions { MaxDepth = 8 });
            var root = document.RootElement;
            if (root.ValueKind != JsonValueKind.Object || root.EnumerateObject().GroupBy(p => p.Name).Any(g => g.Count() > 1))
                throw new InvalidDataException("Invalid request.");
            var op = Field(root, "operation");
            var port = Field(root, "port", "AUTO");
            var identity = Field(root, "deviceId");
            var expected = FcsPin.Parse(root, op, identity);
            var arguments = root.TryGetProperty("arguments", out var args) ? args : default;
            if (FcsAdapters.IsExternal(identity) && op is not ("node.request" or "network.controls" or "network.invoke"))
                throw new InvalidDataException("Unsupported external resource operation.");
            if (FcsRecovery.Busy && op is not ("recovery.status" or "list" or "status" or "scripts.list" or "manager.capabilities" or "gateway.snapshot"))
                return new(new { protocol = Protocol, error = "maintenance" });
            switch (op)
            {
                case "recovery.ports":
                    return new(new { protocol = Protocol, ports = System.IO.Ports.SerialPort.GetPortNames().Order().ToArray() });
                case "recovery.inspect":
                    return new(new { protocol = Protocol, identity = await FcsRecovery.InspectAsync(port, usb, cancel) });
                case "recovery.start":
                    return new(new { protocol = Protocol, recovery = FcsRecovery.Start(port, arguments, usb) });
                case "recovery.status":
                    return new(new { protocol = Protocol, recovery = FcsRecovery.Status });
                case "manager.capabilities":
                    return new(FcsManagement.Capabilities(usb: true, configureNodes: false));
                case "gateway.snapshot":
                    return new(registry.Tree.Snapshot(registry.AllDevices(), registry.Subscriptions));
                case "gateway.label":
                    return new(registry.Tree.SetLabel(arguments, registry.AllDevices()));
                case "gateway.controlOrder":
                    return new(registry.Tree.SetControlOrder(arguments));
                case "scripts.list":
                    return new(FcsManagement.Scripts(FcsScripts.DirectoryPath));
                case "adapters.status":
                    return new(registry.Adapters.Status());
                case "network.controls":
                    return new(registry.Adapters.Network.Controls(identity));
                case "network.invoke":
                    return new(await registry.Adapters.Network.InvokeAsync(identity, arguments, cancel));
                case "subscriptions.read":
                    return new(await (registry.Subscriptions ?? throw new IOException("Subscriptions unavailable.")).ReadAsync(arguments, cancel));
                case "node.request":
                {
                    var command = Field(root, "command");
                    arguments = FcsNode.Arguments(command, arguments);
                    // A commissioning operation must not silently switch from the
                    // selected USB board to a LAN endpoint with the same identity.
                    var transport = Field(root, "transport");
                    if (transport is not ("" or "usb" or "lan") ||
                        (transport != "" && FcsAdapters.IsExternal(identity)))
                        throw new InvalidDataException("Unsupported node transport.");
                    if (FcsAdapters.IsExternal(identity)) return new(registry.Adapters.Node(identity, command, arguments));
                    if (!GatewayRegistry.ValidId(identity)) throw new InvalidDataException("Invalid device identity.");
                    JsonElement frame;
                    string via;
                    var autoLan = transport == "" && FcsNode.Routes.ContainsKey(command) && registry.HasLan(identity);
                    if (transport == "lan" || (autoLan && !registry.HasRecentUsb(identity)))
                    { frame = await registry.ReadNodeAsync(identity, command, arguments, cancel, expected); via = "lan"; }
                    else
                    {
                        try
                        {
                            var reply = await usb.NodeAsync(port, identity, command, arguments, cancel, expected);
                            frame = reply.Frame; via = "usb";
                            registry.ReportUsb(new[] { new UsbDevice(reply.Port, identity) });
                        }
                        catch (Exception ex) when (autoLan &&
                            ex is IOException or TimeoutException or UnauthorizedAccessException)
                        { frame = await registry.ReadNodeAsync(identity, command, arguments, cancel, expected); via = "lan"; }
                    }
                    return new(new { protocol = Protocol, result = frame, transport = via });
                }
                case "list":
                    return new(new { protocol = Protocol, devices = registry.AllDevices() });
                case "discover":
                    await registry.DiscoverAsync(cancel);
                    return new(new { protocol = Protocol, devices = registry.AllDevices() });
                case "status":
                    return new(new { protocol = Protocol, running = true, devices = registry.AllDevices().Length });
                case "capabilities":
                    return new(new { protocol = Protocol, deviceModel = "Device/Sensor/Signal/Endpoint",
                        transports = new[] { "usb", "lan" },
                        usbOperations = new[] { "discover", "read", "manage" },
                        lanOperations = new[] { "discover", "read.public" },
                        signalOperations = new[] { "device.capabilities", "signal.read" },
                        mcp = "stdio", cloudSync = "not-implemented",
                        pluginRuntime = "usb-micropython-v1", gatewayScriptRuntime = "fcs-python-subset/1", deviceCodeInstall = "usb-only",
                        wirelessRules = "planned" });
                case "cloud.capabilities":
                    return new(new { protocol = Protocol, supported = true, defaultEnabled = false,
                        mode = "explicit-https-script-targets", schema = "fcs-cloud-envelope/1",
                        message = "HTTPS export requires an explicitly enabled local script and configured target; no hosted cloud account service is provided." });
                case "device.capabilities":
                    return new(new { protocol = Protocol, device = await CapabilitiesAsync(identity, port, registry, usb, cancel) });
                case "device.status":
                {
                    var managed = await usb.ManageAsync(port, identity, "status", default, cancel);
                    registry.ReportUsb(new[] { new UsbDevice(managed.Port, identity) });
                    return new(new { protocol = Protocol, device = SafeStatus(managed.Frame, identity) });
                }
                case "signal.read":
                {
                    var sensor = Field(root, "sensorId");
                    var signal = Field(root, "signalId");
                    var model = await CapabilitiesAsync(identity, port, registry, usb, cancel);
                    if (!FcsSignalCatalog.Supports(model, sensor, signal))
                        return new(new { protocol = Protocol, error = "unknown_signal" });
                    if (model.NodeV2)
                    {
                        var filter = JsonSerializer.SerializeToElement(new { sensorId = sensor, signalId = signal, mode = "fresh" });
                        var transport = model.Endpoints.Single();
                        JsonElement frame;
                        if (transport == "lan") frame = await registry.ReadNodeAsync(identity, "data.read", filter, cancel);
                        else
                        {
                            var reply = await usb.NodeAsync(port, identity, "data.read", filter, cancel);
                            frame = reply.Frame;
                            registry.ReportUsb(new[] { new UsbDevice(reply.Port, identity) });
                        }
                        var row = FcsSignalCatalog.SignalValue(frame, model, sensor, signal);
                        var observed = FcsSubscriptions.ObservationTime(row, row.GetProperty("sequence").GetInt64(),
                            row.GetProperty("uptimeMs").GetInt64(), DateTimeOffset.UtcNow, 0);
                        return new(new { protocol = Protocol, deviceId = identity, sensorId = sensor,
                            signalId = signal, unit = row.GetProperty("unit"), value = row.GetProperty("value"),
                            timestamp = DateTimeOffset.FromUnixTimeMilliseconds(observed.ObservedAtMs), transport });
                    }
                    if (!FcsSignalCatalog.LegacyLight(sensor, signal))
                        return new(new { protocol = Protocol, error = "signal_read_not_implemented" });
                    var (reading, via) = await ReadSampleAsync(identity, port, registry, usb, cancel);
                    return new(new { protocol = Protocol, deviceId = identity, sensorId = sensor,
                        signalId = signal, unit = "lx", value = reading.Lux,
                        timestamp = reading.Timestamp, transport = via });
                }
                case "access.import":
                case "access.mobile":
                {
                    if (root.EnumerateObject().Any(p => p.Name is not ("operation" or "deviceId" or "arguments")))
                        throw new InvalidDataException("Invalid local grant request.");
                    return new(new { protocol = Protocol, pairing = await registry.PairLanAsync(identity, op, arguments, cancel) });
                }
                case "usb.probe":
                case "usb.clear":
                case "usb.claim":
                case "usb.mobile":
                case "usb.discovery":
                case "usb.gateway":
                {
                    if (root.EnumerateObject().Any(p => p.Name is not ("operation" or "deviceId" or "port" or "arguments")))
                        throw new InvalidDataException("Invalid pairing request.");
                    var pairing = await usb.PairAsync(port, identity, op, arguments, cancel);
                    return new(new { protocol = Protocol, pairing });
                }
                case "usb.discover":
                {
                    var items = await usb.DiscoverAsync(port, cancel);
                    registry.ReportUsb(items);
                    return new(new { protocol = Protocol, usbDevices = items, devices = registry.Snapshot() });
                }
                case "usb.manage":
                {
                    var managed = await usb.ManageAsync(port, identity, Field(root, "command"), arguments, cancel);
                    // AUTO is a selection rule, never the physical COM port.
                    registry.ReportUsb(new[] { new UsbDevice(managed.Port, identity) });
                    return new(new { protocol = Protocol, result = managed.Frame });
                }
                case "usb.read":
                {
                    var result = await usb.ReadAsync(port, identity, cancel);
                    registry.ReportUsbSample(result, result.Port ?? port);
                    return new(new { protocol = Protocol, sample = result, transport = "usb" });
                }
                case "sample.read":
                {
                    var (reading, via) = await ReadSampleAsync(identity, port, registry, usb, cancel);
                    return new(new { protocol = Protocol, sample = reading, transport = via });
                }
                case "shutdown":
                    return new(new { protocol = Protocol, running = false }, true);
                default:
                    return new(new { protocol = Protocol, error = "unsupported" });
            }
        }
        catch (OperationCanceledException)
        { return new(new { protocol = Protocol, error = "timeout" }); }
        catch (Exception ex) when (ex is InvalidDataException or IOException or TimeoutException or UnauthorizedAccessException
             or JsonException or InvalidOperationException or KeyNotFoundException or HttpRequestException)
        { return new(new { protocol = Protocol, error = "device_unavailable" }); }
    }
}
