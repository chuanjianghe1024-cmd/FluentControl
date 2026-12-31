using System.Collections.Concurrent;
using System.IO.Pipes;
using System.Net;
using System.Net.Http;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;

if (args.Length == 0 || args.Length == 1 && args[0] is "--manage" or "--manage-headless")
{
    await FcsManager.RunAsync(args.Length == 0 || args[0] == "--manage"); return;
}
if (args.Length > 0 && args[0].StartsWith("--script-", StringComparison.Ordinal))
{
    try { await FcsScripts.CliAsync(args); } catch (Exception ex) { Console.Error.WriteLine(ex.Message); Environment.ExitCode = 1; }
    return;
}
if (args.Length > 0 && args[0] is "--plugin-install" or "--node")
{
    try { if (!await FcsPluginCli.RunAsync(args)) throw new InvalidDataException("Usage: --plugin-install DEVICE PACKAGE | --node DEVICE OPERATION [ARGUMENTS.json]"); }
    catch (Exception ex) { Console.Error.WriteLine(ex.Message); Environment.ExitCode = 1; }
    return;
}
const string PipeName = "FluentControl.FcsGateway.v1";
const string Version = "fcs-gateway/1";
if (args.Length == 1 && args[0] == "--self-test")
{
    FcsRecoveryChecks.Run();
    GatewayChecks.Run();
    return;
}
if (args.Length == 1 && args[0] == "--mcp")
{
    await FcsMcp.RunAsync();
    return;
}
if (args.Length == 1 && args[0] == "--stop")
{
    // Explicit same-user shutdown for upgrades and standalone deployments.
    try
    {
        using var pipe = new NamedPipeClientStream(".", PipeName, PipeDirection.InOut,
            PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly);
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(3));
        await pipe.ConnectAsync(1500, timeout.Token);
        using var writer = new StreamWriter(pipe, new UTF8Encoding(false), 4096, leaveOpen: true) { AutoFlush = true };
        await writer.WriteLineAsync("{\"operation\":\"shutdown\"}");
    }
    catch (Exception ex) when (ex is IOException or TimeoutException or OperationCanceledException) { }
    return;
}
if (args.Length > 1 || args.Length == 1 && args[0] != "--serve")
{
    Console.Error.WriteLine("Usage: FluentControl.FcsGateway.exe [--serve|--self-test|--stop|--mcp]");
    return;
}
// One gateway per logged-in Windows user, regardless of whether FC is open.
using var instance = new Mutex(true, @"Local\FluentControl.FcsGateway", out bool first);
if (!first) return;
using var lifetime = new CancellationTokenSource();
Console.CancelKeyPress += (_, e) => { e.Cancel = true; lifetime.Cancel(); };
using var service = new GatewayRegistry();
using var usb = new FcsUsb();
_ = Task.Run(() => service.RunDiscoveryLoopAsync(lifetime.Token));
var adapterTask = service.Adapters.RunAsync(lifetime.Token);
var networkTask = service.Adapters.Listener.RunAsync(lifetime.Token);
_ = networkTask.ContinueWith(_ => lifetime.Cancel(), CancellationToken.None,
    TaskContinuationOptions.OnlyOnFaulted, TaskScheduler.Default);
_ = adapterTask.ContinueWith(_ => lifetime.Cancel(), CancellationToken.None,
    TaskContinuationOptions.OnlyOnFaulted, TaskScheduler.Default);
service.Subscriptions = new(async (id, cancel) =>
{
    var request = JsonSerializer.Serialize(new { operation = "node.request", deviceId = id,
        command = "data.read", arguments = new { mode = "fresh" } });
    return JsonSerializer.SerializeToElement((await FcsGatewayCommands.RunAsync(request, service, usb, cancel)).Payload);
}, service.CurrentScope);
service.Adapters.Changed += service.Subscriptions.Notify;
var subscriptionTask = service.Subscriptions.RunAsync(lifetime.Token);
_ = subscriptionTask.ContinueWith(_ => lifetime.Cancel(), CancellationToken.None,
    TaskContinuationOptions.OnlyOnFaulted, TaskScheduler.Default);
