using System.Runtime.InteropServices;
using Microsoft.Windows.AppLifecycle;
using Windows.ApplicationModel.Activation;

namespace FluentControl.Services;

/// <summary>Resolve MSIX activation once on the UI thread, before dispatching to another instance.</summary>
internal static class PackageActivation
{
    // Non-packaged processes receive APPMODEL_ERROR_NO_PACKAGE. Do not fall back
    // to a standalone installer on an unexpected identity lookup error.
    private const int NoPackage = 15700;
    [DllImport("kernel32.dll", ExactSpelling = true)]
    private static extern int GetCurrentPackageFullName(ref uint length, nint fullName);

    internal static bool HasIdentity { get; } = IsPackaged();
    internal static bool Background { get; private set; }
    internal static string? Subscription { get; private set; }

    private static bool IsPackaged()
    {
        uint length = 0;
        return GetCurrentPackageFullName(ref length, 0) != NoPackage;
    }

    internal static void Initialize()
    {
        string[] args = Environment.GetCommandLineArgs();
        Background = args.Contains("--background");
        Subscription = args.FirstOrDefault(x => DeviceSignals.LinkIdentity(x) is not null);
        if (!HasIdentity) return;
        try
        {
            var activation = Microsoft.Windows.AppLifecycle.AppInstance.GetCurrent().GetActivatedEventArgs();
            if (activation.Kind == ExtendedActivationKind.StartupTask)
                Background = true;
            if (activation.Kind == ExtendedActivationKind.Protocol &&
                activation.Data is IProtocolActivatedEventArgs protocol)
            {
                string link = protocol.Uri.AbsoluteUri;
                Subscription = DeviceSignals.LinkIdentity(link) is not null ? link : null;
            }
        }
        catch (Exception ex)
        {
            // No activation payload or pairing information belongs in startup logs.
            StartupLog.Write($"Package activation unavailable (0x{ex.HResult:X8})");
        }
    }
}
