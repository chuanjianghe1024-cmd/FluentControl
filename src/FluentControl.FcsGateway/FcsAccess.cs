using System.Net.Http;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

// A caller can restrict a node request to a specific binding. These public
// identifiers confer no rights and must never replace local credentials.
internal sealed record FcsPin(string OwnershipId, string ReaderId)
{
    internal static FcsPin? Parse(JsonElement request, string operation, string deviceId)
    {
        var hasOwner = request.TryGetProperty("expectedOwnershipId", out var owner);
        var hasReader = request.TryGetProperty("expectedReaderId", out var reader);
        if (!hasOwner && !hasReader) return null;
        if (operation != "node.request" || !FcsAccess.Protected(deviceId) ||
            owner.ValueKind != JsonValueKind.String || reader.ValueKind != JsonValueKind.String ||
            !FcsAccess.Hex(owner.GetString(), 32) || !FcsAccess.Hex(reader.GetString(), 32))
            throw new InvalidDataException("Expected a complete C3 authorization binding.");
        return new(owner.GetString()!, reader.GetString()!);
    }

    internal void Require(FcsScope? scope)
    {
        if (scope == null || OwnershipId != scope.OwnershipId || ReaderId != scope.ReaderId)
            throw new InvalidDataException("Device authorization changed.");
    }
}

// Safe to retain with a sample or a history entry. Never retain the keys with it.
internal sealed record FcsScope(string OwnershipId, string ReaderId, bool UploadAllowed, bool ControlAllowed)
{
    internal bool StorageAllowed => ControlAllowed || UploadAllowed;
    internal bool Matches(JsonElement value) =>
        value.TryGetProperty("extensions", out var metadata) && metadata.ValueKind == JsonValueKind.Object &&
        metadata.TryGetProperty("fcs.observation", out var stamp) && stamp.ValueKind == JsonValueKind.Object &&
        stamp.TryGetProperty("ownershipId", out var ownership) && ownership.GetString() == OwnershipId &&
        stamp.TryGetProperty("readerId", out var reader) && reader.GetString() == ReaderId &&
        stamp.TryGetProperty("controlAllowed", out var control) && control.GetBoolean() == ControlAllowed &&
        stamp.TryGetProperty("uploadAllowed", out var permission) && permission.GetBoolean() == UploadAllowed;
}

// Provisioning and transfer are never triggered by discovery. Physical C3s must
// be explicitly paired even when an older endpoint would permit anonymous reads.
internal sealed class FcsAccess
{
    // Discovery and subscriptions share one short cooldown for a rejected reader.
    // A freshly issued grant can reconnect immediately.
    private static readonly System.Collections.Concurrent.ConcurrentDictionary<string, (FcsScope Scope, long Until)> Rejected = new();
    private readonly byte[] readKey;
    private readonly byte[]? ownerKey;
    private readonly string id;
    internal readonly FcsScope Scope;

    private FcsAccess(string deviceId, FcsScope scope, string read, string? owner)
    {
        id = deviceId;
        Scope = scope;
        readKey = Convert.FromHexString(read);
        ownerKey = owner == null ? null : Convert.FromHexString(owner);
    }

    internal static FcsAccess ImportOwner(string id, JsonElement grant)
    {
        var epoch = grant.GetProperty("ownershipId").GetString();
        var reader = grant.GetProperty("readerId").GetString();
        var owner = grant.GetProperty("ownerKey").GetString();
        var read = grant.GetProperty("readKey").GetString();
        if (!Protected(id) || grant.EnumerateObject().Count() != 7 || grant.GetProperty("version").GetInt32() != 1 ||
            grant.GetProperty("deviceId").GetString() != id || grant.GetProperty("upload").ValueKind != JsonValueKind.False ||
            !Hex(epoch, 32) || !Hex(reader, 32) || !Hex(owner, 64) || !Hex(read, 64) || owner == read) throw Denied();
        return new(id, new(epoch!, reader!, false, true), read!, owner);
    }

    internal bool SameOwner(FcsAccess? other) =>
        other != null && id == other.id && Scope == other.Scope && ownerKey != null && other.ownerKey != null &&
        CryptographicOperations.FixedTimeEquals(readKey, other.readKey) &&
        CryptographicOperations.FixedTimeEquals(ownerKey, other.ownerKey);