_ = new FcsScriptLoop(FcsScripts.DirectoryPath, service.Subscriptions.ScriptFrameAsync).RunAsync(lifetime.Token);
// The gateway owns USB discovery even when the FC UI is closed. Re-probe on
// port changes or every 30 seconds (for devices busy during the first attempt).
_ = Task.Run(() => GatewayUsbDiscovery.RunAsync(usb, service, lifetime.Token));
using var pipeSlots = new SemaphoreSlim(48);
using var subscriptionSlots = new SemaphoreSlim(32);
using var networkSlots = new SemaphoreSlim(8);
using var commandSlot = new SemaphoreSlim(1); // Preserve serialization of existing management requests.
var clients = new List<Task>();
async Task Serve(NamedPipeServerStream pipe)
{
    using (pipe)
    {
        try
        {
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(lifetime.Token);
            timeout.CancelAfter(TimeSpan.FromSeconds(35));
            using var reader = new StreamReader(pipe, Encoding.UTF8, false, 4096, leaveOpen: true);
            using var writer = new StreamWriter(pipe, new UTF8Encoding(false), 4096, leaveOpen: true) { AutoFlush = true };
            // Bound input while reading, including clients that never send a newline.
            var input = new StringBuilder(); var character = new char[1];
            while (await reader.ReadAsync(character.AsMemory(), timeout.Token) != 0 && character[0] != '\n')
            { if (input.Length >= 16384) return; input.Append(character[0]); }
            var line = input.ToString();
            if (line.Length == 0) return;
            using var document = JsonDocument.Parse(line);
            var op = document.RootElement.TryGetProperty("operation", out var operation) &&
                operation.ValueKind == JsonValueKind.String ? operation.GetString() : null;
            // Never queue a physical action behind a slow request. Per-device exclusion lives in InvokeAsync.
            var limiter = op switch {
                "subscriptions.read" => subscriptionSlots,
                "network.invoke" => networkSlots,
                _ => commandSlot
            };
            if (limiter == commandSlot) await limiter.WaitAsync(timeout.Token);
            else if (!limiter.Wait(0))
            { await writer.WriteLineAsync("{\"protocol\":\"fcs-gateway/1\",\"error\":\"busy\"}"); return; }
            try
            {
                var response = await FcsGatewayCommands.RunAsync(line, service, usb, timeout.Token);
                await writer.WriteLineAsync(JsonSerializer.Serialize(response.Payload,
                    new JsonSerializerOptions { PropertyNamingPolicy = JsonNamingPolicy.CamelCase }));
                if (response.Shutdown) lifetime.Cancel();
            }
            finally { limiter.Release(); }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or OperationCanceledException or SocketException or JsonException or InvalidOperationException)
        { /* A disconnected/malformed reader must not stop other subscribers. */ }
        finally { pipeSlots.Release(); }
    }
}
try
{
    while (!lifetime.IsCancellationRequested)
    {
        await pipeSlots.WaitAsync(lifetime.Token);
        NamedPipeServerStream? pipe = null;
        try
        {
            pipe = new NamedPipeServerStream(PipeName, PipeDirection.InOut, 49, PipeTransmissionMode.Byte,
                PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly);
            await pipe.WaitForConnectionAsync(lifetime.Token);
            clients.RemoveAll(t => t.IsCompleted);
            clients.Add(Serve(pipe)); pipe = null;
        }
        catch { pipe?.Dispose(); pipeSlots.Release(); throw; }
    }
}
catch (OperationCanceledException) when (lifetime.IsCancellationRequested) { }
finally { lifetime.Cancel(); await Task.WhenAll(clients); }
await Task.WhenAll(adapterTask, networkTask, subscriptionTask);

internal sealed record GatewayDevice(string DeviceId, string Ip, string Status,
    double? Lux, DateTimeOffset? LastSampleUtc, DateTimeOffset LastSeenUtc,
    string? UsbPort = null, string? Transport = null,
    string? OwnershipId = null, string? ReaderId = null, bool StorageAllowed = true);

