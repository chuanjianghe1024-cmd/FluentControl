using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace FluentControl.Services;

// Desktop tokens are independent of the website cookie, device keys and profile exports.
internal sealed class DesktopSession
{
    private const string Api = "https://fctrl.app/api/desktop/";
    private static readonly HttpClient Client = new(new HttpClientHandler { AllowAutoRedirect = false, UseCookies = false })
    {
        Timeout = TimeSpan.FromSeconds(15),
        MaxResponseContentBufferSize = 8192
    };
    private readonly HttpClient client;
    private readonly TimeProvider clock;
    private readonly DesktopCredentialStore? store;
    private readonly object gate = new();
    private CancellationTokenSource? pending;
    private Task<bool>? renewal;
    private bool closed, restored;
    private string? refresh;
    private DateTimeOffset renewUntil;
    private string? token;
    private string displayName = "";
    private DateTimeOffset expires;

    internal DesktopSession(bool persist = false) : this(Client, TimeProvider.System,
        persist ? DesktopCredentialStore.ForCurrentUser() : null) { }
    internal DesktopSession(HttpClient client, TimeProvider clock, DesktopCredentialStore? store = null)
        => (this.client, this.clock, this.store) = (client, clock, store);
    internal bool IsSignedIn { get { lock (gate) return CurrentToken() != null; } }
    internal string DisplayName { get { lock (gate) return CurrentToken() == null ? "" : displayName; } }
    internal bool HasSession
    {
        get
        {
            lock (gate) return !closed && (restored
                ? refresh != null && clock.GetUtcNow() < renewUntil
                : store?.Exists == true);
        }
    }
    private string? CurrentToken() => !closed && clock.GetUtcNow() < expires ? token : null;
    private void Restore()
    {
        if (!restored && store?.Read() is { } saved) (refresh, renewUntil) = saved;
        restored = true;
        if (refresh != null && clock.GetUtcNow() >= renewUntil) Forget();
    }

    // Only one exchange per rotating token. A caller closing its dialog must not
    // discard a response after the server has already invalidated the old token.
    internal Task<bool> EnsureActiveAsync(CancellationToken ct, bool forceRefresh = false)
    {
        ct.ThrowIfCancellationRequested();
        lock (gate)
        {
            if (closed) return Task.FromResult(false);
            if (renewal is { IsCompleted: false }) return renewal.WaitAsync(ct);
            Restore();
            if (refresh == null) return Task.FromResult(false);
            if (!forceRefresh && CurrentToken() != null && expires - clock.GetUtcNow() > TimeSpan.FromMinutes(1))
                return Task.FromResult(true);
            renewal = RefreshAsync(refresh);
            return renewal.WaitAsync(ct);
        }
    }

