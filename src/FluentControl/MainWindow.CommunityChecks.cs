using FluentControl.Services;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Automation.Peers;
using Microsoft.UI.Xaml.Automation.Provider;
using Microsoft.UI.Xaml.Controls;
using static FluentControl.Services.Strings;

namespace FluentControl;

public sealed partial class MainWindow
{
    private ContentDialog? communityTestDialog;

    private static MonitorPreset CommunityPreset() => new()
    {
        Name = "FC-test-" + Guid.NewGuid().ToString("N"),
        Monitor = new() { ModelId = "TST0001", ModelName = "Test" },
        Values = new() { ["brightness"] = 10 }
    };
    private static ProfilePage CommunitySample() => new(new() { new(Guid.NewGuid(), 1, "Night", "Example", "Test", false) }, false);
    private static SharedProfileBundle CommunitySampleBundle() => MonitorPresetLibrary.Export(new[] { CommunityPreset() }, "Night");

    // Uses WinUI controls, never the browser, real account, pointer or a hardware write.
    private async Task CheckCommunityAsync()
    {
        if (!uiTest) throw new InvalidOperationException();
        var before = Navigation.SelectedItem;
        var section = selectedSettingsSection;
        var current = AllChannels().ToDictionary(x => x.Key, x => x.Value.Value);
        var saved = state.MonitorPresets.ToArray();
        async Task<ContentDialog> WaitDialog(ContentDialog? previous = null)
        {
            for (var i = 0; i < 100; i++)
            {
                if (communityTestDialog is { IsLoaded: true } dialog && dialog != previous)
                {
                    dialog.UpdateLayout();
                    return dialog;
                }
                await Task.Delay(40);
            }
            throw new InvalidOperationException("Missing community dialog");
        }
        static void Invoke(Button button)
        {
            if (!button.IsEnabled) throw new InvalidOperationException("Disabled action");
            ((IInvokeProvider)new ButtonAutomationPeer(button).GetPattern(PatternInterface.Invoke)).Invoke();
        }
        static void Confirm(ContentDialog dialog) => Invoke(Descendants<Button>(dialog).Single(b => b.Name == "PrimaryButton"));
        try
        {
            communityTestDialog = null;
            for (int i = 0; i < 80 && (Navigation.SettingsItem == null || !Navigation.IsLoaded); i++) await Task.Delay(40);
            Navigation.SelectedItem = Navigation.SettingsItem;
            await Task.Delay(200);
            SelectSettingsSection("general");
            Button? account = null;
            for (int i = 0; i < 80 && account == null; i++)
            {
                await Task.Delay(40);
                SettingsPanel.UpdateLayout();
                account = Descendants<Button>(settingsSections["general"]).SingleOrDefault(b => b.IsLoaded && AutomationProperties.GetAutomationId(b) == "desktop-account");
            }
            if (account == null) throw new InvalidOperationException($"Unloaded account control: {SettingsPanel.Visibility}/{settingsSections["general"].Visibility}/{Navigation.SettingsItem != null}");
            if (!Equals(account.Content, SignInText)) throw new InvalidOperationException("Account entry missing");
            Navigation.SelectedItem = Navigation.MenuItems[0];
            ProfileExchange_Click(ProfileExchangeButton, new());
            var hub = await WaitDialog();
            var buttons = Descendants<Button>(hub).Where(b => AutomationProperties.GetAutomationId(b).StartsWith("exchange-")).ToList();
            if (buttons.Count != 5) throw new InvalidOperationException("Sharing actions missing");
            Invoke(buttons.Single(b => AutomationProperties.GetAutomationId(b) == "exchange-browse"));
            var browse = await WaitDialog(hub);
            var list = Descendants<ListView>(browse).Single();
            if (list.Items.Count != 1 || browse.IsPrimaryButtonEnabled) throw new InvalidOperationException("Unexpected default download");
            list.SelectedIndex = 0;
            await Task.Delay(70); Confirm(browse);
            var preview = await WaitDialog(browse);
            if (!Equals(preview.Title, T("导入预览", "Import preview"))) throw new InvalidOperationException("Import did not enter preview");
            preview.Hide();
            for (int i = 0; i < 80 && exchangeOpen; i++) await Task.Delay(40);
            if (exchangeOpen || current.Any(v => AllChannels()[v.Key].Value != v.Value) || !saved.SequenceEqual(state.MonitorPresets))
                throw new InvalidOperationException("Preview changed the library or device, or remained open");

            var presets = new[] { CommunityPreset(), CommunityPreset() };
            foreach (var isPublic in new[] { false, true })
            {
                var previous = communityTestDialog;
                var share = SharePresetsAsync(presets);
                var select = await WaitDialog(previous);
                var presetsList = Descendants<ListView>(select).Single();
                var publish = Descendants<CheckBox>(select).Single(b => b.Content is string);
                if (publish.IsChecked == true || select.IsPrimaryButtonEnabled) throw new InvalidOperationException("Unexpected default upload");
                if (isPublic) publish.IsChecked = true;
                presetsList.SelectedItems.Add(presetsList.Items[1]);
                await Task.Delay(70); Confirm(select);
                var review = await WaitDialog(select);
                if (!Equals(review.Title, isPublic ? PublicText : DraftText)) throw new InvalidOperationException("Incorrect sharing visibility");
                var expander = Descendants<Expander>(review).Single();
                expander.IsExpanded = true;
                await Task.Delay(150); review.UpdateLayout();
                var json = ((TextBox)expander.Content).Text;
                using var doc = System.Text.Json.JsonDocument.Parse(json);
                if (doc.RootElement.GetProperty("visibility").GetString() != (isPublic ? "public" : "draft") ||
                    json.Contains(presets[0].Name) || !json.Contains(presets[1].Name))
                    throw new InvalidOperationException("The upload preview did not match selection");
                review.Hide(); await share;
            }
            StartupLog.Write("PASS: account, community search, import preview, private draft, explicit publication, selected data and cancellation");
        }
        finally
        {
            if (communityTestDialog is { IsLoaded: true } open) open.Hide();
            communityTestDialog = null;
            selectedSettingsSection = section;
            Navigation.SelectedItem = before;
        }
    }
}