internal sealed class GatewayRegistry(string? directory = null) : IDisposable
{
    private readonly string accessDirectory = directory ?? FcsAdapters.WindowsDirectory;
    public FcsScope? CurrentScope(string id) => FcsAccess.Current(accessDirectory, id);
    public FcsAdapters Adapters { get; } = new(directory ?? FcsAdapters.WindowsDirectory);
    public FcsGatewayTree Tree { get; } = new(directory ?? FcsAdapters.WindowsDirectory, "windows");
    public object[] AllDevices() => Snapshot().Where(d => !FcsAdapters.IsExternal(d.DeviceId)).Cast<object>()
        .Concat(Adapters.Snapshot()).ToArray();
    public FcsSubscriptions? Subscriptions { get; set; }
    private sealed class Entry
    {
        public string Id = "", Ip = "", UsbPort = "", Transport = "";
        public DateTimeOffset Seen, UsbSeen, LanVerified, SampleAt;
        public double? Lux;
    }
    private readonly ConcurrentDictionary<string, Entry> devices = new(StringComparer.Ordinal);
    private readonly SemaphoreSlim discovery = new(1, 1);
    private readonly HttpClient client = new(new HttpClientHandler { AllowAutoRedirect = false, UseCookies = false, UseProxy = false })
    { Timeout = TimeSpan.FromSeconds(2) };
    public static bool IsLocalAddress(IPAddress ip)
    {
        if (ip.AddressFamily != AddressFamily.InterNetwork) return false;
        var a = ip.GetAddressBytes();
        return a[0] == 10 || a[0] == 172 && a[1] >= 16 && a[1] <= 31 ||
               a[0] == 192 && a[1] == 168;
    }
    public static bool ValidId(string? id) => id is { Length: > 0 and <= 100 } && !FcsAdapters.IsExternal(id) &&
        id.All(c => char.IsAsciiLetterOrDigit(c) || c is '-' or '_');
    public static bool TryLight(JsonElement frame, string identity, out double lux)
    {
        lux = 0;
        try
        {
            if (frame.GetProperty("protocol").GetString() != "fc-device/1" ||
                frame.GetProperty("sourceId").GetString() != identity ||
                frame.GetProperty("signal").GetString() != "illuminance" ||
                frame.GetProperty("unit").GetString() != "lx" ||
                !frame.GetProperty("valid").GetBoolean()) return false;
            lux = frame.GetProperty("value").GetDouble();
            return double.IsFinite(lux) && lux >= 0 && lux <= 200000;
        }
        catch (Exception ex) when (ex is JsonException or InvalidOperationException or KeyNotFoundException or FormatException)
        { return false; }
    }
    public void ReportUsb(IEnumerable<UsbDevice> discovered)
    {
        foreach (var device in discovered)
        {
            var entry = devices.GetOrAdd(device.Identity, id => new Entry { Id = id });
            entry.UsbPort = device.Port;
            entry.UsbSeen = DateTimeOffset.UtcNow;
        }
    }
    public void ReportUsbSample(UsbReading sample, string port)
    {
        var entry = devices.GetOrAdd(sample.DeviceId, id => new Entry { Id = id });
        entry.UsbPort = port;
        entry.UsbSeen = sample.Timestamp;
        entry.Lux = sample.Lux;
        entry.SampleAt = sample.Timestamp;
        entry.Transport = "usb";
    }
    public bool HasLan(string id) => devices.TryGetValue(id, out var e) &&
        !string.IsNullOrEmpty(e.Ip) && DateTimeOffset.UtcNow - e.Seen < TimeSpan.FromMinutes(10);
    public async Task<FcsPairingResult> PairLanAsync(string id, string operation, JsonElement args, CancellationToken cancel)
    {
        if (!FcsAccess.Protected(id)) throw new InvalidDataException("Invalid C3 ID.");
        if (!HasLan(id)) await DiscoverAsync(cancel);
        if (!HasLan(id) || !devices.TryGetValue(id, out var peer)) return new("notFound");
        var ip = peer.Ip;
        try
        {
            var result = await FcsPairing.LanAsync(accessDirectory, id, operation, args,
                (access, path) => FcsAccess.GetAsync(client, ip, id, path, access, cancel));
            if (result.State == "imported" && ip == peer.Ip) peer.LanVerified = DateTimeOffset.UtcNow;
            return result;
        }
        catch (Exception e) when (FcsPairing.Recoverable(e)) { return new("unverified"); }
    }
    // Automatic USB discovery runs every 30 s. Keep the verified COM visible
    // between probes; every actual request still rechecks identity on the port.
    private static bool UsbOnline(Entry e, DateTimeOffset now) =>
        !string.IsNullOrEmpty(e.UsbPort) && now - e.UsbSeen < TimeSpan.FromSeconds(36);
    public bool HasRecentUsb(string id)
    {
        if (!devices.TryGetValue(id, out var e) || !UsbOnline(e, DateTimeOffset.UtcNow)) return false;
        // A LAN reader grant cannot manage the device through an attached USB cable.
        try { FcsAccess.Load(accessDirectory, id, usb: true); return true; }
        catch (InvalidDataException) { return false; }
    }
    public async Task<JsonElement> ReadNodeAsync(string id, string operation, JsonElement arguments, CancellationToken cancel,
        FcsPin? expected = null)
    {
        arguments = FcsNode.Arguments(operation, arguments);
        if (!FcsNode.Routes.TryGetValue(operation, out var path)) throw new InvalidDataException("USB required.");
        if (!ValidId(id) || !devices.TryGetValue(id, out var entry) || !HasLan(id))
            throw new IOException("No current LAN endpoint.");
        if (operation != "operations.list")
            FcsNode.Require(await ReadNodeAsync(id, "operations.list", default, cancel, expected), operation, "lan");
        var query = arguments.EnumerateObject().Select(p => Uri.EscapeDataString(p.Name) + "=" + Uri.EscapeDataString(p.Value.GetString()!));
        var suffix = string.Join("&", query);
        var access = FcsAccess.Load(accessDirectory, id);
        expected?.Require(access?.Scope);
        var result = FcsNode.Validate(await FcsAccess.GetAsync(client, entry.Ip, id,
            path + (suffix.Length > 0 ? "?" + suffix : ""), access, cancel, allowFault: true), id);
        if (access != null && (CurrentScope(id) != access.Scope ||
            operation == "data.read" && result.GetProperty("ok").GetBoolean() &&
            result.GetProperty("data").EnumerateArray().Any(row => row.GetProperty("valid").GetBoolean() && !access.Scope.Matches(row))))
            throw new InvalidDataException("Observation authorization changed.");
        if (result.GetProperty("ok").GetBoolean() && (operation != "operations.list" ||
            result.GetProperty("operations").ValueKind == JsonValueKind.Array))
            entry.LanVerified = DateTimeOffset.UtcNow;
        return result.Clone();
    }
    public async Task<FcsDeviceCapabilities> ReadCapabilitiesAsync(string id, CancellationToken cancel)
    {
        if (!ValidId(id) || !devices.TryGetValue(id, out var entry) ||
            string.IsNullOrEmpty(entry.Ip) ||
            DateTimeOffset.UtcNow - entry.Seen > TimeSpan.FromMinutes(10))
            throw new IOException("No current LAN endpoint.");
        // Only the UDP-discovered peer IP is used, never a caller-supplied URL.
        var access = FcsAccess.Load(accessDirectory, id);
        var frame = await FcsAccess.GetAsync(client, entry.Ip, id, "/v1/capabilities", access, cancel, 4096);
        if (CurrentScope(id) != access?.Scope) throw new InvalidDataException("Authorization changed.");
        return FcsSignalCatalog.ParseLan(frame, id);
    }
    public async Task<UsbReading> ReadPublicAsync(string id, CancellationToken cancel)
    {
        if (!devices.TryGetValue(id, out var e) || string.IsNullOrEmpty(e.Ip) ||
            DateTimeOffset.UtcNow - e.Seen > TimeSpan.FromMinutes(10))
            throw new IOException("No current LAN endpoint for device.");
        // This endpoint is fixed; callers cannot supply arbitrary URLs or network destinations.
        var access = FcsAccess.Load(accessDirectory, id);
        var frame = await FcsAccess.GetAsync(client, e.Ip, id, "/v1/sample", access, cancel, 4096);
        if (CurrentScope(id) != access?.Scope || !TryLight(frame, id, out var lux))
            throw new InvalidDataException("Invalid LAN sample.");
        var stamp = DateTimeOffset.UtcNow;
        e.Lux = lux; e.SampleAt = stamp; e.Transport = "lan";
        return new UsbReading(id, lux, stamp);
    }
    public GatewayDevice[] Snapshot()
    {
        var now = DateTimeOffset.UtcNow;
        return devices.Values.Select(e =>
        {
            var usb = UsbOnline(e, now);
            var lan = now - e.LanVerified < TimeSpan.FromSeconds(12);
            // Never return cached light values or their timing from a previous owner.
            var pairedDevice = FcsAccess.Protected(e.Id);
            var scope = CurrentScope(e.Id);
            var light = !pairedDevice && now - e.SampleAt < TimeSpan.FromSeconds(12);
            var seen = e.Seen >= e.UsbSeen ? e.Seen : e.UsbSeen;
            return new GatewayDevice(e.Id, e.Ip, usb || lan || light ? "online" : "offline",
                light ? e.Lux : null, pairedDevice || e.SampleAt == default ? null : e.SampleAt,
                e.LanVerified > seen ? e.LanVerified : seen, usb ? e.UsbPort : null,
                light ? e.Transport : usb ? "usb" : lan ? "lan" : null,
                scope?.OwnershipId, scope?.ReaderId, scope?.StorageAllowed ?? !pairedDevice);
        }).OrderBy(e => e.DeviceId, StringComparer.Ordinal).ToArray();
    }
    public async Task RunDiscoveryLoopAsync(CancellationToken cancel)
    {
        while (!cancel.IsCancellationRequested)
        {
            try { await DiscoverAsync(cancel); }
            catch (Exception ex) when (ex is IOException or SocketException or OperationCanceledException) { }
            try { await Task.Delay(TimeSpan.FromSeconds(5), cancel); }
            catch (OperationCanceledException) { break; }
        }
    }
    public async Task DiscoverAsync(CancellationToken cancel)
    {
        if (!await discovery.WaitAsync(0, cancel)) return;
        try
        {
            using var udp = new UdpClient(0) { EnableBroadcast = true };
            var request = Encoding.ASCII.GetBytes("FC-DISCOVER/1");
            await udp.SendAsync(request, new IPEndPoint(IPAddress.Broadcast, 42735), cancel);
            using var timer = CancellationTokenSource.CreateLinkedTokenSource(cancel);
            timer.CancelAfter(TimeSpan.FromMilliseconds(1400));
            try
            {
                while (!timer.IsCancellationRequested && devices.Count < 64)
                {
                    var response = await udp.ReceiveAsync(timer.Token);
                    if (!IsLocalAddress(response.RemoteEndPoint.Address) || response.Buffer.Length > 1024) continue;
                    try
                    {
                        using var json = JsonDocument.Parse(response.Buffer, new JsonDocumentOptions { MaxDepth = 6 });
                        var value = json.RootElement;
                        if (value.GetProperty("protocol").GetString() != "fc-device/1") continue;
                        var id = value.GetProperty("sourceId").GetString();
                        if (!ValidId(id)) continue;
                        var entry = devices.GetOrAdd(id!, _ => new Entry { Id = id! });
                        entry.Ip = response.RemoteEndPoint.Address.ToString();
                        entry.Seen = DateTimeOffset.UtcNow;
                    }
                    catch (Exception ex) when (ex is JsonException or KeyNotFoundException or InvalidOperationException) { }
                }
            }
            catch (OperationCanceledException) when (!cancel.IsCancellationRequested) { }
            // Refresh only validated discovered addresses; IP cannot be supplied by caller over IPC.
            foreach (var e in devices.Values.ToArray())
            {
                cancel.ThrowIfCancellationRequested();
                if (DateTimeOffset.UtcNow - e.Seen > TimeSpan.FromMinutes(10)) continue;
                try
                {
                    if (FcsAccess.Protected(e.Id))
                    {
                        // Discovery alone never acquires a protected reading.
                        if (CurrentScope(e.Id) != null)
                            await ReadNodeAsync(e.Id, "operations.list", default, cancel);
                        continue;
                    }
                    // Preserve the legacy light preview without requiring light
                    // hardware. A verified v2 reply also establishes reachability.
                    try { await ReadPublicAsync(e.Id, cancel); }
                    catch (Exception ex) when (ex is HttpRequestException or InvalidDataException or JsonException)
                    {
                        await ReadNodeAsync(e.Id, "operations.list", default, cancel);
                    }
                }
                catch (Exception ex) when (ex is HttpRequestException or OperationCanceledException or JsonException or
                    InvalidOperationException or InvalidDataException or IOException or KeyNotFoundException) { }
            }
        }
        finally { discovery.Release(); }
    }
    public void Dispose() { client.Dispose(); discovery.Dispose(); }
}


