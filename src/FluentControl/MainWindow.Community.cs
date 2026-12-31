using System.Net;
using System.Net.Http;
using FluentControl.Services;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using static FluentControl.Services.Strings;

namespace FluentControl;

public sealed partial class MainWindow
{
    private readonly DesktopSession desktopSession;
    private readonly CancellationTokenSource communityLifetime = new();
    private bool exchangeOpen;
    private bool checkingAccount;
    private long nextAccountCheck;
    private ContentControl? accountHost;
    private string? renderedAccountText;
    private static string SignInText => T("用浏览器登录", "Sign in with browser");
    private static string WaitingText => T("请在浏览器确认登录，完成后将自动返回。", "Confirm in your browser to return to the app.");
    private static string MineText => T("我的云端配置", "My cloud presets");
    private static string BrowseText => T("浏览社区配置", "Browse community presets");
    private static string UploadText => T("上传本机配置", "Upload local presets");
    private static string DraftText => T("私有草稿", "Private draft");
    private static string PublicText => T("公开分享", "Share publicly");
    private static string ConfirmText => T("确认提交", "Confirm submission");
    private static string PreviewText => T("查看发送内容", "Review outgoing data");
    private string AccountText => desktopSession.IsSignedIn ? desktopSession.DisplayName + " · " +
        T("活跃时自动续期，30 天未使用后需重新登录。", "Renews while active. Sign in again after 30 days of inactivity.") :
        desktopSession.HasSession ? T("已保存登录，联网后自动恢复。", "Sign-in saved. Reconnect to resume.") :
        T("无需登录即可使用本机功能。登录后可存取和分享配置。", "Use local features offline. Sign in to save, retrieve and share presets.");

    // Restore on use. Simply leaving the app running in the tray does not extend a session.
    private async void AccountActivity()
    {
        if (closed || colorExiting || checkingAccount || exchangeOpen || monitorAdaptationDialog != null ||
            Environment.TickCount64 < nextAccountCheck) return;
        if (!desktopSession.HasSession)
        {
            if (accountHost != null && renderedAccountText != AccountText) UpdateAccountRow();
            return;
        }
        checkingAccount = true;
        nextAccountCheck = Environment.TickCount64 + 60_000;
        try { await desktopSession.EnsureActiveAsync(communityLifetime.Token); }
        catch (Exception) { /* Network loss must not interrupt local controls or open the browser. */ }
        finally
        {
            checkingAccount = false;
            if (!closed && !colorExiting && renderedAccountText != AccountText) UpdateAccountRow();
        }
    }

    private ContentDialog CommunityDialog(string title, FrameworkElement body, string action = "")
    {
        var dialog = new ContentDialog
        {
            Title = title, XamlRoot = Root.XamlRoot, RequestedTheme = ShellRoot.RequestedTheme,
            Content = new ScrollViewer { Content = body, MaxHeight = 460, HorizontalContentAlignment = HorizontalAlignment.Stretch, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled },
            PrimaryButtonText = action, CloseButtonText = action.Length == 0 ? T("关闭", "Close") : T("取消", "Cancel")
        };
        if (uiTest) dialog.Opened += (_, _) => communityTestDialog = dialog;
        return dialog;
    }

    private static string CommunityError(Exception error) => error switch
    {
        HttpRequestException { StatusCode: HttpStatusCode.Unauthorized or HttpStatusCode.PreconditionRequired } or UnauthorizedAccessException =>
            T("请重新登录并确认网站协议。", "Sign in again and check the website agreements."),
        HttpRequestException { StatusCode: HttpStatusCode.TooManyRequests } => T("已达到提交上限，请稍后再试。", "Submission limit reached. Try again later."),
        HttpRequestException { StatusCode: HttpStatusCode.Conflict or HttpStatusCode.NotFound } => T("内容已更改或不可用，请刷新。", "Content changed or unavailable. Refresh the list."),
        InvalidDataException or HttpRequestException { StatusCode: HttpStatusCode.BadRequest or HttpStatusCode.RequestEntityTooLarge } =>
            T("请检查配置格式、大小及备注中的本机路径。", "Check the format, size and local paths in notes."),
        _ => T("无法完成请求，请检查网络后重试。", "Request failed. Check your connection and try again.")
    };

    private FrameworkElement AccountRow()
    {
        accountHost = new ContentControl { HorizontalContentAlignment = HorizontalAlignment.Stretch };
        UpdateAccountRow();
        return accountHost;
    }

