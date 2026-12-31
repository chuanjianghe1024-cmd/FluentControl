using FluentControl.Services;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Controls.Primitives;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Animation;
using System.Globalization;
using static FluentControl.Services.Strings;

namespace FluentControl;

public sealed partial class MainWindow : Window
{
    private ISystemAudioBackend? audio;
    private MonitorService? monitors;
    private readonly SemaphoreSlim gate = new(1);
    private readonly List<Action> refreshRows = new();
    private readonly List<Window> identificationWindows = new();
    private readonly DispatcherTimer identificationTimer = new() { Interval = TimeSpan.FromSeconds(4) };
    private readonly MonitorPreferences? preferences;
    private readonly string? preferencesError;
    private List<MonitorDevice> displayDevices = new();
    private int generation;
    private bool refreshing, closed, initialized, initialLoadCompleted;
    private readonly bool uiTest = Environment.GetCommandLineArgs().Contains("--ui-test");

    public MainWindow()
    {
        desktopSession = new DesktopSession(persist: !uiTest);
        IDisplayHdrBackend hdrBackend = uiTest ? new UiTestData.HdrBackend() : new WindowsDisplayHdrBackend();
        hdr = new DisplayHdrController(hdrBackend, StartupLog.Write);
        InitializeSystemColor(hdrBackend);
        InitializeComponent();
        InitializeTitleTheme();
        Title = "FluentControl";
        try { SystemBackdrop = new MicaBackdrop(); }
        catch (Exception ex) { StartupLog.Write("Mica unavailable: " + ex); }
        WindowPlacement.Place(this, 1120, 780);
        try
        {
            preferences = new MonitorPreferences(Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "FluentControl", uiTest ? "test-monitor-names.json" : "monitor-names.json"));
        }
        catch (Exception ex) { preferencesError = "无法读取显示器名称：" + ex.Message; }
        InitializeFeatures();
        InitializeAdaptiveAutomation();
        initialized = true;
        if (!uiTest)
        {
            Activated += (_, args) =>
            {
                if (args.WindowActivationState != WindowActivationState.Deactivated) AccountActivity();
            };
            ShellRoot.AddHandler(UIElement.PointerPressedEvent, new Microsoft.UI.Xaml.Input.PointerEventHandler((_, _) => AccountActivity()), true);
            ShellRoot.AddHandler(UIElement.KeyDownEvent, new Microsoft.UI.Xaml.Input.KeyEventHandler((_, _) => AccountActivity()), true);
        }
        Navigation.SelectedItem = Navigation.MenuItems[0];
        identificationTimer.Tick += (_, _) => CloseIdentification();
        audioRefreshTimer.Tick += async (_, _) => await RefreshSystemAudioAsync();
        ShellRoot.Loaded += async (_, _) =>
        {
            LocalizeUi();
            StartupLog.Write("Main window content loaded");
            if (!initialLoadCompleted) await RefreshAsync();
            FinishLaunch();
            if (uiTest && !closed) await RunUiChecksAsync();
        };
        Closed += async (_, _) =>
        {
            closed = true;
            communityLifetime.Cancel();
            desktopSession.Close();
            StopAdaptiveAutomation();
            audioRefreshTimer.Stop();
            colorRefreshTimer.Stop();
            CloseMonitorAdaptation();
            ShutdownFeatures();
            generation++;
            CloseIdentification();
            await gate.WaitAsync();
            try { audio?.Dispose(); monitors?.Dispose(); }
            finally { gate.Release(); }
        };
    }

    private void Navigation_SelectionChanged(NavigationView sender, NavigationViewSelectionChangedEventArgs args)
    {
        if (!initialized) return;
        notificationContext++; ClearStatus();
        var tag = args.IsSettingsSelected ? "settings" : (args.SelectedItem as NavigationViewItem)?.Tag as string ?? "monitors";
        DisplayPanel.Visibility = tag == "monitors" ? Visibility.Visible : Visibility.Collapsed;
        AudioPanel.Visibility = tag == "audio" ? Visibility.Visible : Visibility.Collapsed;
        MousePanel.Visibility = tag == "mouse" ? Visibility.Visible : Visibility.Collapsed;
        SettingsPanel.Visibility = tag is "settings" or "adaptive" or "fcs" ? Visibility.Visible : Visibility.Collapsed;
        MainScroll.Visibility = tag is "settings" or "adaptive" or "fcs" ? Visibility.Collapsed : Visibility.Visible;
        PresetLibraryPanel.Visibility = tag == "library" ? Visibility.Visible : Visibility.Collapsed;
        if (tag == "library") BuildPresetLibrary();
        if (tag is "settings" or "adaptive" or "fcs") BuildSettings();
        UpdatePageTitle();
    }
    private void DisplayMode_SelectionChanged(object sender, SelectionChangedEventArgs args)
    {
        if (!initialized) return;
        MonitorRows.Visibility = DisplayMode.SelectedIndex == 1 ? Visibility.Collapsed : Visibility.Visible;
        CombinedRows.Visibility = DisplayMode.SelectedIndex == 1 ? Visibility.Visible : Visibility.Collapsed;
    }
    private async void Refresh_Click(object sender, RoutedEventArgs e) => await RefreshAsync();

    private async Task RefreshAsync(bool forceMonitorCapabilities = false)
    {
        if (refreshing || closed || hdrChanging || colorExiting) return;
        refreshing = true;
        adaptiveRevision++; lightRequest?.Cancel(); adaptiveFilter.Reset(); adaptiveReadbacks.Clear(); adaptiveAppliedTargets.Clear();
        var refreshWatch = System.Diagnostics.Stopwatch.StartNew();
        RefreshButton.IsEnabled = false;
        IdentifyButton.IsEnabled = false;
        CloseMonitorOsd();
        CloseMonitorAdaptation();
        var version = ++generation;
        var page = notificationContext;
        desktopPanel?.SetUnlocked(false);
        audioChannels = new(); mouseChannels = new(); displayDevices = new();
        refreshRows.Clear();
        foreach (var panel in new[] { AudioRows, MonitorRows, CombinedRows, MouseRows }) panel.Children.Clear();
        CloseIdentification();
        ShowStatus(T("正在读取设备…", "Reading devices…"), InfoBarSeverity.Informational);
        await gate.WaitAsync();
        try
        {
            var result = await Task.Run(() =>
            {
                audio?.Dispose(); audio = null; systemAudio = null;
                monitors?.Dispose(); monitors = null;
                var errors = new List<string>();
                var a = new List<ControlChannel>();
                var m = new List<MonitorDevice>();
                var mouse = new List<ControlChannel>();
                if (uiTest)
                {
                    m = UiTestData.Monitors(); ReadHdrStates(m);
                    return (a: LoadSystemAudio(), m, mouse: UiTestData.Mouse(), errors);
                }
                void ReadDevices(string label, Action read)
                {
                    var watch = System.Diagnostics.Stopwatch.StartNew();
                    try { read(); }
                    catch (Exception ex) { lock (errors) errors.Add(label + ex.Message); }
                    finally { StartupLog.Write($"Device enumeration [{label}]: {watch.ElapsedMilliseconds}ms"); }
                }
                // Audio endpoints (including virtual mixers) must not delay
                // the start of monitor I/O. All workers finish under gate.
                Parallel.Invoke(new ParallelOptions { MaxDegreeOfParallelism = 3 },
                    () => ReadDevices(T("音频：", "Audio: "), () => a = LoadSystemAudio()),
                    () => ReadDevices(T("显示器：", "Display: "), () =>
                    {
                        monitors = new MonitorService(StartupLog.Write); m = monitors.Enumerate(forceMonitorCapabilities);
                        ReadHdrStates(m);
                        lock (errors) errors.AddRange(monitors.Errors);
                    }),
                    () => ReadDevices(T("鼠标：", "Mouse: "), () => { mouse = MouseService.Enumerate(); }));
                return (a, m, mouse, errors);
            });
            if (closed) return;
            displayDevices = result.m; audioChannels = result.a; mouseChannels = result.mouse;
            if (preferencesError is not null) result.errors.Add(preferencesError);
            for (var i = 0; i < displayDevices.Count; i++)
            {
                var device = displayDevices[i];
                try { device.Preference = preferences?.GetOrAdd(device.Id) ?? new() { Label = "M" + (i + 1) }; }
                catch (Exception ex) { device.Preference = new() { Label = "M" + (i + 1) }; result.errors.Add(T("名称保存失败：", "Cannot save name: ") + ex.Message); }
                BindBrightnessMapping(device);
            }
            BindColorChannels();
            await RefreshColorStatesAsync();
            RecordMonitorMetadata();
            RenderMonitorControls(version);
            foreach (var channel in result.a)
                AudioRows.Children.Add(CreateRow(channel, version));
            if (AudioRows.Children.Count == 0) AudioRows.Children.Add(Empty(T("声音服务不可用，请检查 Windows 声音设置。", "Audio service is unavailable. Check Windows sound settings.")));
            foreach (var channel in result.mouse) MouseRows.Children.Add(CreateRow(channel, version));
            if (MouseRows.Children.Count == 0) MouseRows.Children.Add(Empty(T("无法读取鼠标设置，请使用下方 Windows 设置入口。", "Cannot read mouse settings. Open Windows Settings below.")));
            MonitorSummary.Text = F("{0} 台显示器 · M 编号为本应用标记", "{0} displays · M numbers are app labels", displayDevices.Count);
            if (displayDevices.Count == 0) MonitorRows.Children.Add(Empty(T("没有检测到显示器。", "No displays detected.")));
            IdentifyButton.IsEnabled = displayDevices.Count > 0;
            BuildSettings(); RefreshDesktopPanel(); RefreshCrosshair();
            ShowStatus(result.errors.Count > 0 ? string.Join("；", result.errors) : T("已读取设备。", "Devices refreshed."),
                result.errors.Count > 0 ? InfoBarSeverity.Warning : InfoBarSeverity.Success, page);
        }
        catch (Exception ex)
        {
            StartupLog.Write("Refresh failed: " + ex);
            if (!closed) ShowStatus(ex.Message, InfoBarSeverity.Error, page);
        }
        finally
        {
            StartupLog.Write($"Device refresh complete: {refreshWatch.ElapsedMilliseconds}ms; forceMonitorCapabilities={forceMonitorCapabilities}");
            refreshing = false; gate.Release();
            if (!closed)
            {
                initialLoadCompleted = true; RefreshButton.IsEnabled = true;
                Navigation.Visibility = Visibility.Visible;
                InitializationRing.IsActive = false; InitializationPanel.Visibility = Visibility.Collapsed;
            }
        }
        if (!uiTest && !closed && monitors is { } service)
            _ = EnrichMonitorsAsync(service, version, forceMonitorCapabilities);
    }

    private async Task EnrichMonitorsAsync(MonitorService service, int version, bool force)
    {
        var pending = displayDevices.Where(d => d.CapabilitiesPending).ToArray();
        foreach (var device in pending)
        {
            // Let the basic controls paint and release the gate between displays,
            // so user writes can run before the next display's advanced scan.
            await Task.Yield();
            await gate.WaitAsync();
            try
            {
                if (closed || generation != version || !ReferenceEquals(monitors, service)) return;
                var enriched = await Task.Run(() => service.Enrich(device, force));
                if (closed || generation != version) return;
                MonitorService.MergeEnrichment(device, enriched);
                BindBrightnessMapping(device);
                RecordMonitorMetadata(); RenderMonitorControls(version);
                RefreshDesktopPanel();
            }
            catch (Exception ex) { StartupLog.Write("Monitor enrichment: " + ex); }
            finally { gate.Release(); }
        }
    }

    private FrameworkElement CreateMonitorCard(MonitorDevice device, int version, bool overview = false)
    {
        var body = new StackPanel { Spacing = 8, Padding = new Thickness(16) };
        var header = new Grid { ColumnSpacing = 12, Margin = new Thickness(4, 0, 4, 8) };
        header.ColumnDefinitions.Add(new() { Width = new GridLength(1, GridUnitType.Star) });
        header.ColumnDefinitions.Add(new() { Width = GridLength.Auto });
        var text = new StackPanel { Spacing = 4 };
        var title = new TextBlock { Text = MonitorTitle(device), FontSize = 20, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold, TextTrimming = TextTrimming.CharacterEllipsis };
        text.Children.Add(title);
        if (overview) text.Children.Add(ModelBadge(SingleModelLabel(device)));
        text.Children.Add(new TextBlock { Text = $"{device.Model}" + (device.ModelId.Length > 0 ? " · " + device.ModelId : "") + $" · {device.Width} × {device.Height}" + (device.IsPrimary ? T(" · 主显示器", " · Primary") : ""), FontSize = 12, Opacity = .7, TextWrapping = TextWrapping.Wrap });
        header.Children.Add(text);
        if (device.CapabilitiesPending || device.DiscoveryWarning.Length > 0)
            text.Children.Add(new TextBlock { Text = device.CapabilitiesPending
                ? T("基础控制已就绪，正在读取高级功能…", "Basic controls ready. Reading advanced features…")
                : device.DiscoveryWarning, FontSize = 12, TextWrapping = TextWrapping.Wrap });
        var rename = new Button { Content = T("重命名", "Rename"), VerticalAlignment = VerticalAlignment.Center, IsEnabled = preferences is not null };
        AutomationProperties.SetName(rename, T("重命名 ", "Rename ") + device.Preference.Label);
        rename.Click += async (_, _) =>
        {
            var input = new TextBox { Text = device.DisplayName, MaxLength = 40, PlaceholderText = T("例如：左屏、右屏、竖屏", "Left, right, portrait…") };
            var dialog = new ContentDialog { Title = T("重命名 ", "Rename ") + device.Preference.Label, Content = input, PrimaryButtonText = T("保存", "Save"), CloseButtonText = T("取消", "Cancel"), DefaultButton = ContentDialogButton.Primary, RequestedTheme = ShellRoot.RequestedTheme, XamlRoot = Root.XamlRoot };
            input.TextChanged += (_, _) => dialog.IsPrimaryButtonEnabled = !string.IsNullOrWhiteSpace(input.Text);
            try
            {
                if (await dialog.ShowAsync() != ContentDialogResult.Primary || closed) return;
                preferences!.Rename(device.Id, input.Text);
                RecordMonitorMetadata(true);
                title.Text = MonitorTitle(device);
                RenderMonitorControls(generation);
                BuildSettings(); RefreshDesktopPanel();
                ShowStatus(F("已保存名称：{0}", "Name saved: {0}", device.DisplayName), InfoBarSeverity.Success);
            }
            catch (Exception ex) { ShowStatus(T("名称未保存：", "Name not saved: ") + ex.Message, InfoBarSeverity.Error); }
        };
        var menu = new Button { Content = T("FC 屏幕菜单", "FC on-screen menu") };
        menu.Click += (_, _) => ShowMonitorOsd(device);
        var actions = new StackPanel { Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        actions.Children.Add(menu); actions.Children.Add(CreateAdaptationButton(device)); actions.Children.Add(rename);
        Grid.SetColumn(actions, 1); header.Children.Add(actions); body.Children.Add(header);
        body.Children.Add(CreateHdrRow(device, version));
        body.Children.Add(CreateSystemColorRow(device, version));
        body.Children.Add(CreateMonitorPresetRow(device));
        AddFeatureSections(body, new[] { device }, version, false);
        body.Children.Add(CreateMappingRow(device));
        return Card(body);
    }
    private static string MonitorTitle(MonitorDevice device) => device.DisplayName == device.Preference.Label ? device.Preference.Label : $"{device.Preference.Label} · {device.DisplayName}";

    private FrameworkElement CreateRow(ControlChannel channel, int version, IReadOnlyList<ControlChannel>? group = null)
    {
        if (channel.Options is not null) return CreateChoiceRow(channel, version, group);
        IReadOnlyList<ControlChannel> targets = group ?? new[] { channel };
        var grid = new Grid { ColumnSpacing = 14, Padding = new Thickness(16, 12, 16, 12) };
        foreach (var width in new[] { new GridLength(24), new GridLength(2, GridUnitType.Star), new GridLength(3, GridUnitType.Star), new GridLength(54), GridLength.Auto })
            grid.ColumnDefinitions.Add(new() { Width = width });
        grid.Children.Add(new FontIcon { Glyph = channel.Glyph, FontSize = 20, VerticalAlignment = VerticalAlignment.Center });
        var labels = new StackPanel { Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        labels.Children.Add(new TextBlock { Text = (group is null ? "" : T("统一", "Linked ")) + Channel(channel), TextTrimming = TextTrimming.CharacterEllipsis, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold });
        var detailText = channel.PropertyKey switch
        {
            "mouse-speed" => T("慢 1 — 快 20 · Windows 系统速度", "Slow 1 — Fast 20 · Windows pointer speed"),
            "pointer-size" => T("小 1 — 大 15 · 保留指针颜色与主题", "Small 1 — Large 15 · Keeps pointer color and theme"),
            _ => channel.Detail
        };
        var detail = new TextBlock { Text = detailText, FontSize = 12, Opacity = .7, TextWrapping = TextWrapping.Wrap, Visibility = detailText.Length == 0 ? Visibility.Collapsed : Visibility.Visible };
        labels.Children.Add(detail);
        ToolTipService.SetToolTip(labels, Channel(channel) + "\n" + detailText);
        Grid.SetColumn(labels, 1); grid.Children.Add(labels);
        var slider = new Slider { Minimum = channel.Minimum, Maximum = channel.Maximum, StepFrequency = 1, Value = channel.Value, VerticalAlignment = VerticalAlignment.Center, MinWidth = 70 };
        AutomationProperties.SetName(slider, channel.Name + " " + channel.Detail);
        Grid.SetColumn(slider, 2); grid.Children.Add(slider);
        var number = new TextBlock { VerticalAlignment = VerticalAlignment.Center, HorizontalAlignment = HorizontalAlignment.Right };
        Grid.SetColumn(number, 3); grid.Children.Add(number);
        CancellationTokenSource? pending = null;
        var synchronizing = false;
        void SyncRow()
        {
            if (pending is not null) return;
            synchronizing = true;
            var values = targets.Select(x => ControlOperations.DisplayValue(x, group is not null)).ToArray();
            var minimum = values.Min();
            var maximum = values.Max();
            slider.Value = values.Average();
            slider.IsEnabled = targets.Any(c => c.IsAvailable);
            number.Text = !slider.IsEnabled ? "—" : maximum - minimum > .5 ? T("不同", "Mixed") : Math.Round(slider.Value).ToString(CultureInfo.InvariantCulture) + channel.Unit;
            if (group is null)
            {
                detail.Text = channel.IsAvailable ? detailText : T("不可用，请检查 Windows 声音设置。", "Unavailable. Check Windows sound settings.");
                detail.Visibility = detail.Text.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
            }
            if (group is not null) detail.Text = channel.Detail + (maximum - minimum > .5 ? $" · {minimum:0}–{maximum:0}%" : "");
            synchronizing = false;
        }
        refreshRows.Add(SyncRow); SyncRow();
        slider.ValueChanged += async (_, args) =>
        {
            if (synchronizing) return;
            if (channel.PropertyKey == "brightness") HoldAdaptiveBrightness();
            var target = args.NewValue;
            var page = notificationContext; pendingWrites++;
            number.Text = Math.Round(target).ToString(CultureInfo.InvariantCulture) + channel.Unit;
            pending?.Cancel();
            var request = new CancellationTokenSource(); pending = request;
            try
            {
                await Task.Delay(150, request.Token);
                await gate.WaitAsync(request.Token);
                try
                {
                    if (version != generation || closed || request.IsCancellationRequested) return;
                    var errors = await Task.Run(() => ControlOperations.Apply(targets, target, group is not null));
                    if (closed || version != generation) return;
                    if (ReferenceEquals(pending, request)) pending = null;
                    MarkProfileModified(); SynchronizeValues();
                    if (!request.IsCancellationRequested)
                        ShowStatus(errors.Count == 0 ? F("已更新{0}", "{0} updated", Channel(channel)) : string.Join("；", errors), errors.Count == 0 ? InfoBarSeverity.Success : InfoBarSeverity.Error, page);
                }
                finally { gate.Release(); }
            }
            catch (OperationCanceledException) { }
            catch (Exception ex) { if (!closed && version == generation) ShowStatus(ex.Message, InfoBarSeverity.Error, page); }
            finally
            {
                if (ReferenceEquals(pending, request)) { pending = null; if (!closed && version == generation) SyncRow(); }
                request.Dispose(); pendingWrites--;
            }
        };
        if (channel.WriteMute is not null)
        {
            var toggle = new ToggleButton { Content = new FontIcon { Glyph = "\uE74F", FontSize = 16 }, IsChecked = channel.IsMuted, VerticalAlignment = VerticalAlignment.Center };
            AutomationProperties.SetName(toggle, channel.Name + T(" 静音", " mute"));
            ToolTipService.SetToolTip(toggle, T("静音 / 取消静音", "Mute / unmute"));
            var muting = false;
            void SyncMute() { toggle.IsChecked = channel.IsMuted; toggle.IsEnabled = channel.IsAvailable && !muting; }
            refreshRows.Add(SyncMute); SyncMute();
            toggle.Click += async (_, _) =>
            {
                var target = toggle.IsChecked == true;
                var page = notificationContext;
                muting = true;
                toggle.IsEnabled = false;
                await gate.WaitAsync();
                try
                {
                    if (version != generation || closed) return;
                    await Task.Run(() => ControlOperations.SetMute(channel, target));
                    MarkProfileModified(); SynchronizeValues();
                    if (!closed) ShowStatus(target ? T("设备已静音", "Device muted") : T("设备已取消静音", "Device unmuted"), InfoBarSeverity.Success, page);
                }
                catch (Exception ex) { if (!closed) { toggle.IsChecked = channel.IsMuted; ShowStatus(ex.Message, InfoBarSeverity.Error, page); } }
                finally { gate.Release(); muting = false; SyncMute(); }
            };
            Grid.SetColumn(toggle, 4); grid.Children.Add(toggle);
        }
        return Card(grid);
    }
    private static Border Card(UIElement content) => new()
    {
        CornerRadius = new CornerRadius(10), BorderThickness = new Thickness(1),
        Style = (Style)Application.Current.Resources["CardBorderStyle"], Child = content,
        Transitions = new TransitionCollection { new EntranceThemeTransition() }
    };
    private static TextBlock Empty(string text) => new() { Text = text, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(4, 8, 4, 8), Opacity = .8 };
    private void ShowStatus(string message, InfoBarSeverity severity, int? context = null)
    {
        if (closed || (context is int c && c != notificationContext)) return;
        Status.Message = message; Status.Severity = severity; Status.Visibility = Visibility.Visible; Status.IsOpen = true;
        statusTimer.Stop(); statusTimer.Interval = TimeSpan.FromSeconds(severity is InfoBarSeverity.Error or InfoBarSeverity.Warning ? 8 : 4); statusTimer.Start();
    }

    private void Identify_Click(object sender, RoutedEventArgs e)
    {
        CloseIdentification();
        try
        {
            foreach (var device in displayDevices.GroupBy(x => (x.Left, x.Top)).Select(x => x.First()))
            {
                var window = new MonitorIdentificationWindow(device, MonitorTitle(device), Root.ActualTheme);
                identificationWindows.Add(window);
                window.Activate();
            }
            identificationTimer.Start();
        }
        catch (Exception ex) { CloseIdentification(); ShowStatus(T("无法显示识别标记：", "Cannot show display labels: ") + ex.Message, InfoBarSeverity.Error); }
    }
    private void CloseIdentification()
    {
        identificationTimer.Stop();
        foreach (var window in identificationWindows.ToArray()) { try { window.Close(); } catch { } }
        identificationWindows.Clear();
    }
    private async void OpenSettings_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            if (sender is FrameworkElement { Tag: string uri } && !await Windows.System.Launcher.LaunchUriAsync(new Uri(uri)))
                ShowStatus(T("无法打开 Windows 设置。", "Cannot open Windows Settings."), InfoBarSeverity.Error);
        }
        catch (Exception ex) { ShowStatus(ex.Message, InfoBarSeverity.Error); }
    }
    private async Task RunUiChecksAsync()
    {
        if (Environment.GetCommandLineArgs().Contains("--community-only"))
        {
            try { await CheckCommunityAsync(); StartupLog.Write("Community UI checks passed"); }
            catch (Exception ex) { StartupLog.Write("Community UI checks failed: " + ex); }
            finally { await ExitWithColorRestoreAsync(); }
            return;
        }
        try
        {
            await CheckWindowSizingAsync();
            if (MonitorRows.Children.Count != 2 || CombinedRows.Children.Count < 3) throw new InvalidOperationException("Monitor controls not rendered.");
            if (monitorPlaceholderCount == 0) throw new InvalidOperationException("Unsupported capability placeholders are missing.");
            state.Settings.HideUnavailableMonitorControls = true; RenderMonitorControls(generation);
            if (monitorPlaceholderCount != 0) throw new InvalidOperationException("Unsupported filter did not hide placeholders.");
            state.Settings.HideUnavailableMonitorControls = false; RenderMonitorControls(generation);
            DisplayMode.SelectedIndex = 0;
            DisplayMode.SelectedIndex = 1;
            if (CombinedRows.Visibility != Visibility.Visible) throw new InvalidOperationException("Combined controls not visible.");
            DisplayMode.SelectedIndex = 0;
            Navigation.SelectedItem = Navigation.MenuItems[1];
            if (AudioPanel.Visibility != Visibility.Visible || AudioRows.Children.Count != 2 || Descendants<Expander>(AudioPanel).Any()) throw new InvalidOperationException("Expected exactly two system audio controls without a device list.");
            Navigation.SelectedItem = Navigation.MenuItems[2];
            if (MousePanel.Visibility != Visibility.Visible || MouseRows.Children.Count != 2) throw new InvalidOperationException("Mouse controls not rendered.");
            Navigation.SelectedItem = Navigation.MenuItems[0];
            await RunFeatureChecksAsync();
            await RunHdrChecksAsync();
            await RunSystemColorChecksAsync();
            await RunSystemBrightnessChecksAsync();
            StartupLog.Write("UI smoke checks passed");
        }
        catch (Exception ex) { StartupLog.Write("UI smoke checks failed: " + ex); }
    }
}
