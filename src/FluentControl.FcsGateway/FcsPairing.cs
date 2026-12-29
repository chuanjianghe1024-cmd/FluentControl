using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;

// Only a verified primary reader can prepare an invitation. This record, never
// the grant or a raw USB frame, is returned through the manager pipe.
internal sealed record FcsPairingResult(string State, string? OwnershipId = null, string? ReaderId = null,
    bool? DiscoveryEnabled = null, string? ResetPin = null, string? ApSsid = null, string? SetupPassword = null,
    string? GatewaySsid = null, bool? GatewayEnabled = null, bool? GatewayActive = null, int NameIndex = 0,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? GatewayPassword = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? ReclaimPin = null)
{
    public override string ToString() => State;
}

internal static class FcsPairing
{
    internal delegate JsonElement Exchange(string command, string? payload = null, FcsAccess? access = null);

    private static InvalidDataException Invalid() => new("Unable to verify local C3 ownership.");
    private static void Require(bool condition) { if (!condition) throw Invalid(); }

    // A display name only. Neither the SSID nor this hash authorizes a request.
    private const string Alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ";
    internal static int NameIndex(JsonElement reply)
    {
        if (!reply.TryGetProperty("nameIndex", out var index)) return 0;
        if (index.ValueKind != JsonValueKind.Number || !index.TryGetInt32(out var n) || n is < 0 or > 65535) throw Invalid();
        return n;
    }

    internal static string SetupName(string id, string? ownershipId = null, int nameIndex = 0)
    {
        Require(FcsAccess.Protected(id) && nameIndex is >= 0 and <= 65535);
        static string Pair(int n) => string.Concat("BCDFGHJKMNPRSTWY"[n >> 2], "AEOU"[n & 3]);
        var seed = nameIndex == 0 ? id : id + "\n" + nameIndex.ToString(System.Globalization.CultureInfo.InvariantCulture);
        var d = SHA256.HashData(Encoding.ASCII.GetBytes(seed));
        int i = d[0] & 63, j = d[4] & 63;
        if (i == j) j = (j + 1) & 63;
        static string Middle(byte[] bytes) => $"{Alphabet[bytes[1] & 31]}{Alphabet[bytes[2] & 31]}{Alphabet[bytes[3] & 31]}";
        var middle = Middle(d);
        if (ownershipId != null)
        {
            Require(FcsAccess.Hex(ownershipId, 32));
            var current = SHA256.HashData(Encoding.ASCII.GetBytes(id + "\n" + ownershipId));
            var label = Middle(current);
            middle = label == middle ? Alphabet[(current[1] + 1) & 31] + label[1..] : label;
        }
        return $"FC-{Pair(i)}-{middle}-{Pair(j)}";
    }

    internal static bool ValidSetupName(string id, string? name, int nameIndex = 0) =>
        FcsAccess.Protected(id) && nameIndex is >= 0 and <= 65535 &&
        (name == SetupName(id, nameIndex: nameIndex) || nameIndex == 0 && name == "FCS-" + id[^6..]);

    internal static bool ValidSetupPassword(string? value) =>
        value is { Length: 10 } && value.All(c => Alphabet.Contains(c)) || FcsAccess.Hex(value, 32);

    private static void Unique(JsonElement value)
    {
        if (value.ValueKind == JsonValueKind.Object)
        {
            var names = new HashSet<string>(StringComparer.Ordinal);
            foreach (var item in value.EnumerateObject())
            {
                Require(names.Add(item.Name));
                Unique(item.Value);
            }
        }
        else if (value.ValueKind == JsonValueKind.Array)
            foreach (var item in value.EnumerateArray()) Unique(item);
    }

    private static JsonElement Call(Exchange exchange, string id, string operation, object arguments, FcsAccess? access)
    {
        var frame = exchange("FC", JsonSerializer.Serialize(new { operation, arguments }), access);
        Unique(frame);
        Require(FcsNode.Validate(frame, id).GetProperty("ok").GetBoolean());
        return frame;
    }

    private static JsonElement Grant(Exchange exchange, string id, string challenge)
    {
        var reply = Call(exchange, id, "ownership.claim", new { deviceId = id, challenge, upload = false }, null);
        var grant = reply.GetProperty("extensions").GetProperty("fcs.access");
        _ = FcsAccess.ImportOwner(id, grant);
        return grant;
    }