internal sealed class UsbScanSchedule
{
    private string? previous;
    private DateTimeOffset lastScan;

    public bool ShouldScan(IReadOnlyList<string> ports, DateTimeOffset now)
    {
        var signature = string.Join("|", ports.Select(port => port.ToUpperInvariant()));
        if (signature == previous && now >= lastScan && now - lastScan < TimeSpan.FromSeconds(30))
            return false;
        previous = signature;
        lastScan = now;
        return true;
    }
}

internal static class GatewayUsbDiscovery
{
    public static async Task RunAsync(FcsUsb usb, GatewayRegistry registry, CancellationToken cancel)
    {
        var schedule = new UsbScanSchedule();
        while (!cancel.IsCancellationRequested)
        {
            try
            {
                var ports = FcsUsb.Ports("AUTO");
                if (schedule.ShouldScan(ports, DateTimeOffset.UtcNow) && ports.Length > 0)
                    registry.ReportUsb(await usb.DiscoverAsync("AUTO", cancel));
            }
            catch (OperationCanceledException) when (cancel.IsCancellationRequested) { break; }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or
                InvalidDataException or InvalidOperationException or ArgumentException or
                System.Security.SecurityException)
            {
                // A busy, removed or not-yet-ready USB device must not kill discovery.
                // Discovery only performs a read-only PING; management is never automatic.
            }
            try { await Task.Delay(TimeSpan.FromSeconds(5), cancel); }
            catch (OperationCanceledException) { break; }
        }
    }
}

