using System.Net;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace FluentControl.Services;

internal sealed record OnlineProfile(Guid Id, int Revision, string Title, string Author, string Models, bool Draft);
internal sealed record ProfilePage(List<OnlineProfile> Items, bool HasMore);

internal sealed class DesktopExchange
{
    private static readonly HttpClient Site = new(new HttpClientHandler { AllowAutoRedirect = false, UseCookies = false })
    { Timeout = TimeSpan.FromSeconds(25) };
    private static readonly UTF8Encoding Utf8 = new(false, true);
    private readonly HttpClient client;
    private readonly Action<HttpRequestMessage> authorize;
    private readonly Action<HttpRequestMessage> clear;
    private readonly DesktopSession? session;

    internal DesktopExchange(DesktopSession session)
    {
        this.session = session;
        client = Site;
        authorize = session.Authorize;
        clear = request => session.ClearIfCurrent(request);
    }
    internal DesktopExchange(HttpClient client, Action<HttpRequestMessage> authorize, Action clear)
    {
        this.client = client;
        this.authorize = authorize;
        this.clear = _ => clear();
    }

    internal async Task<ProfilePage> ListAsync(bool mine, string query, string model, int page, CancellationToken ct)
    {
        if (page is < 1 or > 1000 || query.Length > 120 || model.Length > 128) throw new ArgumentException();
        var path = mine ? "desktop/profiles" : "v2/profiles";
        var json = await RequestAsync($"{path}?page={page}&q={Uri.EscapeDataString(query)}&modelId={Uri.EscapeDataString(model)}", null, ct);
        using var document = JsonDocument.Parse(json);
        var root = document.RootElement;
        var cards = root.GetProperty("items");
        if (cards.GetArrayLength() > 12 || root.GetProperty("page").GetInt32() != page) throw new InvalidDataException();
        var result = new List<OnlineProfile>();
        foreach (var card in cards.EnumerateArray())
        {
            var id = card.GetProperty("id").GetGuid();
            var revision = card.GetProperty("revision").GetInt32();
            var title = card.GetProperty("title").GetString();
            var visibility = card.GetProperty("visibility").GetString();
            if (id == Guid.Empty || revision < 1 || string.IsNullOrWhiteSpace(title) || title.Length > 80 ||
                !(visibility == "public" || mine && visibility == "draft")) throw new InvalidDataException();
            var models = card.GetProperty("models").EnumerateArray().Take(3)
                .Select(m => m.GetProperty("modelName").GetString() is { Length: > 0 } name ? name : m.GetProperty("modelId").GetString());
            result.Add(new(id, revision, title, mine ? "" : card.GetProperty("author").GetString() ?? "",
                string.Join(" · ", models), visibility == "draft"));
        }
        return new(result, page < 1000 && root.GetProperty("hasMore").GetBoolean());
    }

    internal async Task<SharedProfileBundle> DownloadAsync(bool mine, OnlineProfile card, CancellationToken ct)
    {
        var path = mine ? "desktop/profiles" : "v2/profiles";
        var json = await RequestAsync($"{path}/{card.Id:D}?revision={card.Revision}&compact=1", null, ct);
        return ProfileExchange.ParseBundle(json);
    }

    // A link shared by another desktop user is also a website preview. Read
    // its public JSON directly, without sending account credentials.
    internal static Uri ResolveImportLink(Uri uri)
    {
        const string prefix = "https://fctrl.app/profiles/";
        if (uri.IsAbsoluteUri && uri.AbsoluteUri.StartsWith(prefix, StringComparison.Ordinal) &&
            Guid.TryParseExact(uri.AbsoluteUri[prefix.Length..].TrimEnd('/'), "D", out var id))
            return new Uri($"https://fctrl.app/api/v2/profiles/{id:D}?compact=1");
        return uri;
    }