    internal static bool Hex(string? text, int size) => text?.Length == size &&
        text.All(c => c is >= 'a' and <= 'f' or >= '0' and <= '9');
    internal static bool Protected(string id) => id.StartsWith("c3-bh1750-", StringComparison.Ordinal)
        && Hex(id["c3-bh1750-".Length..], 12);

    private static InvalidDataException Denied() => new("Missing, mismatched or rejected physical device authorization.");

    private void CheckStatus(HttpResponseMessage response)
    {
        if (response.StatusCode != System.Net.HttpStatusCode.Forbidden) return;
        Rejected[id] = (Scope, Environment.TickCount64 + 30000);
        throw Denied();
    }

    internal static FcsAccess? Load(string directory, string id, bool usb = false)
    {
        if (!Protected(id)) return null;
        var folder = Path.Combine(directory, "access");
        var path = Path.Combine(folder, id + ".json");
        try
        {
            var file = new FileInfo(path);
            if (!file.Exists || file.Length is <= 0 or > 2048 ||
                (file.Attributes & FileAttributes.ReparsePoint) != 0 ||
                (File.GetAttributes(folder) & FileAttributes.ReparsePoint) != 0) throw Denied();
            if (!OperatingSystem.IsWindows() &&
                ((File.GetUnixFileMode(path) | File.GetUnixFileMode(folder)) &
                  (UnixFileMode.GroupRead | UnixFileMode.GroupWrite | UnixFileMode.GroupExecute |
                   UnixFileMode.OtherRead | UnixFileMode.OtherWrite | UnixFileMode.OtherExecute)) != 0)
                throw Denied();
            using var doc = JsonDocument.Parse(File.ReadAllBytes(path), new JsonDocumentOptions { MaxDepth = 3 });
            var root = doc.RootElement;
            var names = new HashSet<string>(StringComparer.Ordinal);
            foreach (var p in root.EnumerateObject())
                if (p.Name is not ("version" or "deviceId" or "ownershipId" or "readerId" or "readKey" or "upload" or "ownerKey")
                    || !names.Add(p.Name)) throw Denied();
            var epoch = root.GetProperty("ownershipId").GetString();
            var reader = root.GetProperty("readerId").GetString();
            var key = root.GetProperty("readKey").GetString();
            var owner = root.TryGetProperty("ownerKey", out var o) ? o.GetString() : null;
            if (root.GetProperty("version").GetInt32() != 1 || root.GetProperty("deviceId").GetString() != id ||
                !Hex(epoch, 32) || !Hex(reader, 32) || !Hex(key, 64) ||
                (usb || names.Contains("ownerKey")) && !Hex(owner, 64)) throw Denied();
            var upload = root.GetProperty("upload").GetBoolean();
            return new(id, new(epoch!, reader!, upload, owner != null), key!, owner);
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or JsonException or
            InvalidOperationException or KeyNotFoundException or FormatException or OverflowException)
        { throw Denied(); }
    }

    internal static FcsScope? Current(string directory, string id)
    {
        try { return Load(directory, id)?.Scope; }
        catch (InvalidDataException) { return null; }
    }

    private string Challenge(JsonElement response)
    {
        if (response.ValueKind != JsonValueKind.Object ||
            !response.TryGetProperty("deviceId", out var d) || d.GetString() != id ||
            !response.TryGetProperty("ownershipId", out var o) || o.GetString() != Scope.OwnershipId ||
            !response.TryGetProperty("challenge", out var c) || !Hex(c.GetString(), 32)) throw Denied();
        return c.GetString()!;
    }

    private static string Mac(byte[] key, string text) =>
        Convert.ToHexString(HMACSHA256.HashData(key, Encoding.UTF8.GetBytes(text))).ToLowerInvariant();