internal static class GatewayChecks
{
    public static void Run()
    {
        foreach (var input in new[] { "{\"sensorId\":null}", "{\"sensorId\":\"../x\"}", "{\"mode\":\"bad\"}", "{\"mode\":\"fresh\",\"mode\":\"latest\"}" })
        {
            using var invalid = JsonDocument.Parse(input);
            try { FcsNode.Arguments("data.read", invalid.RootElement); throw new Exception("Invalid node argument accepted."); }
            catch (InvalidDataException) { }
        }
        using (var planned = JsonDocument.Parse("""{"ok":true,"operations":[{"id":"sampling.set","state":"planned","access":"write","transports":["usb"]}]}"""))
        {
            try { FcsNode.Require(planned.RootElement, "sampling.set", "usb"); throw new Exception("Planned operation accepted."); }
            catch (InvalidDataException) { }
        }
        FcsMcp.SelfTest();
        // The MCP transport is stdio JSON-RPC: verify real initialize/tools/list
        // roundtrips without starting any physical device or changing settings.
        var originalInput = Console.In;
        var originalOutput = Console.Out;
        using var mcpInput = new StringReader(
            """{"jsonrpc":"2.0","id":1,"method":"initialize"}""" + Environment.NewLine +
            """{"jsonrpc":"2.0","method":"notifications/initialized"}""" + Environment.NewLine +
            """{"jsonrpc":"2.0","id":2,"method":"tools/list"}""" + Environment.NewLine);
        using var mcpOutput = new StringWriter();
        try
        {
            Console.SetIn(mcpInput);
            Console.SetOut(mcpOutput);
            FcsMcp.RunAsync().GetAwaiter().GetResult();
        }
        finally
        {
            Console.SetIn(originalInput);
            Console.SetOut(originalOutput);
        }
        var rpcLines = mcpOutput.ToString().Split((char)10, StringSplitOptions.RemoveEmptyEntries);
        if (rpcLines.Length != 2) throw new InvalidOperationException("MCP stdio message count failed.");
        using var rpcInit = JsonDocument.Parse(rpcLines[0]);
        using var rpcTools = JsonDocument.Parse(rpcLines[1]);
        if (rpcInit.RootElement.GetProperty("result").GetProperty("serverInfo").GetProperty("name").GetString() != "fluentcontrol-sensors" ||
            rpcTools.RootElement.GetProperty("result").GetProperty("tools").GetArrayLength() < 5)
            throw new InvalidOperationException("MCP initialize or tool-list serialization failed.");

        if (!GatewayRegistry.ValidId("c3-bh1750-1234") || GatewayRegistry.ValidId("../wrong"))
            throw new InvalidOperationException("Device identity validation failed");
        if (!GatewayRegistry.IsLocalAddress(IPAddress.Parse("192.168.1.7")) ||
            GatewayRegistry.IsLocalAddress(IPAddress.Parse("8.8.8.8")))
            throw new InvalidOperationException("Network scope validation failed");
        using var ok = JsonDocument.Parse("{\"protocol\":\"fc-device/1\",\"sourceId\":\"x\",\"signal\":\"illuminance\",\"unit\":\"lx\",\"valid\":true,\"value\":123.5}");
        using var bad = JsonDocument.Parse("{\"protocol\":\"fc-device/1\",\"sourceId\":\"other\",\"signal\":\"illuminance\",\"unit\":\"lx\",\"valid\":true,\"value\":123.5}");
        if (!GatewayRegistry.TryLight(ok.RootElement, "x", out var lux) || lux != 123.5 ||
            GatewayRegistry.TryLight(bad.RootElement, "x", out _))
            throw new InvalidOperationException("Light frame validation failed");
        var sample = new GatewayDevice("x", "192.168.1.7", "online", 123.5, DateTimeOffset.UtcNow, DateTimeOffset.UtcNow);
        var wire = JsonSerializer.Serialize(new { protocol = "fcs-gateway/1", devices = new[] { sample } },
            new JsonSerializerOptions { PropertyNamingPolicy = JsonNamingPolicy.CamelCase });
        using var parsed = JsonDocument.Parse(wire);
        if (parsed.RootElement.GetProperty("devices")[0].GetProperty("deviceId").GetString() != "x" ||
            parsed.RootElement.GetProperty("devices")[0].GetProperty("lux").GetDouble() != 123.5)
            throw new InvalidOperationException("IPC device field casing changed");
        if (!FcsUsb.ValidPort("AUTO") || !FcsUsb.ValidPort("com12") ||
            FcsUsb.ValidPort("../COM1") || FcsUsb.ValidPort("COM0"))
            throw new InvalidOperationException("USB port validation failed");
        var scanSchedule = new UsbScanSchedule();
        var start = DateTimeOffset.UtcNow;
        if (!scanSchedule.ShouldScan(new[] { "COM4" }, start) ||
            scanSchedule.ShouldScan(new[] { "com4" }, start.AddSeconds(5)) ||
            !scanSchedule.ShouldScan(new[] { "COM7" }, start.AddSeconds(6)) ||
            !scanSchedule.ShouldScan(new[] { "COM7" }, start.AddSeconds(37)))
            throw new InvalidOperationException("USB port rescan scheduling failed.");
        using var catalogFrame = JsonDocument.Parse("""
            {"protocol":"fc-device/1","sourceId":"sensor-c3","device":{"id":"sensor-c3","model":"bh1750-node"},
             "sensors":[{"id":"ambient-01","kind":"ambient-light","signals":[{"id":"illuminance","unit":"lx","minimum":0,"maximum":200000,"minIntervalMs":200}]}]}
            """);
        var catalog = FcsSignalCatalog.ParseLan(catalogFrame.RootElement, "sensor-c3");
        if (catalog.Sensors.Length != 1 || !FcsSignalCatalog.Supports(catalog, "ambient-01", "illuminance") ||
            FcsSignalCatalog.Supports(catalog, "ambient-01", "humidity"))
            throw new InvalidOperationException("Sensor capability parsing failed.");
        using var wrongDevice = JsonDocument.Parse("""
            {"protocol":"fc-device/1","sourceId":"other","device":{"id":"other","model":"bh1750-node"},
             "sensors":[{"id":"ambient-01","kind":"ambient-light","signals":[{"id":"illuminance","unit":"lx"}]}]}
            """);
        try { FcsSignalCatalog.ParseLan(wrongDevice.RootElement, "sensor-c3"); throw new Exception("Mismatch accepted."); }
        catch (InvalidDataException) { }
        using var usbHello = JsonDocument.Parse("""
            {"protocol":"fc-light-usb/1","sourceId":"sensor-c3","signals":[{"id":"illuminance","unit":"lx","minIntervalMs":200}]}
            """);
        if (!FcsSignalCatalog.Supports(FcsSignalCatalog.ParseUsb(usbHello.RootElement, "sensor-c3"), "ambient-01", "illuminance"))
            throw new InvalidOperationException("USB legacy adapter parsing failed.");
        var testData = Directory.CreateTempSubdirectory("fcs-registry-");
        try { TestRegistry(testData.FullName, start); }
        finally { testData.Delete(recursive: true); }
    }