    internal static string Publication(SharedProfileBundle bundle, bool publish)
    {
        // The portable allowlist is the same as local export. Reject paths in free text too.
        var json = ProfileExchange.SerializeBundle(bundle);
        using var doc = JsonDocument.Parse(json);
        CheckText(doc.RootElement);
        var body = JsonSerializer.Serialize(new { title = bundle.Name, visibility = publish ? "public" : "draft", bundle = doc.RootElement },
            new JsonSerializerOptions { Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping });
        return body;
    }

    private static void CheckText(JsonElement value)
    {
        switch (value.ValueKind)
        {
            case JsonValueKind.String:
                if (Regex.IsMatch(value.GetString()!, @"(?:[A-Za-z]:[\\/]|\\\\|file://|(?:DISPLAY|MONITOR)[#\\][A-Z0-9]{7}[#\\])", RegexOptions.IgnoreCase))
                    throw new InvalidDataException();
                break;
            case JsonValueKind.Object:
                foreach (var p in value.EnumerateObject()) CheckText(p.Value);
                break;
            case JsonValueKind.Array:
                foreach (var child in value.EnumerateArray()) CheckText(child);
                break;
        }
    }

    internal Task<Guid> ShareAsync(string publication, CancellationToken ct) => CreateAsync("desktop/profiles", publication, ct);

    internal Task<Guid> ReportAsync(string json, CancellationToken ct)
    {
        using var doc = JsonDocument.Parse(json);
        var report = doc.RootElement;
        if (report.GetProperty("simulated").GetBoolean() || report.GetProperty("includesRawCapabilities").GetBoolean() ||
            report.GetProperty("baseline").TryGetProperty("rawCapabilities", out _) ||
            report.GetProperty("observations").EnumerateArray().Any(o => o.GetProperty("snapshot").TryGetProperty("rawCapabilities", out _)))
            throw new InvalidDataException();
        CheckText(report);
        return CreateAsync("desktop/adapter-reports", json, ct);
    }

    private async Task<Guid> CreateAsync(string path, string body, CancellationToken ct)
    {
        if (Utf8.GetByteCount(body) > ProfileExchange.MaxBytes + 8192) throw new InvalidDataException();
        var result = await RequestAsync(path, body, ct);
        using var doc = JsonDocument.Parse(result);
        return doc.RootElement.GetProperty("id").GetGuid();
    }

    // Only the fixed desktop routes receive the token. Community reads, user-entered URLs and
    // ordinary downloads never use this client's credentials. No automatic retries on writes.
    private async Task<string> RequestAsync(string path, string? body, CancellationToken ct)
    {
        using var request = new HttpRequestMessage(body is null ? HttpMethod.Get : HttpMethod.Post, "https://fctrl.app/api/" + path);
        if (body is not null) request.Content = new StringContent(body, Utf8, "application/json");
        bool personal = path.StartsWith("desktop/", StringComparison.Ordinal);
        if (personal)
        {
            if (session != null && !await session.EnsureActiveAsync(ct)) throw new UnauthorizedAccessException();
            authorize(request);
        }
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(25));
        using var response = await client.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, timeout.Token);
        if (personal && (response.StatusCode == HttpStatusCode.Unauthorized || (int)response.StatusCode == 428)) clear(request);
        response.EnsureSuccessStatusCode();
        if (response.Content.Headers.ContentType?.MediaType != "application/json" ||
            response.Content.Headers.ContentLength > ProfileExchange.MaxBytes) throw new InvalidDataException();
        await using var stream = await response.Content.ReadAsStreamAsync(timeout.Token);
        using var output = new MemoryStream();
        var buffer = new byte[16384];
        while (await stream.ReadAsync(buffer.AsMemory(), timeout.Token) is var count && count > 0)
        {
            if (output.Length + count > ProfileExchange.MaxBytes) throw new InvalidDataException();
            output.Write(buffer, 0, count);
        }
        return Utf8.GetString(output.ToArray());
    }
}