    private void UpdateAccountRow()
    {
        if (accountHost == null || closed) return;
        var signingOut = desktopSession.HasSession;
        var action = new Button { Content = signingOut ? T("退出登录", "Sign out") : SignInText };
        AutomationProperties.SetAutomationId(action, "desktop-account");
        action.Click += async (_, _) =>
        {
            if (signingOut != desktopSession.HasSession) { UpdateAccountRow(); return; }
            action.IsEnabled = false;
            try
            {
                if (signingOut) { ClearStatus(); await desktopSession.SignOutAsync(communityLifetime.Token); }
                else await SignInDialogAsync();
            }
            catch { ShowStatus(signingOut ? T("本机已退出，服务器会话将在到期后失效。", "Signed out locally. The server session will expire.") : T("登录失败", "Sign-in failed"), InfoBarSeverity.Warning); }
            finally { UpdateAccountRow(); }
        };
        var buttons = new StackPanel { Spacing = 4, HorizontalAlignment = HorizontalAlignment.Right };
        if (signingOut)
        {
            var manage = new HyperlinkButton { Content = T("管理登录设备", "Manage signed-in devices"),
                NavigateUri = new Uri("https://fctrl.app/account/sessions"), IsEnabled = !uiTest };
            buttons.Children.Add(manage);
        }
        buttons.Children.Add(action);
        renderedAccountText = AccountText;
        accountHost.Content = SettingsRow(T("FluentControl 账号", "FluentControl account"), renderedAccountText, buttons);
    }

    private async Task<bool> ConnectDesktopAsync(CancellationToken ct)
    {
        if (uiTest) return false;
        try
        {
            if (await desktopSession.EnsureActiveAsync(ct)) return true;
            ct.ThrowIfCancellationRequested();
            await desktopSession.SignInAsync(async uri => await Windows.System.Launcher.LaunchUriAsync(uri), ct);
            if (closed || ct.IsCancellationRequested) return false;
            AppWindow.Show(); Activate();
            ShellIntegration.Focus(WinRT.Interop.WindowNative.GetWindowHandle(this));
            ShowStatus(T("已登录", "Signed in") + " · " + desktopSession.DisplayName, InfoBarSeverity.Success);
            return true;
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested) { return false; }
        catch (Exception ex)
        {
            ShowStatus(ex switch
            {
                UnauthorizedAccessException => T("已取消登录", "Sign-in canceled"),
                TimeoutException => T("登录超时，请重试。", "Sign-in timed out. Try again."),
                _ => T("登录失败", "Sign-in failed")
            }, InfoBarSeverity.Warning);
            return false;
        }
        finally { UpdateAccountRow(); }
    }

    private async Task<bool> SignInDialogAsync()
    {
        if (desktopSession.HasSession && await desktopSession.EnsureActiveAsync(communityLifetime.Token)) return true;
        if (closed || colorExiting) return false;
        using var wait = CancellationTokenSource.CreateLinkedTokenSource(communityLifetime.Token);
        var panel = new StackPanel { Spacing = 10 };
        panel.Children.Add(new ProgressBar { IsIndeterminate = true });
        panel.Children.Add(Empty(WaitingText));
        var dialog = CommunityDialog(SignInText, panel);
        dialog.CloseButtonText = T("取消", "Cancel");
        Task<bool>? operation = null;
        dialog.Opened += async (_, _) =>
        {
            operation = ConnectDesktopAsync(wait.Token);
            await operation;
            if (!closed && !wait.IsCancellationRequested) dialog.Hide();
        };
        dialog.Closing += (_, _) => wait.Cancel();
        try { await dialog.ShowAsync(); }
        finally { wait.Cancel(); }
        return !closed && operation is not null && await operation;
    }

