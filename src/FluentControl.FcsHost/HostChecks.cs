using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

internal static class HostChecks
{
    public static bool Authorized(string header, string token) => header.Length == 71 && header.StartsWith("Bearer ", StringComparison.Ordinal) &&
        CryptographicOperations.FixedTimeEquals(Encoding.ASCII.GetBytes(header[7..]), Encoding.ASCII.GetBytes(token));
    private static void Check(bool condition) { if (!condition) throw new InvalidOperationException("Host self-test failed."); }
    public static async Task RunAsync()
    {
        await AccessChecks.RunAsync();
        var directory = Path.Combine(Path.GetTempPath(), "fcs-host-test-" + Guid.NewGuid()); Directory.CreateDirectory(directory);
        try
        {
            Check(Authorized("Bearer " + new string('a', 64), new string('a', 64)));
            Check(!Authorized("Bearer " + new string('b', 64), new string('a', 64)));
            Check(!Authorized("", new string('a', 64)));
            Check(!HostConfig.LocalIp("127.0.0.1") && !HostConfig.LocalIp("8.8.8.8") && HostConfig.LocalIp("192.168.1.8"));
            try { new HostConfig { Nodes = [new("../bad", "192.168.1.8")] }.Validate(); throw new Exception("Accepted invalid config"); }
            catch (InvalidDataException) { }
            using var handler = new FakeNode();
            using var host = new GatewayHost(new HostConfig { PollMilliseconds = 1000, Nodes = [new("test-node", "192.168.1.8")] }, directory, handler);
            using var lifetime = new CancellationTokenSource(); var loop = host.RunAsync(lifetime.Token);
            await handler.Read.Task.WaitAsync(TimeSpan.FromSeconds(5));
            // Poll publishes immediately after receiving the response; yield until visible.
            for (var i = 0; i < 100 && host.History.Read("test-node").Length == 0; i++) await Task.Delay(10);
            using var args = JsonDocument.Parse("{\"sensorId\":\"ambient-01\",\"signalId\":\"illuminance\",\"mode\":\"fresh\"}");
            var first = JsonSerializer.SerializeToElement(host.Node("test-node", "data.read", args.RootElement));
            var count = handler.Requests;
            for (var i = 0; i < 10; i++) host.Node("test-node", "data.read", args.RootElement);
            Check(handler.Requests == count); // Client count does not multiply physical collection.
            Check(first.GetProperty("result").GetProperty("data").GetArrayLength() == 1);
            Check(first.GetProperty("receivedAtUtc").TryGetDateTimeOffset(out _));
            var humidity = JsonSerializer.SerializeToElement(host.Node("test-node", "data.read",
                JsonSerializer.SerializeToElement(new { sensorId = "climate-01", signalId = "humidity" })));
            var values = humidity.GetProperty("result").GetProperty("data");
            Check(values.GetArrayLength() == 1 && values[0].GetProperty("value").GetInt32() == 53);
            var empty = JsonSerializer.SerializeToElement(new { data = Array.Empty<object>() });
            Check(GatewayHost.FilterData(empty, FcsNode.Arguments("data.read", default)).Length == 0);
            try { GatewayHost.FilterData(empty, args.RootElement); throw new Exception("Unknown sensor accepted."); }
            catch (InvalidDataException) { }
            foreach (var op in new[] { "module.list", "module.scan", "module.test", "module.install", "module.remove" })
                Check(!FcsNode.Routes.ContainsKey(op));
            try { host.Node("test-node", "module.scan", default); throw new Exception("USB scan exposed on LAN"); }
            catch (InvalidDataException) { }
            try { host.Node("test-node", "sampling.set", JsonSerializer.SerializeToElement(new { sensorId = "ambient-01", enabled = true, intervalMs = 1000 })); throw new Exception("Write exposed"); }
            catch (InvalidDataException) { }
            Check(handler.GatewayRequests == 0); // No dashboard requests during normal acquisition.
            var detail = JsonSerializer.SerializeToElement(await host.ReadGatewayAsync("test-node", default, default));
            Check(handler.GatewayRequests == 1 && detail.GetProperty("result").GetProperty("extensions")
                .GetProperty("fcs.gateway").GetProperty("role").GetString() == "gateway");
            var tree = JsonSerializer.SerializeToElement(host.Tree.Snapshot(host.Snapshot(), host.Subscriptions));
            var gateway = tree.GetProperty("gateway");
            var identity = gateway.GetProperty("gatewayId").GetString();
            Check(identity == File.ReadAllText(Path.Combine(directory, "gateway.id")));
            Check(gateway.GetProperty("workingSetBytes").GetInt64() > 0 && gateway.GetProperty("onlineDevices").GetInt32() == 1);
            Check(gateway.GetProperty("cpuPercent").ValueKind == JsonValueKind.Null);
            host.Tree.SetLabel(JsonSerializer.SerializeToElement(new { kind = "gateway", id = identity,
                name = "家庭", location = "弱电箱" }), host.Snapshot());
            host.Tree.SetLabel(JsonSerializer.SerializeToElement(new { kind = "device", id = "test-node",
                name = "灯光", location = "书房" }), host.Snapshot());
            handler.WrongIdentity = true;
            await Task.Delay(1300);
            try { host.Node("test-node", "data.read", args.RootElement); throw new Exception("Stale data exposed"); } catch (IOException) { }
            var updated = JsonSerializer.SerializeToElement(host.Tree.Snapshot(host.Snapshot(), host.Subscriptions));
            Check(updated.GetProperty("gateway").GetProperty("cpuPercent").GetDouble() is >= 0 and <= 100);
            Check(updated.GetProperty("gateway").GetProperty("onlineDevices").GetInt32() == 0);
            try { await host.ReadGatewayAsync("test-node", default, default); throw new Exception("Served stale diagnostics"); }
            catch (IOException) { }
            lifetime.Cancel(); await loop;
            var history = new HostHistory(directory); Check(history.Read("test-node").Length > 0);
            using var restarted = new GatewayHost(new HostConfig { Nodes = [new("test-node", "192.168.1.8")] }, directory);
            try { restarted.Node("test-node", "data.read", args.RootElement); throw new Exception("History restored as live"); } catch (IOException) { }
            restarted.SaveNode("test-node", "192.168.1.9");
            var restored = JsonSerializer.SerializeToElement(restarted.Tree.Snapshot(restarted.Snapshot(), restarted.Subscriptions));
            Check(restored.GetProperty("gateway").GetProperty("gatewayId").GetString() == identity);
            Check(restored.GetProperty("gateway").GetProperty("name").GetString() == "家庭");
            Check(restored.GetProperty("devices")[0].GetProperty("location").GetString() == "书房");
            var labels = Path.Combine(directory, "labels.json");
            File.WriteAllText(labels, "{damaged");
            var degraded = JsonSerializer.SerializeToElement(restarted.Tree.Snapshot(restarted.Snapshot(), restarted.Subscriptions));
            Check(!degraded.GetProperty("labelsAvailable").GetBoolean());
            try
            {
                restarted.Tree.SetLabel(JsonSerializer.SerializeToElement(new { kind = "device", id = "test-node",
                    name = "ignored", location = "" }), restarted.Snapshot());
                throw new Exception("Damaged labels overwritten");
            }
            catch (JsonException) { }
            Check(File.ReadAllText(labels) == "{damaged");
            var saved = JsonSerializer.Deserialize<HostConfig>(File.ReadAllText(Path.Combine(directory, "nodes.json")))!;
            Check(saved.Nodes.Single().Ip == "192.168.1.9");
            try { restarted.SaveNode("bad", "127.0.0.1"); throw new Exception("Accepted loopback node"); } catch (InvalidDataException) { }
            try { restarted.Node("test-node", "data.read", args.RootElement); throw new Exception("Changed route reused live sample"); } catch (IOException) { }
            restarted.RemoveNode("test-node");
            Check(restarted.Snapshot().Length == 0);
            Check(new HostHistory(directory).Read("test-node").Length > 0);
            for (var i = 0; i < 32; i++) restarted.SaveNode("node-" + i, "192.168.1.9");
            try { restarted.SaveNode("extra", "192.168.1.9"); throw new Exception("Exceeded node limit"); } catch (InvalidDataException) { }
            Check(JsonSerializer.Deserialize<HostConfig>(File.ReadAllText(Path.Combine(directory, "nodes.json")))!.Nodes.Length == 32);
            for (var i = 0; i < 4200; i++) history.Add("test-node", DateTimeOffset.UtcNow, first);
            history.Flush(); Check(File.ReadLines(Path.Combine(directory, "history.jsonl")).Count() == 4096);
            Check(new FileInfo(Path.Combine(directory, "history.jsonl")).Length <= 8 * 1024 * 1024);
            Check(new HostHistory(directory).Read("test-node").Length == 64);
            var large = JsonSerializer.SerializeToElement(new { payload = new string('x', 20000) });
            for (var i = 0; i < 500; i++) history.Add("large-node", DateTimeOffset.UtcNow, large);
            history.Flush();
            Check(new FileInfo(Path.Combine(directory, "history.jsonl")).Length <= 8 * 1024 * 1024);
            Check(File.ReadLines(Path.Combine(directory, "history.jsonl")).Count() < 500);
            File.AppendAllText(Path.Combine(directory, "history.jsonl"), "{damaged-tail\n");
            Check(new HostHistory(directory).Read("large-node").Length == 64);
            try { await GatewayHost.ReadJsonAsync(new MemoryStream(new byte[4097]), 4096, default); throw new Exception("Oversize accepted"); }
            catch (InvalidDataException) { }
            Console.WriteLine("FCS host: auth, configuration, identity, read-only boundary, single collection, stale data, restart, history bounds passed.");
        }
        finally { Directory.Delete(directory, true); }
    }
    private sealed class FakeNode : HttpMessageHandler
    {
        public readonly TaskCompletionSource Read = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public bool WrongIdentity;
        public int Requests, GatewayRequests;
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancel)
        {
            Interlocked.Increment(ref Requests);
            var root = new Dictionary<string, object> { ["protocol"] = "fcs-node/2", ["deviceId"] = WrongIdentity ? "other" : "test-node", ["ok"] = true };
            if (request.RequestUri!.AbsolutePath == "/v2/operations") root["operations"] = FcsNode.Routes.Keys.Select(id => new { id, state = "available", access = "read", transports = new[] { "lan" } });
            if (request.RequestUri.AbsolutePath == "/v2/gateway")
            {
                Interlocked.Increment(ref GatewayRequests);
                root["extensions"] = new Dictionary<string, object> { ["fcs.gateway"] = new { role = "gateway" } };
            }
            if (request.RequestUri.AbsolutePath == "/v2/data")
            {
                root["data"] = new[] {
                    new { sensorId = "ambient-01", signalId = "illuminance", value = 42, unit = "lx", valueType = "number", valid = true, fresh = true },
                    new { sensorId = "climate-01", signalId = "humidity", value = 53, unit = "%", valueType = "number", valid = true, fresh = true }
                };
                Read.TrySetResult();
            }
            return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK) { Content = new StringContent(JsonSerializer.Serialize(root)) });
        }
    }
}