    private async Task<bool> RefreshAsync(string old)
    {
        var started = clock.GetUtcNow();
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(15));
        using var response = await client.PostAsJsonAsync(Api + "refresh", new { refresh_token = old }, timeout.Token).ConfigureAwait(false);
        if (response.StatusCode is HttpStatusCode.Unauthorized or HttpStatusCode.PreconditionRequired)
        {
            lock (gate) if (refresh == old) Forget();
            return false;
        }
        return await AcceptAsync(response, started, old, timeout.Token).ConfigureAwait(false);
    }

    internal void Authorize(HttpRequestMessage request)
    {
        if (request.RequestUri is not { IsAbsoluteUri: true } uri || !uri.AbsoluteUri.StartsWith(Api, StringComparison.Ordinal)
            || request.Headers.Host != null)
            throw new InvalidOperationException();
        const string profiles = "/api/desktop/profiles";
        bool allowed = request.Method == HttpMethod.Get && (uri.AbsolutePath == profiles ||
            uri.AbsolutePath.StartsWith(profiles + "/", StringComparison.Ordinal) && Guid.TryParseExact(uri.AbsolutePath[(profiles.Length + 1)..], "D", out _))
            || request.Method == HttpMethod.Post && uri.AbsolutePath is profiles or "/api/desktop/adapter-reports";
        if (!allowed) throw new InvalidOperationException();
        lock (gate)
            request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", CurrentToken() ?? throw new UnauthorizedAccessException());
    }

    // A rejected response to an older request must never clear the next token.
    internal bool ClearIfCurrent(HttpRequestMessage request)
    {
        lock (gate)
        {
            if (closed || token == null || request.Headers.Authorization?.Parameter != token || renewal is { IsCompleted: false }) return false;
            Forget();
            return true;
        }
    }
    private void Forget()
    {
        restored = true;
        refresh = token = null;
        displayName = "";
        renewal = null;
        store?.Delete();
    }
    internal void Clear()
    {
        lock (gate) { pending?.Cancel(); Forget(); }
    }

    internal void Close()
    {
        lock (gate)
        {
            closed = true;
            pending?.Cancel();
            token = null;
            displayName = "";
            if (renewal is not { IsCompleted: false }) refresh = null;
        }
    }

    internal async Task FinishPendingRefreshAsync()
    {
        Task<bool>? active;
        lock (gate) active = renewal;
        try { if (active != null) await active.ConfigureAwait(false); }
        catch (Exception) { /* Shutdown is best effort. A failed renewal must not block exit. */ }
        finally { lock (gate) if (closed) refresh = null; }
    }

    internal async Task SignOutAsync(CancellationToken ct)
    {
        string? old;
        lock (gate)
        {
            pending?.Cancel();
            Restore();
            old = refresh;
            Forget();
        }
        if (old == null) return;
        // The server also accepts the preceding refresh token for logout only,
        // so a concurrent rotation cannot leave a live server session.
        using var response = await client.PostAsJsonAsync(Api + "logout", new { refresh_token = old }, ct).ConfigureAwait(false);
        if (response.StatusCode != HttpStatusCode.Unauthorized) response.EnsureSuccessStatusCode();
    }

    internal async Task SignInAsync(Func<Uri, Task<bool>> launch, CancellationToken ct)
    {
        ct.ThrowIfCancellationRequested();
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromMinutes(5));
        lock (gate)
        {
            if (closed || pending != null) throw new InvalidOperationException();
            Restore();
            if (refresh != null) throw new InvalidOperationException();
            pending = timeout;
        }
        try
        {
            // Bind first. The browser receives the challenge, never the PKCE verifier or bearer token.
            using var listener = new TcpListener(IPAddress.Loopback, 0) { ExclusiveAddressUse = true };
            listener.Start(8);
            var port = ((IPEndPoint)listener.LocalEndpoint).Port;
            var state = Base64Url(RandomNumberGenerator.GetBytes(32));
            var verifier = Base64Url(RandomNumberGenerator.GetBytes(32));
            var challenge = Base64Url(SHA256.HashData(Encoding.ASCII.GetBytes(verifier)));
            var start = new Uri($"{Api}start?port={port}&state={state}&code_challenge={challenge}");
            if (!await launch(start).WaitAsync(timeout.Token).ConfigureAwait(false)) throw new InvalidOperationException();
            while (true)
            {
                using var socket = await listener.AcceptTcpClientAsync(timeout.Token).ConfigureAwait(false);
                using var stream = socket.GetStream();
                string? code;
                using (var read = CancellationTokenSource.CreateLinkedTokenSource(timeout.Token))
                {
                    read.CancelAfter(TimeSpan.FromSeconds(2));
                    try { code = await ReadCallbackAsync(stream, port, state, read.Token).ConfigureAwait(false); }
                    catch (IOException) { continue; }
                    catch (OperationCanceledException) when (!timeout.IsCancellationRequested) { continue; }
                }
                if (code == null)
                {
                    await ReplyAsync(stream, null, timeout.Token).ConfigureAwait(false);
                    continue;
                }
                listener.Stop();
                var status = Strings.T("登录失败", "Sign-in failed");
                try
                {
                    if (code.Length == 0)
                    {
                        status = Strings.T("已取消登录", "Sign-in canceled");
                        throw new UnauthorizedAccessException();
                    }
                    await RedeemAsync(code, verifier, port, timeout.Token).ConfigureAwait(false);
                    status = Strings.T("已登录", "Signed in");
                    return;
                }
                finally { await ReplyAsync(stream, status, timeout.Token).ConfigureAwait(false); }
            }
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested) { throw new TimeoutException(); }
        finally { lock (gate) pending = null; }
    }

    private async Task RedeemAsync(string code, string verifier, int port, CancellationToken ct)
    {
        var started = clock.GetUtcNow();
        using var response = await client.PostAsJsonAsync(Api + "token", new { code, code_verifier = verifier, port }, ct).ConfigureAwait(false);
        await AcceptAsync(response, started, null, ct).ConfigureAwait(false);
    }

    private async Task<bool> AcceptAsync(HttpResponseMessage response, DateTimeOffset started, string? old, CancellationToken ct)
    {
        response.EnsureSuccessStatusCode();
        try
        {
            using var data = await response.Content.ReadFromJsonAsync<JsonDocument>(ct).ConfigureAwait(false);
            var root = data?.RootElement ?? throw new InvalidDataException();
            var access = root.GetProperty("access_token").GetString();
            var next = root.GetProperty("refresh_token").GetString();
            var name = root.GetProperty("displayName").GetString()?.Trim();
            var seconds = root.GetProperty("expires_in").GetInt32();
            var lifetime = root.GetProperty("refresh_expires_in").GetInt32();
            if (access == null || !IsSecret(access) || string.IsNullOrEmpty(name) || name.Length > 160 || name.Any(char.IsControl)
                || next == null || !IsSecret(next) || next == old || next == access || root.GetProperty("token_type").GetString() != "Bearer"
                || seconds is <= 0 or > 900 || lifetime < seconds || lifetime > 2592000) throw new InvalidDataException();
            lock (gate)
            {
                ct.ThrowIfCancellationRequested();
                if (refresh != old) return false; // locally revoked while the exchange was in flight
                var until = started.AddSeconds(lifetime);
                store?.Save(next, until);
                if (closed) { refresh = null; return false; }
                refresh = next;
                renewUntil = until;
                token = access;
                displayName = name;
                expires = started.AddSeconds(seconds);
                return true;
            }
        }
        catch (Exception ex) when (ex is JsonException or KeyNotFoundException or InvalidOperationException or FormatException)
        { throw new InvalidDataException(); }
    }

    private static string Base64Url(byte[] bytes) => Convert.ToBase64String(bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_');
    internal static bool IsSecret(string value) => value.Length == 43 && value.All(c => char.IsAsciiLetterOrDigit(c) || c is '-' or '_');

    // One bounded, bodyless, origin-form GET. Ignore unrelated connections such as browser preconnects.
    // Null means unrelated; empty means the user denied the request with the matching state.
    private static async Task<string?> ReadCallbackAsync(NetworkStream stream, int port, string state, CancellationToken ct)
    {
        var bytes = new byte[16384];
        int count = 0;
        while (count < bytes.Length)
        {
            var n = await stream.ReadAsync(bytes.AsMemory(count), ct).ConfigureAwait(false);
            if (n == 0) return null;
            count += n;
            if (!bytes.AsSpan(0, count).EndsWith("\r\n\r\n"u8)) continue;
            var lines = Encoding.ASCII.GetString(bytes, 0, count - 4).Split("\r\n");
            if (lines.Skip(1).Any(h => !h.Contains(':') || h.StartsWith("Transfer-Encoding:", StringComparison.OrdinalIgnoreCase)
                || h.StartsWith("Content-Length:", StringComparison.OrdinalIgnoreCase) && h[15..].Trim() != "0")) return null;
            var hosts = lines.Skip(1).Where(h => h.StartsWith("Host:", StringComparison.OrdinalIgnoreCase)).ToArray();
            if (hosts.Length != 1 || hosts[0][5..].Trim() != $"127.0.0.1:{port}") return null;
            const string prefix = "GET /callback?";
            const string suffix = " HTTP/1.1";
            if (!lines[0].StartsWith(prefix, StringComparison.Ordinal) || !lines[0].EndsWith(suffix, StringComparison.Ordinal)) return null;
            var query = lines[0][prefix.Length..^suffix.Length].Split('&');
            if (query.Length != 2) return null;
            var expected = "state=" + state;
            var value = query[0] == expected ? query[1] : query[1] == expected ? query[0] : "";
            if (value == "error=access_denied") return "";
            return value.StartsWith("code=", StringComparison.Ordinal) && IsSecret(value[5..]) ? value[5..] : null;
        }
        return null;
    }

    private static async Task ReplyAsync(NetworkStream stream, string? status, CancellationToken ct)
    {
        var nonce = Base64Url(RandomNumberGenerator.GetBytes(16));
        var hint = Strings.T("现在可以关闭此标签页，返回 FluentControl。", "You can close this tab and return to FluentControl.");
        var html = status == null ? "" : $$"""
            <!doctype html><html lang="{{Strings.CurrentLanguage}}"><meta charset="utf-8">
            <title>FluentControl</title><meta name="viewport" content="width=device-width,initial-scale=1">
            <script nonce="{{nonce}}">history.replaceState(null, "", "/callback");</script>
            <style>body{color-scheme:light dark;background:Canvas;color:CanvasText;font:1rem system-ui;
            text-align:center;margin:25vh auto;padding:1rem}strong{color:#008878;letter-spacing:.04em}</style>
            <strong>FluentControl</strong><h1>{{WebUtility.HtmlEncode(status)}}</h1><p>{{WebUtility.HtmlEncode(hint)}}</p></html>
            """;
        var response = "HTTP/1.1 " + (status == null ? "400 Bad Request" : "200 OK") +
            "\r\nConnection: close\r\nContent-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer" +
            $"\r\nContent-Security-Policy: default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; frame-ancestors 'none'" +
            $"\r\nContent-Length: {Encoding.UTF8.GetByteCount(html)}\r\n\r\n{html}";
        try { await stream.WriteAsync(Encoding.UTF8.GetBytes(response), ct).ConfigureAwait(false); }
        catch (IOException) { } // Closing the browser does not undo a completed exchange.
        catch (OperationCanceledException) { }
    }
}
