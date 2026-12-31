using System.Text.Json;

internal static class NetworkChecks
{
    private static JsonElement J(object value) => JsonSerializer.SerializeToElement(value, FcsAdapters.Json);

    public static async Task RunAsync(string root, Action<bool, string> check, Action<Action, string> reject)
    {
        var gateway = new FcsAdapters(root);
        var network = gateway.Network;
        const string protocol = "fcs-network/1", type = "hello", id = "room", device = "ext-net-room";
        var hello = J(new {
            protocol, type, id, extensions = new { maker = "custom" },
            signals = new object[] { new { id = "soil", unit = "%" }, new { id = "door", valueType = "boolean" } },
            controls = new object[] { new { id = "pump", valueType = "integer", min = 1, max = 5 },
                new { id = "preset", valueType = "string", options = new[] { "eco", "normal" } } }
        });
        JsonElement Frame(string op) => J(gateway.Node(device, op, default)).GetProperty("result");
        JsonElement Sample(int i) => Frame("data.read").GetProperty("data")[i].GetProperty("value");
        Task<object> Invoke(string revision, string id, object? value) =>
            network.InvokeAsync(device, J(new { revision, id, value }), CancellationToken.None);
        async Task Deny(Task<object> task, string name)
        {
            try { await task; }
            catch (InvalidDataException) { check(true, name); return; }
            throw new Exception(name);
        }
        static async Task<byte[]> Read(FcsNetworkNodes.Session s) =>
            await s.Commands.ReadAsync().AsTask().WaitAsync(TimeSpan.FromSeconds(1));

        reject(() => network.Connect(id, true, J(new { protocol, type, id })), "empty catalog refused");
        reject(() => network.Connect(id, true, J(new { protocol, type, id, signals = new[] { new { id }, new { id } } })),
            "duplicate signal refused");
        reject(() => new FcsNetworkNodes(d => d == device, _ => { }).Connect(id, true, hello),
            "configured adapter cannot be shadowed");
        using (var sensor = network.Connect(id, false, J(new { protocol, type, id, signals = new[] { new { id = "soil" } } })))
        {
            check(Frame("sensors.list").GetProperty("sensors")[0].GetProperty("signals").GetArrayLength() == 1 &&
                J(network.Controls(device)).GetProperty("controls").GetArrayLength() == 0, "signal-only node");
            sensor.Receive(J(new { type = "data", sequence = 0, values = new { soil = 23.5 } }));
            check(Sample(0).GetDouble() == 23.5, "custom signal without a predefined driver");
        }
        using (var readOnly = network.Connect(id, false, hello))
        {
            await Deny(Invoke(readOnly.Revision, "pump", 3), "node cannot self-enable control");
            check(!readOnly.Commands.TryRead(out _), "no output on grant denial");
        }
        using var session = network.Connect(id, true, hello);
        reject(() => network.Connect(id, true, hello), "one active connection per node");
        check(Sample(0).ValueKind == JsonValueKind.Null, "no previous-session sample");
        session.Receive(J(new { type = "data", sequence = 1, values = new { soil = 8, door = false } }));
        reject(() => session.Receive(J(new { type = "data", sequence = 2, values = new { soil = 12, door = 1 } })),
            "mixed batch rejected atomically");
        reject(() => session.Receive(J(new { type = "data", sequence = 1, values = new { soil = 13 } })),
            "duplicate sequence refused");
        session.Receive(J(new { type = "data", sequence = 2, values = new { door = (bool?)null } }));
        check(Sample(0).GetInt32() == 8 && Sample(1).ValueKind == JsonValueKind.Null,
            "partial update invalidates only the reported signal");
        await Deny(Invoke(session.Revision, "other", 2), "undeclared operation");
        await Deny(Invoke(session.Revision, "preset", "max"), "unknown preset");
        await Deny(Invoke(session.Revision, "pump", 3.5), "integer parameter required");
        await Deny(Invoke(session.Revision, "pump", 6), "range enforced");
        var first = Invoke(session.Revision, "pump", 3);
        var command = await Read(session);
        var requestId = JsonSerializer.Deserialize<JsonElement>(command).GetProperty("requestId").GetString();
        await Deny(Invoke(session.Revision, "pump", 4), "no queued device operation");
        session.Receive(J(new { type = "result", requestId = "old", ok = true }));
        check(!first.IsCompleted && session.IsPending(command), "unmatched reply ignored");
        session.Receive(J(new { type = "result", requestId, ok = false }));
        check(J(await first).GetProperty("status").GetString() == "rejected" && Sample(0).GetInt32() == 8,
            "node rejection is not a reading");
        var slow = Invoke(session.Revision, "preset", "eco");
        var stale = await Read(session);
        check(J(await slow).GetProperty("status").GetString() == "unconfirmed" && !session.IsPending(stale) &&
            !session.Commands.TryRead(out _), "timeout is unconfirmed and never retried");
        var last = Invoke(session.Revision, "pump", 5);
        session.Dispose();
        check(J(await last).GetProperty("status").GetString() == "unconfirmed" && Sample(0).ValueKind == JsonValueKind.Null,
            "disconnect invalidates pending operations and readings");

        using var button = network.Connect(id, true, J(new { protocol, type, id,
            controls = new[] { new { id = "ring", valueType = "trigger" } } }));
        check(Frame("sensors.list").GetProperty("sensors").GetArrayLength() == 0 &&
            !Frame("operations.list").GetProperty("operations").EnumerateArray().Any(op => op.GetProperty("id").GetString() == "data.read"),
            "action-only node advertises no readings");
        await Deny(Invoke(session.Revision, "ring", null), "reconnect requires the new catalog revision");
        await Deny(Invoke(button.Revision, "ring", true), "trigger takes no parameter");
        var result = Invoke(button.Revision, "ring", null);
        var ring = JsonSerializer.Deserialize<JsonElement>(await Read(button));
        button.Receive(J(new { type = "result", requestId = ring.GetProperty("requestId"), ok = true }));
        check(J(await result).GetProperty("status").GetString() == "confirmed", "action-only trigger acknowledgement");
    }
}
