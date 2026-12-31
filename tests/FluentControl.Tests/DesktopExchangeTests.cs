using System.Net;
using System.Text;
using System.Text.Json;
using FluentControl.Services;

internal static class DesktopExchangeTests
{
    private sealed class Fixture : HttpMessageHandler
    {
        internal string Response = "";
        internal string? Body;
        internal Uri? Uri;
        internal HttpStatusCode Status = HttpStatusCode.OK;
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            Uri = request.RequestUri!;
            Check(Uri.Scheme == "https" && Uri.Host == "fctrl.app" && Uri.IsDefaultPort, "Only the configured website.");
            Check(request.Headers.Contains("Authorization") == Uri.AbsolutePath.StartsWith("/api/desktop/"), "Do not authorize public endpoints.");
            Body = request.Content == null ? null : await request.Content.ReadAsStringAsync(ct);
            return new(Status) { Content = new StringContent(Response, Encoding.UTF8, "application/json") };
        }
    }
    private static void Check(bool ok, string message) { if (!ok) throw new Exception(message); }
    private static async Task Reject<T>(Func<Task> invoke) where T : Exception
    {
        try { await invoke(); }
        catch (T) { return; }
        throw new Exception("Expected " + typeof(T).Name);
    }
    internal static async Task RunAsync()
    {
        var id = Guid.NewGuid();
        Check(DesktopExchange.ResolveImportLink(new Uri($"https://fctrl.app/profiles/{id:D}")).AbsoluteUri ==
            $"https://fctrl.app/api/v2/profiles/{id:D}?compact=1", "Public links from the app import directly.");
        foreach (var source in new[] { $"https://example.org/profiles/{id:D}", $"https://fctrl.app/api/v2/profiles/{id:D}?revision=2",
            $"https://fctrl.app/profiles/{id:D}/edit", $"https://fctrl.app/profiles/{id:D}?revision=3" })
            Check(DesktopExchange.ResolveImportLink(new Uri(source)).AbsoluteUri == source, "Do not rewrite other links.");
        using var fixture = new Fixture();
        using var client = new HttpClient(fixture);
        int cleared = 0;
        var exchange = new DesktopExchange(client, r => r.Headers.Add("Authorization", "Bearer fixture"), () => cleared++);
        var ct = CancellationToken.None;
        string List(string visibility) => JsonSerializer.Serialize(new {
            items = new[] { new { id, visibility, revision = 7, author = "Tester", title = "Night", models = new[] { new { modelName = "Panel" } } } },
            page = 2, hasMore = true
        });
        fixture.Response = List("draft");
        var result = await exchange.ListAsync(true, "day & night", "ABC1234", 2, ct);
        var card = result.Items.Single();
        Check(card.Id == id && card.Draft && result.HasMore && card.Models == "Panel", "Personal draft metadata.");
        Check(fixture.Uri!.Query.Contains("day%20%26%20night") && fixture.Uri.Query.Contains("modelId=ABC1234"), "Encode filters.");
        await Reject<InvalidDataException>(() => exchange.ListAsync(false, "", "", 2, ct));
        fixture.Response = List("public");
        var community = (await exchange.ListAsync(false, "", "", 2, ct)).Items.Single();
        Check(!community.Draft && community.Author == "Tester", "Public author.");
        var preset = new MonitorPreset { Name = "Dim", SourceDeviceId = "private-id", Source = @"C:\Users\private", Monitor = new() { ModelId = "TST1234" }, Values = new() { ["brightness"] = 35 } };
        var bundle = MonitorPresetLibrary.Export(new[] { preset }, "Night");
        var draft = DesktopExchange.Publication(bundle, false);
        Check(!draft.Contains("private") && draft.Contains("\"visibility\":\"draft\""), "Only selected portable data, draft by default.");
        var shared = DesktopExchange.Publication(bundle, true);
        Check(shared.Contains("\"visibility\":\"public\""), "Public only by explicit selection.");
        fixture.Response = JsonSerializer.Serialize(new { id });
        Check(await exchange.ShareAsync(draft, ct) == id && fixture.Body == draft, "Only send the reviewed payload.");
        preset.Summary = @"C:\Users\private";
        await Reject<InvalidDataException>(() => Task.FromResult(DesktopExchange.Publication(MonitorPresetLibrary.Export(new[] { preset }, "Test"), true)));
        fixture.Response = ProfileExchange.SerializeBundle(bundle);
        var fromCloud = await exchange.DownloadAsync(true, card, ct);
        Check(fixture.Uri!.PathAndQuery == "/api/desktop/profiles/" + id + "?revision=7&compact=1", "Pin selected revision.");
        var saved = new List<MonitorPreset>();
        var preview = MonitorPresetLibrary.Import(fromCloud, saved, card.Title);
        Check(preview.Single().Values["brightness"] == 35 && saved.Count == 0, "Preview changes neither saved presets nor a hardware channel.");
        await exchange.DownloadAsync(false, community, ct);
        Check(fixture.Uri.AbsolutePath == "/api/v2/profiles/" + id, "Public download.");
        fixture.Response = fixture.Response.Replace("brightness", "reset");
        await Reject<InvalidDataException>(() => exchange.DownloadAsync(false, community, ct));
        fixture.Response = new string('x', ProfileExchange.MaxBytes + 1);
        await Reject<InvalidDataException>(() => exchange.DownloadAsync(false, community, ct));
        fixture.Response = JsonSerializer.Serialize(new { id });
        var report = new MonitorDiagnosticReport { Baseline = new() { DeviceId = "private-id", RawCapabilities = "private-raw" } };
        await exchange.ReportAsync(MonitorDiagnostics.Serialize(report), ct);
        Check(fixture.Uri.AbsolutePath == "/api/desktop/adapter-reports" && !fixture.Body!.Contains("private"), "Omit raw capabilities and device IDs.");
        await Reject<InvalidDataException>(() => exchange.ReportAsync(MonitorDiagnostics.Serialize(new() { IncludesRawCapabilities = true }), ct));
        await Reject<InvalidDataException>(() => exchange.ReportAsync(MonitorDiagnostics.Serialize(new() { Simulated = true }), ct));
        fixture.Status = HttpStatusCode.Unauthorized;
        await Reject<HttpRequestException>(() => exchange.ListAsync(false, "", "", 2, ct));
        Check(cleared == 0, "Public failures must not clear account credentials.");
        await Reject<HttpRequestException>(() => exchange.ListAsync(true, "", "", 2, ct));
        Check(cleared == 1, "Expired session clears local credentials.");
    }
}