    private static FcsAccess Verify(Exchange exchange, string directory, string id, string owner, out bool? discovery)
    {
        var access = FcsAccess.Load(directory, id, usb: true) ?? throw Invalid();
        Require(access.Scope.OwnershipId == owner);
        var response = Call(exchange, id, "ownership.list", new { deviceId = id }, access);
        var body = response.GetProperty("extensions").GetProperty("fcs.access");
        discovery = body.TryGetProperty("discoveryEnabled", out var enabled) ? enabled.GetBoolean() : null;
        var readers = body.GetProperty("readers");
        Require(readers.GetArrayLength() is >= 1 and <= 8 &&
            readers[0].GetProperty("readerId").GetString() == access.Scope.ReaderId &&
            readers[0].GetProperty("upload").GetBoolean() == access.Scope.UploadAllowed &&
            FcsAccess.Current(directory, id) == access.Scope);
        return access;
    }

    private static bool HasLight(Exchange exchange, string id, FcsAccess access)
    {
        var catalog = Call(exchange, id, "operations.list", new { }, access);
        FcsNode.Require(catalog, "sensors.list", "usb");
        FcsNode.Require(catalog, "data.read", "usb");
        var inventory = Call(exchange, id, "sensors.list", new { }, access);
        return inventory.GetProperty("sensors").EnumerateArray().Any(s => s.GetProperty("id").GetString() == "ambient-01" &&
            s.GetProperty("signals").EnumerateArray().Any(v => v.GetProperty("id").GetString() == "illuminance" &&
            v.GetProperty("unit").GetString() == "lx" && v.GetProperty("valueType").GetString() == "number" &&
            v.GetProperty("readable").GetBoolean()));
    }

    private static FileStream CreatePrivate(string path)
    {
        if (!OperatingSystem.IsWindows())
            return new FileStream(path, new FileStreamOptions
            {
                Mode = FileMode.CreateNew, Access = FileAccess.Write, Share = FileShare.None,
                UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite
            });
        using var identity = WindowsIdentity.GetCurrent();
        var acl = new FileSecurity();
        acl.SetAccessRuleProtection(true, false);
        acl.AddAccessRule(new FileSystemAccessRule(identity.User ?? throw Invalid(), FileSystemRights.FullControl, AccessControlType.Allow));
        return new FileInfo(path).Create(FileMode.CreateNew, FileSystemRights.FullControl, FileShare.None, 4096, FileOptions.None, acl);
    }

    // Bind an explicit local confirmation to the exact old owner file. The
    // browser gets no key material or persistent fingerprint. A restart, edit
    // or change of reader requires a new probe and a new confirmation.
    private static readonly byte[] PinKey = RandomNumberGenerator.GetBytes(32);

    private static string FilePin(string path)
    {
        Require((File.GetAttributes(path) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) == 0);
        using var file = File.OpenRead(path);
        Require(file.Length is > 0 and <= 2048);
        return Convert.ToHexString(HMACSHA256.HashData(PinKey, file)).ToLowerInvariant();
    }

    private static string? ReclaimCandidate(string directory, string id, out FcsScope? previous)
    {
        previous = null;
        try
        {
            var path = Path.Combine(directory, "access", id + ".json");
            var pin = FilePin(path);
            var access = FcsAccess.Load(directory, id, usb: true);
            if (access == null || FilePin(path) != pin) return null;
            previous = access.Scope;
            return pin;
        }
        catch (Exception e) when (Recoverable(e)) { return null; }
    }

