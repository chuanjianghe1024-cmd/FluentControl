using System.Text.Json;

// Local display data only. The producer grant remains the sole source of signal permissions.
internal static class FcsMounts
{
    private sealed record Mount(string AdapterId, string GatewayId, string ParentId, string Name, string Location, string Status);
    private sealed record Snapshot(string Root, DateTimeOffset UpdatedUtc, Mount[] Mounts);

    public static object Read(string directory, string gatewayId)
    {
        try
        {
            var path = Path.Combine(directory, "mounts-state.json");
            if (!File.Exists(path)) return Array.Empty<object>();
            using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete);
            if (stream.Length is < 2 or > 32768) return Array.Empty<object>();
            var state = JsonSerializer.Deserialize<Snapshot>(stream, FcsAdapters.Json);
            if (state?.Root != gatewayId || state.Mounts is not { Length: <= 16 }) return Array.Empty<object>();
            var age = DateTimeOffset.UtcNow - state.UpdatedUtc;
            var stale = age.TotalSeconds is < -1 or > 15;
            var parents = new Dictionary<string, (bool Online, int Depth)>(StringComparer.Ordinal) { [gatewayId] = (true, 0) };
            var grants = new HashSet<string>(StringComparer.Ordinal);
            var rows = new List<Mount>();
            foreach (var m in state.Mounts)
            {
                if (m is null || string.IsNullOrEmpty(m.ParentId) || !parents.TryGetValue(m.ParentId, out var parent) ||
                    parent.Depth >= 4 || string.IsNullOrEmpty(m.AdapterId) || !FcsNode.ValidId(m.AdapterId) || !grants.Add(m.AdapterId) ||
                    string.IsNullOrEmpty(m.GatewayId) || !FcsNode.ValidId(m.GatewayId) || parents.ContainsKey(m.GatewayId) ||
                    m.Name is not { Length: > 0 and <= 64 } || m.Name.Any(char.IsControl) ||
                    m.Location is not { Length: <= 128 } || m.Location.Any(char.IsControl) ||
                    m.Status is not ("online" or "offline" or "unknown")) return Array.Empty<object>();
                var status = stale || !parent.Online ? "unknown" : m.Status;
                rows.Add(m with { Status = status });
                parents.Add(m.GatewayId, (status == "online", parent.Depth + 1));
            }
            return rows;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
        { return Array.Empty<object>(); }
    }
}