    private async void ProfileExchange_Click(object sender, RoutedEventArgs e)
    {
        if (exchangeOpen || closed) return;
        exchangeOpen = true;
        try
        {
            while (!closed)
            {
                var panel = new StackPanel { MinWidth = 340, Spacing = 8 };
                var hub = CommunityDialog(T("分享 / 导入", "Share / import"), panel);
                panel.Children.Add(Empty(AccountText));
                string? choice = null;
                void Option(string id, string label)
                {
                    var button = new Button { Content = label, HorizontalAlignment = HorizontalAlignment.Stretch };
                    AutomationProperties.SetAutomationId(button, "exchange-" + id);
                    button.Click += (_, _) => { choice = id; hub.Hide(); };
                    panel.Children.Add(button);
                }
                if (!desktopSession.HasSession) Option("signin", SignInText);
                Option("mine", MineText);
                Option("browse", BrowseText);
                Option("upload", UploadText);
                Option("local", T("本机文件与链接", "Local files and links"));
                if (desktopSession.HasSession) Option("signout", T("退出登录", "Sign out"));
                await hub.ShowAsync();
                if (choice == null || closed) return;
                if (choice == "local") { await LocalExchangeAsync(); return; }
                if (choice == "signout")
                {
                    ClearStatus();
                    try { await desktopSession.SignOutAsync(communityLifetime.Token); }
                    catch { ShowStatus(T("本机已退出，服务器会话将在到期后失效。", "Signed out locally. The server session will expire."), InfoBarSeverity.Warning); }
                    continue;
                }
                if (choice != "browse" && !await SignInDialogAsync()) return;
                if (choice == "signin") continue;
                if (choice == "upload") await SharePresetsAsync(state.MonitorPresets);
                else await BrowsePresetsAsync(choice == "mine");
                return;
            }
        }
        catch (Exception ex) { if (!closed) ShowStatus(CommunityError(ex), InfoBarSeverity.Error); }
        finally { exchangeOpen = false; UpdateAccountRow(); }
    }

    private async Task BrowsePresetsAsync(bool mine)
    {
        using var lifetime = CancellationTokenSource.CreateLinkedTokenSource(communityLifetime.Token);
        var ct = lifetime.Token;
        var panel = new StackPanel { Spacing = 8, MinWidth = 380 };
        var query = new TextBox { Header = T("配置名称或描述", "Preset title or description"), MaxLength = 120 };
        var model = new TextBox { Header = T("显示器型号", "Monitor model"), MaxLength = 128 };
        panel.Children.Add(query); panel.Children.Add(model);
        var actions = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        var search = new Button { Content = T("搜索", "Search") };
        var previous = new Button { Content = "‹", IsEnabled = false };
        var next = new Button { Content = "›", IsEnabled = false };
        AutomationProperties.SetName(previous, T("上一页", "Previous page"));
        AutomationProperties.SetName(next, T("下一页", "Next page"));
        var status = Empty("");
        actions.Children.Add(search); actions.Children.Add(previous); actions.Children.Add(next);
        panel.Children.Add(actions); panel.Children.Add(status);
        var list = new ListView { MaxHeight = 225, SelectionMode = ListViewSelectionMode.Single };
        panel.Children.Add(list);
        var dialog = CommunityDialog(mine ? MineText : BrowseText, panel, T("导入预览", "Import preview"));
        dialog.IsPrimaryButtonEnabled = false;
        var page = 1; string term = "", filter = "";
        list.SelectionChanged += (_, _) => dialog.IsPrimaryButtonEnabled = list.SelectedItem != null;
        async Task LoadAsync(int target)
        {
            if (!search.IsEnabled) return;
            search.IsEnabled = previous.IsEnabled = next.IsEnabled = false;
            list.Items.Clear(); dialog.IsPrimaryButtonEnabled = false;
            status.Text = T("正在加载…", "Loading…");
            try
            {
                var data = uiTest ? CommunitySample() : await new DesktopExchange(desktopSession).ListAsync(mine, term, filter, target, ct);
                if (ct.IsCancellationRequested) return;
                page = target;
                status.Text = data.Items.Count == 0 ? T("没有找到配置。", "No presets found.") : F("第 {0} 页", "Page {0}", page);
                foreach (var card in data.Items)
                {
                    var row = new StackPanel { Spacing = 3, Padding = new Thickness(0, 5, 0, 5) };
                    row.Children.Add(new TextBlock { Text = card.Title, TextTrimming = TextTrimming.CharacterEllipsis, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold });
                    row.Children.Add(new TextBlock { Text = string.Join(" · ", new[] { mine ? (card.Draft ? DraftText : PublicText) : card.Author, card.Models, $"v{card.Revision}" }.Where(x => x.Length > 0)), FontSize = 12, Opacity = .75, TextTrimming = TextTrimming.CharacterEllipsis });
                    list.Items.Add(new ListViewItem { Content = row, Tag = card });
                }
                previous.IsEnabled = page > 1; next.IsEnabled = data.HasMore;
            }
            catch (Exception ex) { if (!ct.IsCancellationRequested) status.Text = CommunityError(ex); }
            finally { if (!ct.IsCancellationRequested) search.IsEnabled = true; }
        }
        search.Click += async (_, _) => { term = query.Text.Trim(); filter = model.Text.Trim(); await LoadAsync(1); };
        previous.Click += async (_, _) => await LoadAsync(page - 1);
        next.Click += async (_, _) => await LoadAsync(page + 1);
        dialog.Opened += async (_, _) => await LoadAsync(1);
        dialog.Closing += (_, _) => lifetime.Cancel();
        if (await dialog.ShowAsync() != ContentDialogResult.Primary || closed || list.SelectedItem is not ListViewItem { Tag: OnlineProfile selected }) return;
        ShowStatus(T("正在下载配置…", "Downloading profile…"), InfoBarSeverity.Informational);
        var bundle = uiTest ? CommunitySampleBundle() : await new DesktopExchange(desktopSession).DownloadAsync(mine, selected, communityLifetime.Token);
        if (!closed) { ClearStatus(); await ImportDisplaysAsync(bundle, selected.Title); }
    }