    // Reserve and flush a private file before requesting the one-time grant.
    // LAN imports and ordinary claims must never overwrite existing grants.
    private static void Save(string directory, string name, bool replace, Func<JsonElement> obtain, string? reclaimPin = null)
    {
        Require(Path.IsPathFullyQualified(directory) && !new Uri(directory).IsUnc);
        if (OperatingSystem.IsWindows())
        {
            Require(new DriveInfo(Path.GetPathRoot(directory)!).DriveType != DriveType.Network);
            Directory.CreateDirectory(directory);
        }
        else Directory.CreateDirectory(directory, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
        for (var folder = new DirectoryInfo(directory); folder != null; folder = folder.Parent)
            Require((folder.Attributes & FileAttributes.ReparsePoint) == 0);
        if (!OperatingSystem.IsWindows())
            Require((File.GetUnixFileMode(directory) &
                (UnixFileMode.GroupRead | UnixFileMode.GroupWrite | UnixFileMode.GroupExecute |
                 UnixFileMode.OtherRead | UnixFileMode.OtherWrite | UnixFileMode.OtherExecute)) == 0);
        var path = Path.Combine(directory, name);
        if (reclaimPin != null) Require(!replace && FilePin(path) == reclaimPin);
        else if (Path.Exists(path)) Require(replace && (File.GetAttributes(path) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) == 0);
        Require(new FileInfo(path).LinkTarget == null);
        var temp = Path.Combine(directory, "." + Guid.NewGuid().ToString("N") + ".tmp");
        using var output = CreatePrivate(temp);
        try
        {
            output.WriteByte(0);
            output.Flush(true);
            output.Position = 0;
            var payload = JsonSerializer.SerializeToUtf8Bytes(obtain());
            Require(payload.Length is > 1 and <= 2048);
            output.Write(payload);
            output.Flush(true);
            output.Dispose();
            if (reclaimPin == null) File.Move(temp, path, replace);
            else
            {
                // Recheck the file actually moved, not just its path before the
                // serial exchange. Never overwrite a concurrent new credential.
                var retired = temp + ".old";
                Require(FilePin(path) == reclaimPin);
                File.Move(path, retired);
                try
                {
                    Require(FilePin(retired) == reclaimPin);
                    File.Move(temp, path);
                }
                catch
                {
                    File.Move(retired, path);
                    throw;
                }
                File.Delete(retired);
            }
        }
        finally
        {
            output.Dispose();
            File.Delete(temp);
        }
    }

    internal static FcsPairingResult Run(string directory, string id, string operation, JsonElement args, Exchange exchange)
    {
        Require(FcsAccess.Protected(id));
        Unique(args);
        string? reclaimPin = null;
        switch (operation)
        {
            case "usb.probe":
                Require(args.ValueKind == JsonValueKind.Undefined);
                break;
            case "usb.claim":
                if (args.TryGetProperty("reclaimPin", out var supplied))
                {
                    reclaimPin = supplied.GetString();
                    Require(args.EnumerateObject().Count() == 2 && FcsAccess.Hex(reclaimPin, 64) &&
                        args.GetProperty("confirm").GetString() == "RECLAIM " + id);
                }
                else Require(args.EnumerateObject().Count() == 1 && args.GetProperty("confirm").GetString() == "CLAIM " + id);
                break;
            case "usb.clear":
                Require(args.EnumerateObject().Count() == 2 && args.GetProperty("confirm").GetString() == "ERASE " + id &&
                    FcsAccess.Hex(args.GetProperty("resetPin").GetString(), 64));
                break;
            case "usb.mobile":
            case "usb.discovery":
            case "usb.gateway":
                Require(args.EnumerateObject().Count() == (operation == "usb.mobile" ? 2 : 3) &&
                    FcsAccess.Hex(args.GetProperty("ownershipId").GetString(), 32) && FcsAccess.Hex(args.GetProperty("readerId").GetString(), 32));
                if (operation == "usb.discovery") Require(args.GetProperty("enabled").ValueKind is JsonValueKind.True or JsonValueKind.False);
                if (operation == "usb.gateway") Require(args.GetProperty("action").GetString() is "show" or "enable" or "disable");
                break;
            default: throw Invalid();
        }
        var ping = exchange("PING");
        Unique(ping);
        Require(ping.GetProperty("protocol").GetString() == "fc-light-usb/1" && ping.GetProperty("sourceId").GetString() == id &&
            ping.GetProperty("management").GetString() == "fc-device/1");
        if (!ping.GetProperty("operations").EnumerateArray().Any(x => x.GetString() == "ownership.claim"))
            return new("unsupported");
        var hello = exchange("CHALLENGE");
        Unique(hello);
        var challenge = hello.GetProperty("challenge").GetString();
        var owner = hello.GetProperty("ownershipId").GetString();
        Require(hello.GetProperty("deviceId").GetString() == id && FcsAccess.Hex(challenge, 32) &&
            (owner == "" || FcsAccess.Hex(owner, 32)));
        var legacy = hello.GetProperty("clearRequired").GetBoolean();
        var resetPin = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes($"{id}\n{owner}\n{legacy}"))).ToLowerInvariant();
        if (operation == "usb.clear")
        {
            if ((!legacy && owner == "") || args.GetProperty("resetPin").GetString() != resetPin ||
                !ping.GetProperty("operations").EnumerateArray().Any(x => x.GetString() == "ownership.clear")) return new("changed");
            var frame = Call(exchange, id, "ownership.clear", new { deviceId = id, challenge, confirm = "ERASE " + id }, null);
            var cleared = frame.GetProperty("extensions").GetProperty("fcs.access");
            Require(cleared.GetProperty("cleared").GetBoolean());
            var nameIndex = NameIndex(cleared);
            if (!cleared.TryGetProperty("apSsid", out var ssidField))
            {
                Require(nameIndex == 0 && !cleared.TryGetProperty("setupPassword", out _));
                return new("cleared");
            }
            var ssid = ssidField.GetString();
            Require(ValidSetupName(id, ssid, nameIndex));
            var secret = cleared.GetProperty("setupPassword").GetString();
            Require(ValidSetupPassword(secret));
            return new("cleared", ApSsid: ssid, SetupPassword: secret, NameIndex: nameIndex);
        }
        if (legacy) return new("legacy", ResetPin: resetPin);
        if (owner == "")
        {
            var folder = Path.Combine(directory, "access");
            var name = id + ".json";
            FcsScope? previous = null;
            if (Path.Exists(Path.Combine(folder, name)))
            {
                if (operation == "usb.probe")
                    return new("stale", ReclaimPin: ReclaimCandidate(directory, id, out _));
                if (reclaimPin == null) return new("stale");
                if (ReclaimCandidate(directory, id, out previous) != reclaimPin) return new("changed");
            }
            else if (reclaimPin != null) return new("changed");
            if (operation != "usb.claim") return new("empty");
            var sent = false;
            try
            {
                Save(folder, name, false, () =>
                {
                    sent = true;
                    var grant = Grant(exchange, id, challenge!);
                    owner = grant.GetProperty("ownershipId").GetString();
                    if (previous != null)
                        Require(owner != previous.OwnershipId && grant.GetProperty("readerId").GetString() != previous.ReaderId);
                    return grant;
                }, reclaimPin);
            }
            catch (Exception e) when (Recoverable(e)) { return new(sent ? "uncertain" : "storage"); }
        }
        else if (operation == "usb.claim") return new("changed");
        var local = FcsAccess.Current(directory, id);
        if (local is null || local.OwnershipId != owner) return new("foreign", ResetPin: resetPin);
        if (!local.ControlAllowed) return new("reader");
        FcsAccess access;
        bool? discovery;
        try { access = Verify(exchange, directory, id, owner!, out discovery); }
        catch (Exception e) when (Recoverable(e)) { return new("unverified", ResetPin: resetPin); }
        if (operation is "usb.mobile" or "usb.discovery" or "usb.gateway")
        {
            var scope = access.Scope;
            if (scope.OwnershipId != args.GetProperty("ownershipId").GetString() ||
                scope.ReaderId != args.GetProperty("readerId").GetString()) return new("changed");
            if (operation == "usb.gateway")
            {
                var action = args.GetProperty("action").GetString();
                var frame = Call(exchange, id, "ownership.gateway", new { deviceId = id, action }, access);
                var details = frame.GetProperty("extensions").GetProperty("fcs.access");
                var name = details.GetProperty("gatewaySsid").GetString();
                var enabled = details.GetProperty("gatewayEnabled").GetBoolean();
                var active = details.GetProperty("gatewayActive").GetBoolean();
                var nameIndex = NameIndex(details);
                Require(name == SetupName(id, scope.OwnershipId, nameIndex) && access.SameOwner(FcsAccess.Load(directory, id, usb: true)));
                // A setter may receive the full firmware reply. Do not pass a
                // password to the browser unless the owner requested display.
                var password = action == "show" ? details.GetProperty("gatewayPassword").GetString() : null;
                if (action == "show") Require(FcsAccess.Hex(password, 20));
                return new("gateway", GatewaySsid: name, GatewayEnabled: enabled,
                    GatewayActive: active, GatewayPassword: password, NameIndex: nameIndex);
            }
            if (operation == "usb.discovery")
            {
                var enabled = args.GetProperty("enabled").GetBoolean();
                if (!discovery.HasValue || discovery == enabled) return new("changed");
                Call(exchange, id, "ownership.discovery", new { deviceId = id, enabled }, access);
                var verified = Verify(exchange, directory, id, owner!, out var current);
                Require(scope == verified.Scope && current == enabled);
                return new("owner", scope.OwnershipId, scope.ReaderId, current, resetPin);
            }
            if (!HasLight(exchange, id, access)) return new("noLight");
            return MobileConfig(directory, id, access);
        }
        return new("owner", access.Scope.OwnershipId, access.Scope.ReaderId, discovery,
            operation == "usb.claim" ? null : resetPin);
    }

    private static FcsPairingResult MobileConfig(string directory, string id, FcsAccess access)
    {
        Save(directory, "mobile-quick.json", true, () =>
        {
            Require(access.SameOwner(FcsAccess.Load(directory, id, usb: true)));
            return JsonSerializer.SerializeToElement(new
            {
                name = "FCS Gateway", treeWithManager = false,
                signals = new[] { new { deviceId = id, sensorId = "ambient-01", signalId = "illuminance",
                    name = "光照", unit = "lx", valueType = "number", ownershipId = access.Scope.OwnershipId,
                    readerId = access.Scope.ReaderId, allowUpload = false } }
            });
        });
        return new("mobile");
    }

    // This function never accepts a destination URL, path, or transport from
    // the browser. The registry supplies a signed GET to its discovered LAN peer.
    internal static async Task<FcsPairingResult> LanAsync(string directory, string id, string operation, JsonElement args,
        Func<FcsAccess,string,Task<JsonElement>> get)
    {
        Require(FcsAccess.Protected(id));
        Unique(args);
        FcsAccess access;
        JsonElement grant = default;
        var folder = Path.Combine(directory, "access");
        var file = id + ".json";
        var existing = Path.Exists(Path.Combine(folder, file));
        if (operation == "access.import")
        {
            Require(args.EnumerateObject().Count() == 1 && args.GetProperty("content").GetString() is { Length: > 0 and <= 1024 });
            using var doc = JsonDocument.Parse(args.GetProperty("content").GetString()!, new JsonDocumentOptions { MaxDepth = 3 });
            grant = doc.RootElement.Clone();
            Unique(grant);
            access = FcsAccess.ImportOwner(id, grant);
            if (existing && !access.SameOwner(FcsAccess.Load(directory, id))) return new("stale");
        }
        else
        {
            Require(operation == "access.mobile" && args.EnumerateObject().Count() == 2);
            access = FcsAccess.Load(directory, id, usb: true) ?? throw Invalid();
            if (access.Scope.OwnershipId != args.GetProperty("ownershipId").GetString() ||
                access.Scope.ReaderId != args.GetProperty("readerId").GetString()) return new("changed");
        }
        var info = FcsNode.Validate(await get(access, "/v2/node"), id);
        Unique(info);
        var meta = info.GetProperty("extensions").GetProperty("fcs.access");
        Require(info.GetProperty("ok").GetBoolean() && meta.GetProperty("ownershipId").GetString() == access.Scope.OwnershipId &&
            meta.GetProperty("readerId").GetString() == access.Scope.ReaderId && meta.GetProperty("controlAllowed").GetBoolean() &&
            meta.GetProperty("uploadAllowed").GetBoolean() == access.Scope.UploadAllowed);
        if (operation == "access.import")
        {
            if (!existing) Save(folder, file, false, () => grant);
            Require(access.SameOwner(FcsAccess.Load(directory, id, usb: true)));
            return new("imported", access.Scope.OwnershipId, access.Scope.ReaderId);
        }
        var data = FcsNode.Validate(await get(access, "/v2/data?sensorId=ambient-01&signalId=illuminance"), id);
        Unique(data);
        Require(data.GetProperty("ok").GetBoolean());
        var row = data.GetProperty("data").EnumerateArray().Single();
        if (row.GetProperty("sensorId").GetString() != "ambient-01" || row.GetProperty("signalId").GetString() != "illuminance" ||
            row.GetProperty("unit").GetString() != "lx" || row.GetProperty("valueType").GetString() != "number" ||
            !row.GetProperty("valid").GetBoolean() || !row.GetProperty("fresh").GetBoolean() || !access.Scope.Matches(row)) return new("noLight");
        return MobileConfig(directory, id, access);
    }

    internal static bool Recoverable(Exception error) => error is IOException or InvalidDataException or
        UnauthorizedAccessException or System.Security.SecurityException or JsonException or FormatException or
        InvalidOperationException or KeyNotFoundException or TimeoutException or ArgumentException or NotSupportedException;
}
