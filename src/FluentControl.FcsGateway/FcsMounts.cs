using System.Text.Json;
using System.Text.Json.Nodes;

// Local display data only. The producer grant remains the sole source of signal permissions.
internal static class FcsMounts
{
    private sealed record Mount(string AdapterId, string GatewayId, string ParentId, string Name, string Location, string Status);
    private sealed record Snapshot(string Root, DateTimeOffset UpdatedUtc, Mount[] Mounts);

    public static object[] Read(string directory, string gatewayId, JsonArray devices)
    {
        // Reconcile the worker's last report with current grants. Snapshot() includes
        // enabled adapters even before the first sample, and omits revoked grants.
        var mounted = devices.Where(d => d?["adapterKind"]?.GetValue<string>() == "gateway").ToArray();
        var granted = mounted.Select(d => d!["adapterId"]!.GetValue<string>()).ToHashSet(StringComparer.Ordinal);
        var online = new HashSet<string>(StringComparer.Ordinal) { gatewayId };
        var reachable = new HashSet<string>(StringComparer.Ordinal);
        var rows = new List<object>();
        foreach (var m in ReadState(directory, gatewayId))
        {
            if (!granted.Contains(m.AdapterId)) continue;
            var status = online.Contains(m.ParentId) ? m.Status : "unknown";
            if (status == "online")
            {
                online.Add(m.GatewayId);
                reachable.Add(m.AdapterId);
            }
            rows.Add(m with { Status = status });
        }
        // Only modify the manager projection, never the source inventory or grants.
        foreach (var d in mounted)
            if (!reachable.Contains(d!["adapterId"]!.GetValue<string>())) d!["status"] = "unknown";
        return rows.ToArray();
    }

    private static Mount[] ReadState(string directory, string gatewayId)
    {
        try
        {
            var path = Path.Combine(directory, "mounts-state.json");
            if (!File.Exists(path)) return [];
            using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete);
            if (stream.Length is < 2 or > 32768) return [];
            var state = JsonSerializer.Deserialize<Snapshot>(stream, FcsAdapters.Json);
            if (state?.Root != gatewayId || state.Mounts is not { Length: <= 16 }) return [];
            var age = DateTimeOffset.UtcNow - state.UpdatedUtc;
            var stale = age.TotalSeconds is < -1 or > 15;
            var depths = new Dictionary<string, int>(StringComparer.Ordinal) { [gatewayId] = 0 };
            var grants = new HashSet<string>(StringComparer.Ordinal);
            var rows = new List<Mount>();
            foreach (var m in state.Mounts)
            {
                if (m is null || string.IsNullOrEmpty(m.ParentId) || !depths.TryGetValue(m.ParentId, out var depth) ||
                    depth >= 4 || string.IsNullOrEmpty(m.AdapterId) || !FcsNode.ValidId(m.AdapterId) || !grants.Add(m.AdapterId) ||
                    string.IsNullOrEmpty(m.GatewayId) || !FcsNode.ValidId(m.GatewayId) || depths.ContainsKey(m.GatewayId) ||
                    m.Name is not { Length: > 0 and <= 64 } || m.Name.Any(char.IsControl) ||
                    m.Location is not { Length: <= 128 } || m.Location.Any(char.IsControl) ||
                    m.Status is not ("online" or "offline" or "unknown")) return [];
                rows.Add(stale ? m with { Status = "unknown" } : m);
                depths.Add(m.GatewayId, depth + 1);
            }
            return rows.ToArray();
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
        { return []; }
    }
}