    private async Task SharePresetsAsync(IReadOnlyList<MonitorPreset> presets)
    {
        if (presets.Count == 0) { ShowStatus(T("请先保存至少一个显示器配置。", "Save at least one monitor profile first."), InfoBarSeverity.Warning); return; }
        var panel = new StackPanel { MinWidth = 380, Spacing = 10 };
        var title = new TextBox { Header = T("名称", "Name"), Text = T("我的显示器配置", "My display profiles"), MaxLength = 80 };
        var choices = new ListView { SelectionMode = ListViewSelectionMode.Multiple, MaxHeight = 205 };
        foreach (var preset in presets)
            choices.Items.Add(new ListViewItem { Content = preset.Name + " · " + MonitorPresetLibrary.GroupName(preset.Monitor), Tag = preset });
        var publish = new CheckBox { Content = T("在社区公开，所有人均可下载", "Publish for anyone to download") };
        panel.Children.Add(title); panel.Children.Add(choices); panel.Children.Add(publish);
        panel.Children.Add(Empty(T("默认存为私有草稿。上传前请检查别名、应用标签和备注。", "Private draft by default. Check aliases, app tags and notes before uploading.")));
        var dialog = CommunityDialog(UploadText, panel, PreviewText);
        dialog.IsPrimaryButtonEnabled = false;
        void Update() => dialog.IsPrimaryButtonEnabled = choices.SelectedItems.Count > 0 && !string.IsNullOrWhiteSpace(title.Text);
        choices.SelectionChanged += (_, _) => Update();
        title.TextChanged += (_, _) => Update();
        if (await dialog.ShowAsync() != ContentDialogResult.Primary || closed) return;
        var bundle = MonitorPresetLibrary.Export(choices.SelectedItems.Cast<ListViewItem>().Select(x => (MonitorPreset)x.Tag), title.Text.Trim());
        var isPublic = publish.IsChecked == true;
        var body = DesktopExchange.Publication(bundle, isPublic);
        var review = new StackPanel { MinWidth = 380, Spacing = 10 };
        review.Children.Add(Empty(desktopSession.DisplayName + " · " + bundle.Name + "\n" + string.Join("\n", bundle.Groups.SelectMany(g => g.Profiles.Select(p => p.Name + " · " + g.Name)))));
        review.Children.Add(OutgoingPreview(body));
        var confirm = CommunityDialog(isPublic ? PublicText : DraftText, review, isPublic ? PublicText : T("保存草稿", "Save draft"));
        if (await confirm.ShowAsync() != ContentDialogResult.Primary || closed || uiTest) return;
        var id = await new DesktopExchange(desktopSession).ShareAsync(body, communityLifetime.Token);
        if (closed) return;
        if (!isPublic) { ShowStatus(T("草稿已保存到我的云端配置。", "Draft saved to My cloud presets."), InfoBarSeverity.Success); return; }
        await CommunityDialog(T("已公开分享", "Published"), new TextBox { IsReadOnly = true, Text = $"https://fctrl.app/profiles/{id:D}", MinWidth = 380 }).ShowAsync();
    }

    private static Expander OutgoingPreview(string json)
    {
        using var doc = System.Text.Json.JsonDocument.Parse(json);
        var readable = System.Text.Json.JsonSerializer.Serialize(doc.RootElement, new System.Text.Json.JsonSerializerOptions
            { WriteIndented = true, Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping });
        return new Expander
        {
            Header = PreviewText, HorizontalAlignment = HorizontalAlignment.Stretch, HorizontalContentAlignment = HorizontalAlignment.Stretch,
            Content = new TextBox { IsReadOnly = true, AcceptsReturn = true, TextWrapping = TextWrapping.Wrap, MaxHeight = 200, Text = readable }
        };
    }
}
