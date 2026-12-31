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
    await NetworkListenerChecks.RunAsync(root, Check, Reject);
    await NetworkChecks.RunAsync(root, Check, Reject);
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

    var tree = new FcsGatewayTree(mountDirectory, "test");
    var local = File.ReadAllText(Path.Combine(mountDirectory, "gateway.id"));
    var statePath = Path.Combine(mountDirectory, "mount-control-state.json");
    var orderPath = Path.Combine(mountDirectory, "mount-control-order.json");
    var left = "gw-" + new string('a', 32);
    var right = "gw-" + new string('b', 32);
    object Parent(string id, string role = "standby", string action = "wol.send") =>
        new { gatewayId = id, role, actions = new[] { action } };
    void Publish(object[] parents, int revision = 0, bool paused = false, int offset = 0) =>
        File.WriteAllText(statePath, JsonSerializer.Serialize(new { root = local, updatedUtc = DateTimeOffset.UtcNow.AddSeconds(offset),
            revision, paused, parents }));
    JsonElement Tree() => JsonSerializer.SerializeToElement(tree.Snapshot([], null));
    bool Hidden() => !Tree().TryGetProperty("mountControl", out _);
    JsonElement Order(int revision, bool paused, params string[] order) => JsonSerializer.SerializeToElement(new { revision, paused, order });
    var request = Order(0, true, right, left);
    var candidates = new[] { Parent(left, "primary"), Parent(right, "offline", "sampling.set") };
    Check(Hidden(), "legacy workers have no control UI");
    File.WriteAllText(statePath, "{");
    Check(Hidden(), "corrupt control state does not break the tree");
    Publish(candidates, offset: -20);
    Check(Hidden(), "expired control state is hidden");
    Reject(() => tree.SetControlOrder(request), "stale worker cannot accept a change");
    Publish(candidates, offset: 20);
    Check(Hidden(), "future control state is hidden");
    Publish(candidates, paused: true);
    Check(Hidden(), "paused parents cannot hold primary status");
    Publish([Parent(left, "primary"), Parent(right, "primary")]);
    Check(Hidden(), "two primary parents are invalid");
    Publish([Parent(left), Parent(left)]);
    Check(Hidden(), "duplicate parents are invalid");
    Publish([Parent(local)]);
    Check(Hidden(), "self cannot be a parent");
    Publish([Parent("gw-invalid")]);
    Check(Hidden(), "parent must be a gateway identity");
    Publish([Parent(left, action: "plugin.install")]);
    Check(Hidden(), "unknown action hidden");
    Publish([new { gatewayId = left, role = "primary", actions = new[] { "wol.send" }, token = "never-exported" }]);
    Check(Hidden(), "unexpected worker fields are not projected");
    Publish(candidates);
    var control = Tree().GetProperty("mountControl");
    Check(control.EnumerateObject().Count() == 3 && control.GetProperty("revision").GetInt32() == 0 &&
        control.GetProperty("parents")[1].GetProperty("actions")[0].GetString() == "sampling.set",
        "only current public control state is projected");
    Reject(() => tree.SetControlOrder(Order(0, false, left)), "order must include all parents");
    Reject(() => tree.SetControlOrder(Order(0, false, left, left)), "order cannot duplicate a parent");
    Reject(() => tree.SetControlOrder(Order(0, false, local, right)), "order cannot add a parent");
    Reject(() => tree.SetControlOrder(Order(1, true, left, right)), "unpublished revision is rejected");
    Reject(() => tree.SetControlOrder(JsonSerializer.SerializeToElement(new { revision = 0, paused = true, order = new[] { left, right },
        actions = new[] { "sampling.set" } })), "order cannot change grants");
    Check(!File.Exists(orderPath), "bad requests never create an order");
    var saved = JsonSerializer.SerializeToElement(tree.SetControlOrder(request));
    var firstOrder = File.ReadAllText(orderPath);
    using var stored = JsonDocument.Parse(firstOrder);
    var policy = stored.RootElement;
    Check(saved.GetProperty("ok").GetBoolean() && saved.GetProperty("revision").GetInt32() == 1 &&
        policy.EnumerateObject().Count() == 4 && policy.GetProperty("root").GetString() == local &&
        policy.GetProperty("revision").GetInt32() == 1 && policy.GetProperty("paused").GetBoolean() &&
        policy.GetProperty("order")[0].GetString() == right, "order is atomically stored for the designated worker");
    Reject(() => tree.SetControlOrder(Order(0, false, left, right)), "pending change cannot be overwritten");
    Check(File.ReadAllText(orderPath) == firstOrder, "pending order preserved while worker has not confirmed it");
    Publish([Parent(right), Parent(left)], revision: 1, paused: true);
    Reject(() => tree.SetControlOrder(request), "confirmed change cannot be replayed");
    tree.SetControlOrder(Order(1, false, right, left));
    Check(JsonNode.Parse(File.ReadAllText(orderPath))!["revision"]!.GetValue<int>() == 2,
        "worker acknowledgement unlocks next revision");
}
finally { Directory.Delete(root, true); }
Console.WriteLine($"{passed} adapter ownership checks passed.");