    private static void TestRegistry(string directory, DateTimeOffset start)
    {
        using var registry = new GatewayRegistry(directory);
        registry.ReportUsb(new[] { new UsbDevice("COM4", "stable-c3") });
        var bareNode = registry.Snapshot().Single();
        if (bareNode.Status != "online" || bareNode.Transport != "usb" || bareNode.Lux != null || bareNode.LastSampleUtc != null)
            throw new InvalidOperationException("A verified USB node does not require a light sensor.");
        registry.ReportUsbSample(new UsbReading("stable-c3", 48.5, start, "COM4"), "COM4");
        registry.ReportUsb(new[] { new UsbDevice("COM7", "stable-c3") });
        var reconnected = registry.Snapshot();
        if (reconnected.Length != 1 || reconnected[0].DeviceId != "stable-c3" ||
            reconnected[0].UsbPort != "COM7" || reconnected[0].Lux != 48.5 ||
            reconnected[0].Transport != "usb")
            throw new InvalidOperationException("USB device identity or COM-port reattachment failed.");
        using var serial = new FcsUsb();
        JsonElement Request(object request) => JsonSerializer.SerializeToElement(
            FcsGatewayCommands.RunAsync(JsonSerializer.Serialize(request), registry, serial, CancellationToken.None)
                .GetAwaiter().GetResult().Payload);
        TestModules(Request);
        var snapshot = Request(new { operation = "gateway.snapshot" });
        var gatewayId = snapshot.GetProperty("gateway").GetProperty("gatewayId").GetString();
        if (gatewayId != File.ReadAllText(Path.Combine(directory, "gateway.id")) ||
            snapshot.GetProperty("devices")[0].GetProperty("deviceId").GetString() != "stable-c3")
            throw new InvalidOperationException("Missing root or USB node.");
        var label = Request(new { operation = "gateway.label",
            arguments = new { kind = "device", id = "stable-c3", name = "书房", location = "家庭/二层" } });
        var tree = Request(new { operation = "gateway.snapshot" });
        if (!label.GetProperty("saved").GetBoolean() || tree.GetProperty("devices")[0].GetProperty("name").GetString() != "书房" ||
            registry.Snapshot().Single().DeviceId != "stable-c3" || registry.Snapshot().Single().UsbPort != "COM7")
            throw new InvalidOperationException("Gateway labels must not change device identity or routes.");
        var capabilities = FcsGatewayCommands.RunAsync("{\"operation\":\"capabilities\",\"deviceId\":null,\"port\":\"AUTO\",\"command\":null,\"arguments\":null}",
            registry, serial, CancellationToken.None).GetAwaiter().GetResult();
        var cap = JsonSerializer.SerializeToElement(capabilities.Payload);
        if (cap.GetProperty("pluginRuntime").GetString() != "usb-micropython-v1" ||
            cap.GetProperty("deviceCodeInstall").GetString() != "usb-only")
            throw new InvalidOperationException("Gateway plugin capability boundary invalid.");
        var unsafePort = FcsGatewayCommands.RunAsync("{\"operation\":\"usb.discover\",\"port\":\"../COM1\"}",
            registry, serial, CancellationToken.None).GetAwaiter().GetResult();
        var rejected = JsonSerializer.SerializeToElement(unsafePort.Payload);
        if (!rejected.TryGetProperty("error", out _))
            throw new InvalidOperationException("Unsafe serial port selection not rejected.");
        TestNetworkNode(registry, serial, Request);
        Console.WriteLine("PASS: FCS gateway USB rescan, stable identity, LAN/USB IPC and management boundaries.");
    }

