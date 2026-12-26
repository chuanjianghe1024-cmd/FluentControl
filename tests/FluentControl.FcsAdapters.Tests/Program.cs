using System.Text.Json;
using System.Text.Json.Nodes;

int passed = 0;
void Check(bool yes, string name) { if (!yes) throw new Exception(name); Console.WriteLine("PASS " + name); passed++; }
void Reject(Action action, string name)
{ try { action(); } catch (InvalidDataException) { Check(true, name); return; } throw new Exception(name); }
FcsAdapters.Signal Signal(string device, string signal) => new() { DeviceId = device, SensorId = "ambient", SignalId = signal, Unit = "lx" };
FcsAdapters.Grant Grant(string id, params FcsAdapters.Signal[] signals) => new() { Id = id, Kind = "custom", Enabled = true, Signals = signals };
var root = Path.Combine(Path.GetTempPath(), "fcs-grants-" + Guid.NewGuid().ToString("N"));
Directory.CreateDirectory(root);
FcsAdapters Load(string name, params FcsAdapters.Grant[] grants)
{
    var path = Path.Combine(root, name); Directory.CreateDirectory(path);
    File.WriteAllText(Path.Combine(path, "adapters.json"), JsonSerializer.Serialize(new FcsAdapters.Configuration { ListenPort = 18767, Adapters = grants }, FcsAdapters.Json));
    return new FcsAdapters(path);
}
try
{
    Check(FcsNode.IsWrite("bridge.configure"), "bridge pairing requires write authority");
    Check(!FcsNode.Routes.ContainsKey("bridge.configure"), "bridge configuration has no LAN route");
    Check(FcsNode.Routes["bridge.status"] == "/v2/bridge/status", "bridge status is read-only LAN metadata");
    var settings = JsonSerializer.SerializeToElement(new { configuration = new { role = "off", channel = 1, pmk = "", peers = new object[0], bthome = new object[0] } });
    FcsNode.Arguments("bridge.configure", settings);
    Reject(() => FcsNode.Arguments("bridge.configure", JsonSerializer.SerializeToElement(new { })), "bridge configuration cannot omit its object");
    Reject(() => FcsNode.Arguments("bridge.configure", JsonSerializer.SerializeToElement(new { configuration = "code" })), "bridge configuration cannot carry executable text");
    Check(!FcsNode.IsWrite("gateway.snapshot") && FcsNode.Routes["gateway.snapshot"] == "/v2/gateway", "gateway-lite route is read-only");
    Reject(() => FcsNode.Arguments("gateway.snapshot", JsonSerializer.SerializeToElement(new { url = "http://elsewhere" })),
        "gateway-lite route accepts no caller parameters");
    var mount = Load("mounted", Grant("site", Signal("ext-site-office", "illuminance")) with { Kind = "gateway" });
    var remote = JsonSerializer.SerializeToElement(mount.Snapshot())[0];
    Check(remote.GetProperty("adapterId").GetString() == "site" && remote.GetProperty("adapterKind").GetString() == "gateway",
        "mounted resources use the grant owner for topology");
    Reject(() => mount.Node("ext-site-office", "gateway.snapshot", default), "mounted signal does not grant upstream diagnostics");
    Reject(() => mount.Node("ext-site-office", "sampling.set", JsonSerializer.SerializeToElement(new { sensorId = "ambient", enabled = true, intervalMs = 200 })),
        "gateway adapter grants no upstream configuration rights");
    var a = Grant("a", Signal("ext-a-b-main", "first"));
    var b = Grant("a-b", Signal("ext-a-b-main", "second"));
    foreach (var (name, grants) in new[] { ("forward", new[] { a, b }), ("reverse", new[] { b, a }) })
    {
        Reject(() => Load(name, grants), "conflicting device owners rejected: " + name);
        Check(!Directory.Exists(Path.Combine(root, name, "adapter-tokens")), "invalid configuration creates no producer tokens: " + name);
    }
    Reject(() => Load("same-signal", a, b with { Signals = a.Signals }), "same device and signal conflict rejected explicitly");
    var disabled = Load("disabled", a, b with { Enabled = false });
    Check(disabled.Snapshot().Length == 1, "disabled grants cannot replace active device ownership");
    var first = Signal("ext-a-main", "first"); var sibling = Signal("ext-a-main", "second");
    var other = Signal("ext-a-b-main", "other");
    var adapters = Load("valid", Grant("a", first, sibling), Grant("a-b", other));
    Check(adapters.Snapshot().Length == 2, "overlapping prefixes with distinct devices remain valid");
    string Token(string id) => File.ReadAllText(Path.Combine(root, "valid", "adapter-tokens", id + ".token"));
    object Value(FcsAdapters.Signal signal, int value) => new { deviceId = signal.DeviceId, sensorId = signal.SensorId, signalId = signal.SignalId,
        sequence = 1, receivedAtUtc = DateTimeOffset.UtcNow, valid = true, value };
    JsonElement Frame(string id, params object[] data) => JsonSerializer.SerializeToElement(new {
        protocol = "fcs-adapter/1", adapterId = id, token = Token(id), bootId = Guid.NewGuid().ToString("N"), sequence = 0, data });
    JsonElement Read(FcsAdapters.Signal signal) => JsonSerializer.SerializeToElement(adapters.Node(signal.DeviceId, "data.read",
        JsonSerializer.SerializeToElement(new { sensorId = signal.SensorId, signalId = signal.SignalId, mode = "fresh" }))).GetProperty("result").GetProperty("data")[0];
    Reject(() => adapters.Ingest(Frame("a-b", Value(other, 9), Value(first, 99))), "producer cannot publish another grant's signal");
    Check(!Read(other).GetProperty("valid").GetBoolean(), "rejected mixed-authority batch commits no partial data");
    adapters.Ingest(Frame("a", Value(first, 1), Value(sibling, 2)));
    adapters.Ingest(Frame("a-b", Value(other, 3)));
    Check(Read(first).GetProperty("value").GetInt32() == 1 && Read(sibling).GetProperty("value").GetInt32() == 2 &&
        Read(other).GetProperty("value").GetInt32() == 3, "multiple signals under one owner and separate producers retain authority");

    var mountDirectory = Path.Combine(root, "mounts");
    var mountPath = Path.Combine(mountDirectory, "mounts-state.json");
    var parentGrant = Grant("parent", Signal("ext-parent-desk", "lux")) with { Kind = "gateway" };
    var childGrant = Grant("child", Signal("ext-child-desk", "lux")) with { Kind = "gateway" };
    var mounted = Load("mounts", parentGrant, childGrant);
    object Branch(string id, string parent, string status) => new {
        adapterId = id, gatewayId = "gw-" + id, parentId = "gw-" + parent, name = id, location = "", status };
    void SaveState(string parent, int offset = 0) => File.WriteAllText(mountPath, JsonSerializer.Serialize(new {
        root = "gw-local", updatedUtc = DateTimeOffset.UtcNow.AddSeconds(offset),
        mounts = new[] { Branch("parent", "local", parent), Branch("child", "parent", "online") } }));
    JsonArray Inventory(FcsAdapters source) => JsonSerializer.SerializeToNode(source.Snapshot(), FcsAdapters.Json)!.AsArray();
    JsonElement Mounts(JsonArray devices) => JsonSerializer.SerializeToElement(
        FcsMounts.Read(mountDirectory, "gw-local", devices), FcsAdapters.Json);
    SaveState("online");
    var inventory = Inventory(mounted);
    Check(Mounts(inventory).GetArrayLength() == 2 && inventory.All(d => d!["status"]!.GetValue<string>() == "offline"),
        "enabled mounts remain visible without first samples");
    SaveState("offline");
    inventory = Inventory(mounted);
    Check(Mounts(inventory)[1].GetProperty("status").GetString() == "unknown" &&
        inventory.All(d => d!["status"]!.GetValue<string>() == "unknown"), "parent outage invalidates descendant display");
    SaveState("online", -30);
    Check(Mounts(Inventory(mounted))[0].GetProperty("status").GetString() == "unknown", "expired route state cannot report online");
    SaveState("online");
    inventory = Inventory(Load("mounts", childGrant));
    var visible = Mounts(inventory);
    Check(visible.GetArrayLength() == 1 && visible[0].GetProperty("status").GetString() == "unknown" &&
        inventory[0]!["status"]!.GetValue<string>() == "unknown", "a revoked parent grant cannot enable cached descendants");
    File.WriteAllText(mountPath, "{");
    Check(Mounts(Inventory(mounted)).GetArrayLength() == 0, "invalid mount file leaves other inventory readable");
}
finally { Directory.Delete(root, true); }
Console.WriteLine($"{passed} adapter ownership checks passed.");
