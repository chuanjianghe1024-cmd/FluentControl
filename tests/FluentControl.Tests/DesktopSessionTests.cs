using System.Net;
using System.Net.Http.Json;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using FluentControl.Services;

internal static class DesktopSessionTests
{
    private sealed class Clock : TimeProvider
    {
        internal DateTimeOffset Now = DateTimeOffset.UnixEpoch;
        public override DateTimeOffset GetUtcNow() => Now;
    }
    private sealed class Handler : HttpMessageHandler
    {
        internal string? Challenge;
        internal int Port, Exchanges, Logouts, Refreshes;
        internal bool FailExchange, FailLogout;
        internal string Token = "", Refresh = "";
        internal HttpStatusCode RefreshStatus = HttpStatusCode.OK;
        internal TaskCompletionSource? PauseRefresh;
        private HttpResponseMessage Credentials()
        {
            static string Random() => Convert.ToBase64String(RandomNumberGenerator.GetBytes(32)).TrimEnd('=').Replace('+', '-').Replace('/', '_');
            Token = Random(); Refresh = Random();
            return new(HttpStatusCode.OK)
            {
                Content = JsonContent.Create(new { access_token = FailExchange ? "invalid" : Token, token_type = "Bearer", expires_in = 900,
                    refresh_token = Refresh, refresh_expires_in = 2592000, displayName = "测试" })
            };
        }
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            Check(request.Method == HttpMethod.Post && !request.Headers.Contains("Cookie") && request.Headers.Authorization == null,
                "No website cookie or bearer on session endpoints.");
            using var body = JsonDocument.Parse(await request.Content!.ReadAsStringAsync(ct));
            var root = body.RootElement;
            if (request.RequestUri!.AbsoluteUri is "https://fctrl.app/api/desktop/logout" or "https://fctrl.app/api/desktop/refresh")
            {
                Check(root.EnumerateObject().Count() == 1 && root.GetProperty("refresh_token").GetString() == Refresh,
                    "Only the most recent credential is transmitted.");
                if (request.RequestUri.AbsolutePath.EndsWith("/refresh"))
                {
                    Refreshes++;
                    if (PauseRefresh != null) await PauseRefresh.Task.WaitAsync(ct);
                    return RefreshStatus == HttpStatusCode.OK ? Credentials() : new(RefreshStatus);
                }
                Logouts++;
                return new(FailLogout ? HttpStatusCode.BadGateway : HttpStatusCode.NoContent);
            }
            Check(request.RequestUri.AbsoluteUri == "https://fctrl.app/api/desktop/token" && request.Headers.Authorization == null,
                "Only the token endpoint can redeem codes.");
            Exchanges++;
            var verifier = root.GetProperty("code_verifier").GetString()!;
            var digest = SHA256.HashData(Encoding.ASCII.GetBytes(verifier));
            var encoded = Convert.ToBase64String(digest).TrimEnd('=').Replace('+', '-').Replace('/', '_');
            Check(root.EnumerateObject().Count() == 3 && verifier.Length == 43 && encoded == Challenge && root.GetProperty("port").GetInt32() == Port &&
                root.GetProperty("code").GetString() == Code, "The verifier, callback port and code must match the browser request.");
            return Credentials();
        }
    }
    private static readonly string Code = new('K', 43);
    private static void Check(bool ok, string message) { if (!ok) throw new Exception(message); }
    private static async Task Fails<T>(Func<Task> action) where T : Exception
    {
        try { await action(); }
        catch (T) { return; }
        throw new Exception($"Expected {typeof(T).Name}.");
    }
    internal static async Task RunAsync()
    {
        // Actual loopback redirect; all remote calls and the browser are simulated.
        using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(20));
        using var browser = new HttpClient(new HttpClientHandler { UseProxy = false, UseCookies = false, AllowAutoRedirect = false });
        using var handler = new Handler();
        using var remote = new HttpClient(handler);
        var clock = new Clock();
        var session = new DesktopSession(remote, clock);
        var starts = new HashSet<string>();
        async Task Login(bool deny = false, bool probe = false)
        {
            Task? navigation = null;
            async Task Navigate(Uri start)
            {
                Check(start.GetLeftPart(UriPartial.Path) == "https://fctrl.app/api/desktop/start", "Launch the official site.");
                var items = start.Query[1..].Split('&').Select(s => s.Split('=')).ToDictionary(p => p[0], p => p[1]);
                var state = items["state"];
                handler.Port = int.Parse(items["port"]);
                handler.Challenge = items["code_challenge"];
                Check(items.Count == 3 && state.Length == 43 && handler.Challenge.Length == 43 && starts.Add(state)
                    && starts.Add(handler.Challenge), "Only a port, fresh state and fresh PKCE challenge in the launch URL.");
                var url = $"http://127.0.0.1:{handler.Port}/callback?";
                if (probe)
                {
                    foreach (var bad in new[] { "state=other&code=" + Code, $"state={state}&code={Code}&code={Code}",
                        $"state={state}&code=malformed", $"state={state}&error=unknown" })
                    {
                        using var invalid = await browser.GetAsync(url + bad, deadline.Token);
                        Check(invalid.StatusCode == HttpStatusCode.BadRequest, "Discard unrelated requests without consuming the listener.");
                    }
                    using var spoofed = new HttpRequestMessage(HttpMethod.Get, url + $"state={state}&code={Code}");
                    spoofed.Headers.Host = "unrelated.invalid";
                    using var rejected = await browser.SendAsync(spoofed, deadline.Token);
                    Check(rejected.StatusCode == HttpStatusCode.BadRequest && handler.Exchanges == 0, "Require exact loopback host.");
                }
                using var reply = await browser.GetAsync(url + (deny ? $"state={state}&error=access_denied" : $"code={Code}&state={state}"), deadline.Token);
                var html = await reply.Content.ReadAsStringAsync(deadline.Token);
                Check(reply.IsSuccessStatusCode && reply.Headers.CacheControl?.NoStore == true && html.Contains("FluentControl")
                    && !html.Contains(state) && !html.Contains(Code) && (handler.Token == "" || !html.Contains(handler.Token) && !html.Contains(handler.Refresh)),
                    "Never echo secrets or cache browser results.");
            }
            try
            {
                await session.SignInAsync(uri => { navigation = Navigate(uri); return Task.FromResult(true); }, deadline.Token);
            }
            finally { if (navigation != null) await navigation; }
        }

        await Fails<InvalidOperationException>(() => session.SignInAsync(_ => Task.FromResult(false), deadline.Token));
        using (var cancellation = CancellationTokenSource.CreateLinkedTokenSource(deadline.Token))
        {
            var pending = session.SignInAsync(_ => Task.FromResult(true), cancellation.Token);
            await Fails<InvalidOperationException>(() => session.SignInAsync(_ => Task.FromResult(true), deadline.Token));
            cancellation.Cancel();
            await Fails<OperationCanceledException>(() => pending);
        }
        await Fails<UnauthorizedAccessException>(() => Login(deny: true));
        Check(!session.IsSignedIn && handler.Exchanges == 0, "No token request on failure, cancellation or denial.");
        await Login(probe: true);
        Check(session.IsSignedIn && session.DisplayName == "测试" && handler.Exchanges == 1, "Sign-in authorizes exactly once.");
        foreach (var blocked in new[] { "http://fctrl.app/api/desktop/profiles", "https://fctrl.app.invalid/api/desktop/profiles",
            "https://fctrl.app:444/api/desktop/profiles", "https://fctrl.app/api/desktop/../profiles", "https://fctrl.app/api/v2/profiles",
            "https://fctrl.app/api/desktop/profiles/other", "https://fctrl.app/api/desktop/token" })
        {
            using var unauthorized = new HttpRequestMessage(HttpMethod.Get, blocked);
            await Fails<InvalidOperationException>(() => { session.Authorize(unauthorized); return Task.CompletedTask; });
            Check(unauthorized.Headers.Authorization == null, "Keep tokens within authenticated desktop routes.");
        }
        foreach (var (method, path) in new[] { (HttpMethod.Get, "profiles?page=1"), (HttpMethod.Get, $"profiles/{Guid.NewGuid():D}?revision=2"),
            (HttpMethod.Post, "profiles"), (HttpMethod.Post, "adapter-reports") })
        {
            using var allowed = new HttpRequestMessage(method, "https://fctrl.app/api/desktop/" + path);
            session.Authorize(allowed);
            Check(allowed.Headers.Authorization?.ToString() == "Bearer " + handler.Token, "Authorize the desktop request.");
        }
        handler.FailLogout = true;
        await Fails<HttpRequestException>(() => session.SignOutAsync(deadline.Token));
        Check(!session.IsSignedIn && session.DisplayName == "" && handler.Logouts == 1, "Always forget a session locally on sign-out.");
        handler.FailLogout = false;
        handler.FailExchange = true;
        await Fails<InvalidDataException>(() => Login());
        Check(!session.IsSignedIn, "Malformed responses do not authenticate.");
        handler.FailExchange = false;
        await Login();
        Check(await session.EnsureActiveAsync(default) && handler.Refreshes == 0, "Reuse a valid access token.");
        using var stale = new HttpRequestMessage(HttpMethod.Get, "https://fctrl.app/api/desktop/profiles");
        session.Authorize(stale);
        clock.Now = clock.Now.AddMinutes(15);
        Check(!session.IsSignedIn && session.HasSession && session.DisplayName == "", "Only a refresh credential survives access expiry.");
        using var expired = new HttpRequestMessage(HttpMethod.Get, "https://fctrl.app/api/desktop/profiles");
        await Fails<UnauthorizedAccessException>(() => { session.Authorize(expired); return Task.CompletedTask; });
        handler.RefreshStatus = HttpStatusCode.BadGateway;
        await Fails<HttpRequestException>(() => session.EnsureActiveAsync(default));
        Check(session.HasSession && handler.Refreshes == 1, "A transient service error preserves the credential.");
        handler.RefreshStatus = HttpStatusCode.OK;
        handler.PauseRefresh = new(TaskCreationOptions.RunContinuationsAsynchronously);
        using (var cancelled = new CancellationTokenSource())
        {
            var interrupted = session.EnsureActiveAsync(cancelled.Token);
            var callers = Enumerable.Range(0, 8).Select(_ => session.EnsureActiveAsync(default, true)).ToArray();
            cancelled.Cancel();
            await Fails<OperationCanceledException>(() => interrupted);
            handler.PauseRefresh.SetResult();
            Check((await Task.WhenAll(callers)).All(ok => ok) && handler.Refreshes == 2 && session.IsSignedIn, "Coalesce concurrent renewals, including forced calls.");
            Check(!session.ClearIfCurrent(stale) && session.HasSession, "Stale 401 must not clear the rotated credential.");
        }
        handler.PauseRefresh = null;
        clock.Now = clock.Now.AddDays(29);
        Check(await session.EnsureActiveAsync(default) && handler.Refreshes == 3, "Access after 29 days renews the 30-day inactivity window.");
        clock.Now = clock.Now.AddDays(29);
        Check(await session.EnsureActiveAsync(default) && handler.Refreshes == 4, "Repeated use prevents idle expiry.");
        clock.Now = clock.Now.AddDays(30);
        Check(!session.HasSession && !await session.EnsureActiveAsync(default) && handler.Refreshes == 4, "Never send an expired credential.");
        foreach (var status in new[] { HttpStatusCode.Unauthorized, HttpStatusCode.PreconditionRequired })
        {
            await Login();
            handler.RefreshStatus = status;
            Check(!await session.EnsureActiveAsync(default, true) && !session.IsSignedIn && !session.HasSession, "A rejected refresh requires a new sign-in.");
        }
        handler.RefreshStatus = HttpStatusCode.OK;
        await Login();
        session.Authorize(expired);
        clock.Now = clock.Now.AddMinutes(15);
        Check(session.ClearIfCurrent(expired) && !session.HasSession, "A matching rejected request clears the local session even after access expires.");
        await Login();
        session.Clear();
        Check(!session.IsSignedIn && handler.Logouts == 1, "Forget an invalid session without another request.");
        await Login();
        await session.SignOutAsync(deadline.Token);
        Check(!session.IsSignedIn && handler.Logouts == 2, "Sign out revokes the current session.");
        await Login();
        handler.PauseRefresh = new(TaskCreationOptions.RunContinuationsAsynchronously);
        var late = session.EnsureActiveAsync(default, true);
        await session.SignOutAsync(deadline.Token);
        handler.PauseRefresh.SetResult();
        Check(!await late && !session.HasSession, "Late rotation cannot undo sign-out.");
        handler.PauseRefresh = null;
        await Login();
        handler.FailExchange = true;
        await Fails<InvalidDataException>(() => session.EnsureActiveAsync(default, true));
        session.Close();
        await session.FinishPendingRefreshAsync();
        Check(!session.HasSession, "Shutdown must succeed even after a malformed refresh response.");
        handler.FailExchange = false;

        if (OperatingSystem.IsWindows())
        {
            var directory = Directory.CreateTempSubdirectory("FC-DesktopSession-");
            var file = Path.Combine(directory.FullName, "session.bin");
            var store = new DesktopCredentialStore(file);
            try
            {
                session = new DesktopSession(remote, clock, store);
                await Login();
                var encrypted = File.ReadAllBytes(file);
                Check(!new[] { handler.Token, handler.Refresh, "测试" }.Any(s => encrypted.AsSpan().IndexOf(Encoding.UTF8.GetBytes(s)) >= 0)
                    && store.Read()?.Secret == handler.Refresh && directory.GetFiles().Length == 1, "Current-user DPAPI storage only, without a plaintext temporary file.");
                session.Close();
                session = new DesktopSession(remote, clock, store);
                Check(session.HasSession && !session.IsSignedIn && session.DisplayName == "", "Do not persist access tokens or account names.");
                handler.RefreshStatus = HttpStatusCode.ServiceUnavailable;
                await Fails<HttpRequestException>(() => session.EnsureActiveAsync(default));
                Check(File.ReadAllBytes(file).SequenceEqual(encrypted), "Preserve protected credentials while offline.");
                handler.RefreshStatus = HttpStatusCode.OK;
                Check(await session.EnsureActiveAsync(default) && store.Read()?.Secret == handler.Refresh && !File.ReadAllBytes(file).SequenceEqual(encrypted),
                    "Relaunch renews and replaces the protected credential.");
                handler.PauseRefresh = new(TaskCreationOptions.RunContinuationsAsynchronously);
                var finishing = session.EnsureActiveAsync(default, true);
                session.Close();
                handler.PauseRefresh.SetResult();
                await session.FinishPendingRefreshAsync();
                Check(!await finishing && !session.IsSignedIn && store.Read()?.Secret == handler.Refresh, "Exit preserves in-flight rotation, without reopening the session.");
                handler.PauseRefresh = null;
                session = new DesktopSession(remote, clock, store);
                await session.SignOutAsync(deadline.Token);
                Check(!File.Exists(file), "Offline sign-out before first refresh removes the local file.");
                File.WriteAllBytes(file, [1, 2, 3]);
                session = new DesktopSession(remote, clock, store);
                Check(!await session.EnsureActiveAsync(default) && !File.Exists(file), "Invalid ciphertext requires sign-in.");
                await Login();
                session.Clear();
                Check(!File.Exists(file), "Clear erases saved credentials.");
            }
            finally { directory.Delete(true); }
        }
    }
}