    private static void TestNetworkNode(GatewayRegistry registry, FcsUsb serial, Func<object, JsonElement> request)
    {
        const string deviceId = "ext-net-fan";
        var hello = JsonSerializer.SerializeToElement(new { protocol = "fcs-network/1", type = "hello", id = "fan",
            controls = new[] { new { id = "speed", valueType = "integer", min = 0, max = 3 } } });
        using var node = registry.Adapters.Network.Connect("fan", true, hello);
        var catalog = request(new { operation = "network.controls", deviceId });
        var devices = request(new { operation = "gateway.snapshot" }).GetProperty("devices");
        if (!devices.EnumerateArray().Any(d => d.GetProperty("deviceId").GetString() == deviceId &&
            d.GetProperty("adapterKind").GetString() == "network") || !catalog.GetProperty("enabled").GetBoolean() ||
            !request(new { operation = "node.request", deviceId, command = "sampling.set",
                arguments = new { sensorId = "main", enabled = true, intervalMs = 500 } }).TryGetProperty("error", out _))
            throw new InvalidOperationException("Network node routing failed.");
        var arguments = new { revision = catalog.GetProperty("revision").GetString(), id = "speed", value = 1 };
        var pending = FcsGatewayCommands.RunAsync(JsonSerializer.Serialize(new { operation = "network.invoke", deviceId, arguments }),
            registry, serial, CancellationToken.None);
        if (!node.Commands.TryRead(out var frame)) throw new InvalidOperationException("Missing network action.");
        var command = JsonSerializer.Deserialize<JsonElement>(frame);
        node.Receive(JsonSerializer.SerializeToElement(new { type = "result", requestId = command.GetProperty("requestId"), ok = true }));
        if (JsonSerializer.SerializeToElement(pending.GetAwaiter().GetResult().Payload).GetProperty("status").GetString() != "confirmed")
            throw new InvalidOperationException("Missing network acknowledgement.");
        Console.WriteLine("PASS: Windows manager routes declared network actions independently of C3 commands.");
    }