    internal string UsbPayload(JsonElement hello, string requestId, string command, string payload,
        string directory, FcsPin? expected = null)
    {
        if (ownerKey == null) throw Denied();
        var nonce = Challenge(hello);
        // The serial queue and challenge may have outlived the originating
        // grant. Never switch credentials on an already authorized operation.
        expected?.Require(Scope);
        var current = Load(directory, id, usb: true);
        if (current?.ownerKey == null || current.Scope != Scope ||
            !CryptographicOperations.FixedTimeEquals(current.ownerKey, ownerKey) ||
            !CryptographicOperations.FixedTimeEquals(current.readKey, readKey)) throw Denied();
        var proof = Mac(ownerKey, $"USB\n{id}\n{Scope.OwnershipId}\n{nonce}\n{requestId}\n{command}\n{payload}");
        return $"@{nonce}:{proof}:{payload}";
    }

    private static async Task<byte[]> ReadAsync(HttpResponseMessage response, int limit, CancellationToken cancel)
    {
        if (response.Content.Headers.ContentLength > limit) throw new InvalidDataException("Node reply too large.");
        await using var stream = await response.Content.ReadAsStreamAsync(cancel);
        using var bytes = new MemoryStream();
        var chunk = new byte[2048];
        int count;
        while ((count = await stream.ReadAsync(chunk, cancel)) > 0)
        {
            if (bytes.Length + count > limit) throw new InvalidDataException("Node reply too large.");
            bytes.Write(chunk, 0, count);
        }
        return bytes.ToArray();
    }

    // The server challenge prevents request replay. The independent client
    // nonce also binds the exact response bytes to this read, including after a reset.
    internal static async Task<JsonElement> GetAsync(HttpClient client, string ip, string deviceId, string path,
        FcsAccess? access, CancellationToken cancel, int limit = 65536, bool allowFault = false)
    {
        var origin = $"http://{ip}:8766";
        using var request = new HttpRequestMessage(HttpMethod.Get, origin + path);
        string? replyPrefix = null;
        if (Protected(deviceId))
        {
            if (access == null || access.id != deviceId) throw Denied();
            if (Rejected.TryGetValue(deviceId, out var old) && old.Scope == access.Scope &&
                old.Until > Environment.TickCount64) throw Denied();
            using var challenge = await client.GetAsync(origin + "/v2/challenge", HttpCompletionOption.ResponseHeadersRead, cancel);
            access.CheckStatus(challenge);
            if (challenge.StatusCode != System.Net.HttpStatusCode.OK) throw Denied();
            using var doc = JsonDocument.Parse(await ReadAsync(challenge, 1024, cancel));
            var nonce = access.Challenge(doc.RootElement);
            var clientNonce = Convert.ToHexString(RandomNumberGenerator.GetBytes(16)).ToLowerInvariant();
            var scope = access.Scope;
            request.Headers.Add("X-FCS-Reader", scope.ReaderId);
            request.Headers.Add("X-FCS-Challenge", nonce);
            request.Headers.Add("X-FCS-Nonce", clientNonce);
            request.Headers.Add("X-FCS-Proof", Mac(access.readKey,
                $"GET\n{deviceId}\n{scope.OwnershipId}\n{scope.ReaderId}\n{nonce}\n{path}\n{clientNonce}"));
            replyPrefix = $"OK\n{nonce}\n{clientNonce}\n";
        }
        using var response = await client.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, cancel);
        access?.CheckStatus(response);
        if (!response.IsSuccessStatusCode && (!allowFault || response.StatusCode != System.Net.HttpStatusCode.BadRequest))
            throw Denied();
        var body = await ReadAsync(response, limit, cancel);
        if (replyPrefix != null)
        {
            if (response.StatusCode != System.Net.HttpStatusCode.OK ||
                !response.Headers.TryGetValues("X-FCS-Proof", out var proofs)) throw Denied();
            var proof = proofs.ToArray();
            if (proof.Length != 1 || !Hex(proof[0], 64)) throw Denied();
            using var mac = IncrementalHash.CreateHMAC(HashAlgorithmName.SHA256, access!.readKey);
            mac.AppendData(Encoding.UTF8.GetBytes(replyPrefix));
            mac.AppendData(body);
            if (!CryptographicOperations.FixedTimeEquals(mac.GetHashAndReset(), Convert.FromHexString(proof[0]))) throw Denied();
        }
        using var parsed = JsonDocument.Parse(body, new JsonDocumentOptions { MaxDepth = 16 });
        if (!response.IsSuccessStatusCode && parsed.RootElement.GetProperty("ok").GetBoolean()) throw Denied();
        return parsed.RootElement.Clone();
    }
}
