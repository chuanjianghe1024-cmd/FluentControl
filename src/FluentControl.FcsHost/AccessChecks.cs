using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

internal static class AccessChecks
{
    private const string Id = "c3-bh1750-0123456789ab";
    private const string PathAndQuery = "/v2/data?sensorId=ambient&signalId=illuminance";
    private static readonly string Epoch = new('a', 32), Reader = new('b', 32), Challenge = new('c', 32);
    private static readonly string ReadKey = new('d', 64), OwnerKey = new('e', 64);
    private static string Sign(string key, string text) =>
        Convert.ToHexString(HMACSHA256.HashData(Convert.FromHexString(key), Encoding.UTF8.GetBytes(text))).ToLowerInvariant();
    private static void Check(bool ok)
    {
        if (!ok) throw new InvalidOperationException("C3 ownership isolation check failed.");
    }
    private static async Task Reject(Func<Task> call)
    {
        try { await call(); }
        catch (InvalidDataException) { return; }
        throw new InvalidOperationException("Invalid C3 authorization accepted.");
    }

    private sealed class C3 : HttpMessageHandler
    {
        public string OwnershipId = Epoch;
        public bool Replay;
        public bool Forbidden;
        public int SignedReads;
        private string? oldProof;
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancel)
        {
            if (request.RequestUri!.AbsolutePath == "/v2/challenge")
                return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK) {
                    Content = new StringContent(JsonSerializer.Serialize(new {
                        deviceId = Id, ownershipId = OwnershipId, challenge = Challenge })) });
            SignedReads++;
            if (Forbidden) return Task.FromResult(new HttpResponseMessage(HttpStatusCode.Forbidden));
            string Header(string name) => request.Headers.GetValues("X-FCS-" + name).Single();
            var nonce = Header("Nonce");
            Check(request.RequestUri.PathAndQuery == PathAndQuery && nonce.Length == 32);
            Check(Header("Challenge") == Challenge && Header("Reader") == Reader);
            Check(Header("Proof") == Sign(ReadKey, $"GET\n{Id}\n{Epoch}\n{Reader}\n{Challenge}\n{PathAndQuery}\n{nonce}"));
            const string body = "{ \"ok\": true }";
            var response = new HttpResponseMessage(HttpStatusCode.OK) { Content = new StringContent(body) };
            if (!Replay) oldProof = Sign(ReadKey, $"OK\n{Challenge}\n{nonce}\n{body}");
            response.Headers.Add("X-FCS-Proof", oldProof!);
            return Task.FromResult(response);
        }
    }

    public static async Task RunAsync()
    {
        var root = Directory.CreateTempSubdirectory("fcs-access-");
        try
        {
            var folder = root.CreateSubdirectory("access").FullName;
            var path = Path.Combine(folder, Id + ".json");
            const UnixFileMode readWrite = UnixFileMode.UserRead | UnixFileMode.UserWrite;
            if (!OperatingSystem.IsWindows()) File.SetUnixFileMode(folder, readWrite | UnixFileMode.UserExecute);
            void Write(string epoch, bool owner, bool? upload = null)
            {
                var grant = new Dictionary<string, object> {
                    ["deviceId"] = Id, ["version"] = 1, ["ownershipId"] = epoch,
                    ["readerId"] = Reader, ["readKey"] = ReadKey, ["upload"] = upload ?? owner };
                if (owner) grant.Add("ownerKey", OwnerKey);
                File.WriteAllText(path, JsonSerializer.Serialize(grant));
                if (!OperatingSystem.IsWindows()) File.SetUnixFileMode(path, readWrite);
            }
            await Reject(() => Task.FromResult(FcsAccess.Load(root.FullName, Id)));
            Write(Epoch, false);
            var guest = FcsAccess.Load(root.FullName, Id)!.Scope;
            Check(!guest.StorageAllowed && !guest.UploadAllowed && !guest.ControlAllowed);
            await Reject(() => Task.FromResult(FcsAccess.Load(root.FullName, Id, usb: true)));
            Write(Epoch, false, true);
            var reporter = FcsAccess.Load(root.FullName, Id)!.Scope;
            Check(reporter.StorageAllowed && reporter.UploadAllowed && !reporter.ControlAllowed);
            await Reject(() => Task.FromResult(FcsAccess.Load(root.FullName, Id, usb: true)));
            Write(Epoch, true, false);
            var local = FcsAccess.Load(root.FullName, Id, usb: true)!.Scope;
            Check(local.StorageAllowed && local.ControlAllowed && !local.UploadAllowed);
            Write(Epoch, true);
            var access = FcsAccess.Load(root.FullName, Id, usb: true)!;
            var hello = JsonSerializer.SerializeToElement(new { deviceId = Id, ownershipId = Epoch, challenge = Challenge });
            var proof = Sign(OwnerKey, $"USB\n{Id}\n{Epoch}\n{Challenge}\ntest\nFC\n{{}}");
            var request = JsonSerializer.SerializeToElement(new { expectedOwnershipId = Epoch, expectedReaderId = Reader });
            var expected = FcsPin.Parse(request, "node.request", Id)!;
            Check(FcsPin.Parse(hello, "node.request", Id) == null);
            await Reject(() => Task.FromResult(FcsPin.Parse(request, "node.request", "external")));
            await Reject(() => Task.FromResult(FcsPin.Parse(request, "usb.manage", Id)));
            await Reject(() => Task.FromResult(FcsPin.Parse(JsonSerializer.SerializeToElement(
                new { expectedOwnershipId = Epoch }), "node.request", Id)));
            await Reject(() => Task.FromResult(FcsPin.Parse(JsonSerializer.SerializeToElement(
                new { expectedOwnershipId = Epoch, expectedReaderId = "invalid" }), "node.request", Id)));
            string SignCommand(FcsPin pin) => access.UsbPayload(hello, "test", "FC", "{}", root.FullName, pin);
            Check(SignCommand(expected) == $"@{Challenge}:{proof}:{{}}");
            await Reject(() => Task.FromResult(SignCommand(expected with { ReaderId = Epoch })));
            await Reject(() => Task.FromResult(SignCommand(expected with { OwnershipId = Reader })));
            Write(Epoch, false); // Guest grant installed between challenge and signing.
            await Reject(() => Task.FromResult(SignCommand(expected)));
            Write(Reader, true);
            await Reject(() => Task.FromResult(SignCommand(expected)));
            Write(Epoch, true);
            using var device = new C3();
            using var client = new HttpClient(device);
            Task<JsonElement> Fetch() => FcsAccess.GetAsync(client, "192.168.0.2", Id, PathAndQuery, access, default);
            Check((await Fetch()).GetProperty("ok").GetBoolean());
            device.Replay = true;
            await Reject(Fetch);
            device.OwnershipId = new('f', 32);
            await Reject(Fetch);
            Check(device.SignedReads == 2); // No authenticated request after an ownership change.
            device.OwnershipId = Epoch;
            device.Forbidden = true;
            await Reject(Fetch);
            await Reject(Fetch);
            Check(device.SignedReads == 3); // Subscription retry is throttled on 403.
            device.OwnershipId = new('f', 32);

            var frame = JsonSerializer.SerializeToElement(new {
                protocol = "fcs-gateway/1", transport = "lan", result = new {
                    protocol = "fcs-node/2", deviceId = Id, ok = true, data = new[] { new {
                        sensorId = "ambient", signalId = "illuminance", value = 42, unit = "lx", valueType = "number",
                        valid = true, fresh = true, status = "ready", sequence = 1, uptimeMs = 10,
                        extensions = new Dictionary<string, object> { ["fcs.observation"] = new {
                            bootId = Reader, sequence = 1, uptimeMs = 10, clock = "uptime", observedAtMs = (long?)null,
                            ownershipId = Epoch, readerId = Reader, uploadAllowed = true, controlAllowed = true } } } } } });
            var observed = frame.GetProperty("result").GetProperty("data")[0];
            Check(access.Scope.Matches(observed) && !reporter.Matches(observed));
            Check(!access.Scope.Matches(JsonSerializer.SerializeToElement(new {
                extensions = new Dictionary<string, object> { ["fcs.observation"] = new {
                    ownershipId = Epoch, readerId = Reader, uploadAllowed = true } } })));
            var hub = new FcsSubscriptions((_, _) => Task.FromResult(frame), id => FcsAccess.Current(root.FullName, id));
            var args = JsonSerializer.SerializeToElement(new {
                signals = new[] { new { deviceId = Id, sensorId = "ambient", signalId = "illuminance" } }, waitMilliseconds = 1500 });
            async Task<JsonElement> Sample() =>
                JsonSerializer.SerializeToElement(await hub.ReadAsync(args, default)).GetProperty("samples")[0];
            using var lifetime = new CancellationTokenSource();
            var run = hub.RunAsync(lifetime.Token);
            try
            {
                var first = await Sample();
                Check(first.GetProperty("valid").GetBoolean() && first.GetProperty("uploadAllowed").GetBoolean() &&
                    first.GetProperty("controlAllowed").GetBoolean() && first.GetProperty("storageAllowed").GetBoolean() &&
                    first.GetProperty("ownershipId").GetString() == Epoch && first.GetProperty("readerId").GetString() == Reader);
                await Reject(() => hub.ScriptFrameAsync(args.GetProperty("signals")[0], default));
                await hub.ScriptFrameAsync(JsonSerializer.SerializeToElement(new {
                    deviceId = Id, sensorId = "ambient", signalId = "illuminance", ownershipId = Epoch, readerId = Reader }), default);
                Write(device.OwnershipId, true);
                var denied = await Sample();
                Check(!denied.GetProperty("valid").GetBoolean() && denied.GetProperty("value").ValueKind == JsonValueKind.Null);
            }
            finally { lifetime.Cancel(); await run; }
            var history = new HostHistory(root.FullName);
            history.Add(Id, DateTimeOffset.UtcNow, frame, guest);
            history.Add(Id, DateTimeOffset.UtcNow, frame, access.Scope);
            history.Flush();
            var restarted = new HostHistory(root.FullName);
            Check(restarted.Read(Id, access.Scope).Length == 1 && restarted.Read(Id, guest).Length == 0 &&
                restarted.Read(Id, FcsAccess.Current(root.FullName, Id)).Length == 0 &&
                restarted.Read(Id, access.Scope with { ReaderId = Epoch }).Length == 0);
        }
        finally { root.Delete(true); }
    }
}