    private static void TestModules(Func<object, JsonElement> request)
    {
        const string deviceId = "generic-c3", protocol = "fcs-node/2";
        var device = new { id = deviceId, model = "C3" };
        var info = JsonSerializer.SerializeToElement(new { protocol, deviceId, ok = true, device });
        var empty = JsonSerializer.SerializeToElement(new { protocol, deviceId, ok = true, sensors = Array.Empty<object>() });
        if (FcsSignalCatalog.ParseUsbNode(info, empty, deviceId).Sensors.Length != 0)
            throw new Exception("Bare C3 advertised a sensor.");
        var inventory = JsonSerializer.SerializeToElement(new { protocol, deviceId, ok = true, sensors = new[] {
            new { id = "climate-01", kind = "climate", signals = new[] { new { id = "humidity", unit = "%" } } } } });
        var model = FcsSignalCatalog.ParseUsbNode(info, inventory, deviceId);
        if (!model.NodeV2 || !FcsSignalCatalog.Supports(model, "climate-01", "humidity") ||
            FcsSignalCatalog.Supports(model, "ambient-01", "illuminance"))
            throw new Exception("USB inventory requires a light sensor.");
        var dual = JsonSerializer.SerializeToElement(new { protocol = "fc-device/1", sourceId = deviceId, device,
            nodeProtocol = protocol, sensors = new[] { "ambient-01", "ambient-02" }.Select(id =>
                new { id, kind = "ambient-light", signals = new[] { new { id = "illuminance", unit = "lx" } } }) });
        var lights = FcsSignalCatalog.ParseLan(dual, deviceId);
        JsonElement ReadLight(string sensorId) => JsonSerializer.SerializeToElement(new { protocol, deviceId, ok = true,
            data = new[] { new { sensorId, signalId = "illuminance", unit = "lx", valueType = "number",
                valid = true, fresh = true, value = 73 } } });
        if (!lights.NodeV2 || FcsSignalCatalog.LegacyLight("ambient-02", "illuminance") ||
            !FcsSignalCatalog.LegacyLight("ambient-01", "illuminance") ||
            FcsSignalCatalog.SignalValue(ReadLight("ambient-02"), lights, "ambient-02", "illuminance").GetProperty("value").GetInt32() != 73)
            throw new Exception("Incorrect multi-sensor light selection.");
        try { FcsSignalCatalog.SignalValue(ReadLight("ambient-01"), lights, "ambient-02", "illuminance"); throw new Exception("Aliased sensor."); }
        catch (InvalidDataException) { }
        var light = new { protocol = "fcs-module/1", id = "ambient-01", driver = "bh1750", port = "i2c0", address = 35 };
        var climate = new { protocol = "fcs-module/1", id = "climate-01", driver = "sht40", port = "i2c0", address = 68 };
        var input = new { protocol = "fcs-module/1", id = "door-01", driver = "contact", port = "d1", activeLow = true };
        foreach (var module in new object[] { light, light with { address = 92 }, climate, input, input with { driver = "pir", port = "d2", activeLow = false } })
            FcsNode.Arguments("module.install", JsonSerializer.SerializeToElement(new { module }));
        foreach (var module in new object[] { light with { address = 68 }, climate with { id = "ambient-01" },
            input with { port = "GPIO9" }, input with { id = "bad id" }, input with { driver = "unknown" },
            new { light.protocol, light.id, light.driver, light.port, light.address, code = "not-allowed" } })
        {
            try { FcsNode.Arguments("module.install", JsonSerializer.SerializeToElement(new { module })); throw new Exception("Invalid module accepted."); }
            catch (InvalidDataException) { }
        }
        using var oversized = JsonDocument.Parse("{\"module\":" + JsonSerializer.Serialize(light).Insert(1, new string(' ', 512)) + "}");
        try { FcsNode.Arguments("module.install", oversized.RootElement); throw new Exception("Oversize module accepted."); }
        catch (InvalidDataException) { }
        var legacy = JsonSerializer.SerializeToElement(new { ok = true, operations = Array.Empty<object>() });
        foreach (var command in new[] { "module.list", "module.scan", "module.test", "module.remove", "module.install" })
        {
            object args = command switch {
                "module.install" => new { module = light }, "module.test" or "module.remove" => new { sensorId = light.id }, _ => new { } };
            FcsNode.Arguments(command, JsonSerializer.SerializeToElement(args));
            var catalog = JsonSerializer.SerializeToElement(new { ok = true, operations = new[] {
                new { id = command, state = "available", access = command is "module.install" or "module.remove" ? "write" : "read",
                    transports = new[] { "usb", "lan" } } } });
            FcsNode.Require(catalog, command, "usb");
            try { FcsNode.Require(legacy, command, "usb"); throw new Exception("Undeclared module capability accepted."); }
            catch (InvalidDataException) { }
            try { FcsNode.Require(catalog, command, "lan"); throw new Exception("USB-only module command accepted over LAN."); }
            catch (InvalidDataException) { }
            if (FcsNode.Routes.ContainsKey(command) ||
                !request(new { operation = "node.request", deviceId = "stable-c3", command, arguments = args, transport = "lan" }).TryGetProperty("error", out _))
                throw new InvalidOperationException("Module command gained a LAN route.");
        }
        Console.WriteLine("PASS: FCS USB module profiles, transport and operation boundaries.");
    }
}
