using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.Json;

// Only a verified primary reader can prepare an invitation. This record, never
// the grant or a raw USB frame, is returned through the manager pipe.
internal sealed record FcsPairingResult(string State, string? OwnershipId = null, string? ReaderId = null,
    bool? DiscoveryEnabled = null, string? ResetPin = null, string? ApSsid = null, string? SetupPassword = null,
    string? ClaimCode = null)
{
    public override string ToString() => State;
}

internal static class FcsPairing
{
    internal delegate JsonElement Exchange(string command, string? payload = null, FcsAccess? access = null);

    private static InvalidDataException Invalid() => new("Unable to verify local C3 ownership.");
    private static void Require(bool condition) { if (!condition) throw Invalid(); }

    // A display name only. Neither the SSID nor this hash authorizes a request.
    internal static string SetupName(string id)
    {
        Require(FcsAccess.Protected(id));
        static string Pair(int n) => string.Concat("BCDFGHJKMNPRSTWY"[n >> 2], "AEOU"[n & 3]);
        const string alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ";
        var d = SHA256.HashData(Encoding.ASCII.GetBytes(id));
        int i = d[0] & 63, j = d[4] & 63;
        if (i == j) j = (j + 1) & 63;
        return $"FC-{Pair(i)}-{alphabet[d[1] & 31]}{alphabet[d[2] & 31]}{alphabet[d[3] & 31]}-{Pair(j)}";
    }

    internal static bool ValidSetupName(string id, string? name) =>
        FcsAccess.Protected(id) && (name == SetupName(id) || name == "FCS-" + id[^6..]);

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

    // Reserve and flush a private file before requesting the one-time grant.
    // No replacement of existing credentials, even if the board has been reset.
    private static void Save(string directory, string name, bool replace, Func<JsonElement> obtain)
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
        if (Path.Exists(path)) Require(replace && (File.GetAttributes(path) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) == 0);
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
            File.Move(temp, path, replace);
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
        switch (operation)
        {
            case "usb.probe":
                Require(args.ValueKind == JsonValueKind.Undefined);
                break;
            case "usb.claim":
                Require(args.EnumerateObject().Count() == 1 && args.GetProperty("confirm").GetString() == "CLAIM " + id);
                break;
            case "usb.clear":
                Require(args.EnumerateObject().Count() == 2 && args.GetProperty("confirm").GetString() == "ERASE " + id &&
                    FcsAccess.Hex(args.GetProperty("resetPin").GetString(), 64));
                break;
            case "usb.mobile":
            case "usb.discovery":
                Require(args.EnumerateObject().Count() == (operation == "usb.mobile" ? 2 : 3) &&
                    FcsAccess.Hex(args.GetProperty("ownershipId").GetString(), 32) && FcsAccess.Hex(args.GetProperty("readerId").GetString(), 32));
                if (operation == "usb.discovery") Require(args.GetProperty("enabled").ValueKind is JsonValueKind.True or JsonValueKind.False);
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
            if (!cleared.TryGetProperty("apSsid", out var ssidField))
            {
                Require(!cleared.TryGetProperty("setupPassword", out _) && !cleared.TryGetProperty("claimCode", out _));
                return new("cleared");
            }
            var ssid = ssidField.GetString();
            Require(ValidSetupName(id, ssid));
            var secret = cleared.GetProperty("setupPassword").GetString();
            Require(FcsAccess.Hex(secret, 32));
            string? code = null;
            if (cleared.TryGetProperty("claimCode", out var codeField))
            {
                code = codeField.GetString();
                Require(code is { Length: 8 } && code.All(char.IsAsciiDigit));
            }
            else Require(ssid == "FCS-" + id[^6..]);
            return new("cleared", ApSsid: ssid, SetupPassword: secret, ClaimCode: code);
        }
        if (legacy) return new("legacy", ResetPin: resetPin);
        if (owner == "")
        {
            var folder = Path.Combine(directory, "access");
            var name = id + ".json";
            if (Path.Exists(Path.Combine(folder, name))) return new("stale");
            if (operation != "usb.claim") return new("empty");
            var sent = false;
            try
            {
                Save(folder, name, false, () =>
                {
                    sent = true;
                    var grant = Grant(exchange, id, challenge!);
                    owner = grant.GetProperty("ownershipId").GetString();
                    return grant;
                });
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
        if (operation is "usb.mobile" or "usb.discovery")
        {
            var scope = access.Scope;
            if (scope.OwnershipId != args.GetProperty("ownershipId").GetString() ||
                scope.ReaderId != args.GetProperty("readerId").GetString()) return new("changed");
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
