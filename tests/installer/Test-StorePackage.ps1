#requires -Version 7.2
# Exercise packaging guards and inspect the layout-test archive without installing it.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$PublishDirectory,
    [Parameter(Mandatory)][string]$Report
)
$ErrorActionPreference = 'Stop'
$builder = Join-Path $PSScriptRoot '../../scripts/Build-StorePackage.ps1'
function Assert-Rejected([hashtable]$Arguments, [string]$Expected) {
    $message = ''
    try { & $builder -PublishDirectory $PublishDirectory @Arguments -WarningAction SilentlyContinue | Out-Null }
    catch { $message = $_.Exception.Message }
    if (-not $message.StartsWith($Expected)) { throw "Expected '$Expected', got '$message'." }
}
Assert-Rejected @{} 'Provide exact Partner Center'
Assert-Rejected @{LayoutTest=$true; Name='Example.Product'} 'Do not mix'
Assert-Rejected @{Name='FluentControl.LayoutTest';Publisher='CN=Example';PublisherDisplayName='Example'} 'Provide exact Partner Center'
foreach ($invalid in '0.3.1.0','1.3.1.1','1.3.1','65536.1.1.0') {
    Assert-Rejected @{LayoutTest=$true; Version=$invalid} 'Expected a four-part'
}

$info = Get-Content -LiteralPath $Report -Raw | ConvertFrom-Json
if (-not $info.LayoutTest -or $info.Signed -or $info.Name -cne 'FluentControl.LayoutTest' -or
    $info.Package -notlike '*DO-NOT-UPLOAD-UNSIGNED.msix' -or $info.VerifiedGeneratedFiles -ne 4 -or
    (Get-FileHash -LiteralPath $info.Package -Algorithm SHA256).Hash -cne $info.SHA256) {
    throw 'Expected an intact unsigned layout-test report and archive.'
}
$zip = [IO.Compression.ZipFile]::OpenRead($info.Package)
try {
    $reader = [IO.StreamReader]::new($zip.GetEntry('AppxManifest.xml').Open())
    try { [xml]$manifest = $reader.ReadToEnd() } finally { $reader.Dispose() }
    $app = $manifest.Package.Applications.Application
    $startup = $app.Extensions.Extension | Where-Object Category -EQ 'windows.startupTask'
    $protocol = $app.Extensions.Extension | Where-Object Category -EQ 'windows.protocol'
    if ($manifest.Package.Identity.Name -cne $info.Name -or
        $manifest.Package.Identity.Version -cne $info.Version -or
        $manifest.Package.Identity.ProcessorArchitecture -cne 'x64' -or
        $manifest.Package.Resources.Resource.Count -ne 8 -or
        $app.Executable -cne 'FluentControl.exe' -or
        $startup.StartupTask.Enabled -cne 'false' -or
        $protocol.Protocol.Name -cne 'fluentcontrol' -or $zip.GetEntry('AppxSignature.p7x')) {
        throw 'Unexpected identity, application, activation settings or signature.'
    }
    foreach ($required in 'FluentControl.exe','FluentControl.DdcHost.exe','FluentControl.FcsGateway.exe','esptool/fcs-recovery.exe') {
        if (-not $zip.GetEntry($required)) { throw "Missing $required." }
    }
} finally { $zip.Dispose() }
Write-Output 'MSIX guards, archive, identity, locales and activation checks passed.'
