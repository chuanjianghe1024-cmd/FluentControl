#requires -Version 7.2
<#
.SYNOPSIS
Build and verify an unsigned x64 MSIX from a clean, self-contained publish folder.
.EXAMPLE
./scripts/Build-StorePackage.ps1 -LayoutTest -PublishDirectory publish
.EXAMPLE
./scripts/Build-StorePackage.ps1 -Name $identity.Name -Publisher $identity.Publisher -PublisherDisplayName $identity.PublisherDisplayName
.NOTES
Use the exact three Product identity values from Partner Center. The default
version is 1.3.<FluentControl.exe FileBuildPart>.0. No signing or installation.
#>
[CmdletBinding()]
param(
    [string]$PublishDirectory = (Join-Path $PSScriptRoot '../publish'),
    [switch]$LayoutTest,
    [string]$Name,
    [string]$Publisher,
    [string]$PublisherDisplayName,
    [string]$Version,
    [string]$MakeAppxPath
)
$ErrorActionPreference = 'Stop'
if (-not $IsWindows) { throw 'Windows and the Windows 10/11 SDK are required.' }
$repo = Split-Path -Parent $PSScriptRoot
$displayName = 'FluentControl'
if ($LayoutTest) {
    if ($PSBoundParameters.Keys | Where-Object { $_ -in 'Name','Publisher','PublisherDisplayName' }) {
        throw 'Do not mix -LayoutTest with a Partner Center identity.'
    }
    Write-Warning 'LAYOUT TEST ONLY - DO NOT UPLOAD. The identity is temporary.'
    $Name = 'FluentControl.LayoutTest'
    $Publisher = 'CN=FluentControl Layout Test'
    $PublisherDisplayName = 'FluentControl Layout Test'
    $displayName = 'FluentControl Layout Test - DO NOT UPLOAD'
} else {
    if ($Name -cnotmatch '\A[A-Za-z0-9.-]{3,50}\z' -or $Name -eq 'FluentControl.LayoutTest' -or
        $Publisher -notmatch '\ACN=\S' -or $Publisher -eq 'CN=FluentControl Layout Test' -or
        [string]::IsNullOrWhiteSpace($PublisherDisplayName) -or $PublisherDisplayName -eq 'FluentControl Layout Test' -or
        $PublisherDisplayName.Trim() -ne $PublisherDisplayName -or $Publisher.Trim() -ne $Publisher -or
        ($Publisher + $PublisherDisplayName) -match '[\x00-\x1f]') {
        throw 'Provide exact Partner Center -Name, -Publisher (CN=...) and -PublisherDisplayName or use -LayoutTest.'
    }
    $null = [System.Security.Cryptography.X509Certificates.X500DistinguishedName]::new($Publisher)
}

function Assert-NoLink([IO.FileSystemInfo]$Item) {
    while ($null -ne $Item) {
        if (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $Item.LinkType) {
            throw "Links are not allowed: $($Item.FullName)"
        }
        $Item = if ($Item.PSIsContainer) { $Item.Parent } else { $Item.Directory }
    }
}

$source = Get-Item -LiteralPath $PublishDirectory -Force
if (-not ($source -is [IO.DirectoryInfo])) { throw 'Expected a local publish directory.' }
Assert-NoLink $source
$publish = $source.FullName
$icon = Get-Item -LiteralPath (Join-Path $repo 'docs/assets/app-icon.png')
Assert-NoLink $icon
$artifacts = Join-Path $repo 'artifacts'
if (Test-Path -LiteralPath $artifacts) { Assert-NoLink (Get-Item -LiteralPath $artifacts -Force) }
if ($artifacts.StartsWith($publish.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase) -or $artifacts -eq $publish.TrimEnd('\')) {
    throw 'Publish input must not contain the artifacts directory.'
}

# Allow the runtime files and the exact application assets. Fail closed on
# unexpected documents, config, keys, installers, links or hidden files.
$apps = 'FluentControl', 'FluentControl.DdcHost', 'FluentControl.FcsGateway'
$required = @(
    'coreclr.dll', 'hostfxr.dll', 'hostpolicy.dll', 'Microsoft.UI.Xaml.dll',
    'Microsoft.UI.pri', 'Microsoft.UI.Xaml.Controls.pri', 'Microsoft.WindowsAppRuntime.pri',
    'Assets\FluentControl.ico', 'LICENSE.txt', 'fcs-script-runner.py',
    'esptool\esptool.exe', 'esptool\fcs-recovery.exe', 'esptool\LICENSE-esptool.txt'
)
foreach ($app in $apps) {
    $required += "$app.exe", "$app.dll", "$app.deps.json", "$app.runtimeconfig.json"
}
$allowed = $required + @(
    'FluentControl.pri', 'resources.pri', 'createdump.exe', 'RestartAgent.exe',
    'esptool\esp_rfc2217_server.exe', 'esptool\espsecure.exe', 'esptool\espefuse.exe',
    'esptool\LICENSE', 'esptool\README.md', 'esptool\worker.py',
    'Microsoft.UI.Xaml\Assets\map.html', 'Microsoft.UI.Xaml\Assets\NoiseAsset_256x256_PNG.png'
)
$files = @{}
foreach ($item in Get-ChildItem -LiteralPath $publish -Recurse -Force) {
    $relative = [IO.Path]::GetRelativePath($publish, $item.FullName)
    if (($item.Attributes -band ([IO.FileAttributes]::ReparsePoint -bor [IO.FileAttributes]::Hidden)) -or
        $item.LinkType -or $item.Name.StartsWith('.')) { throw "Hidden file or link in publish: $relative" }
    if ($item.PSIsContainer -or $item.Extension -in '.pdb','.dbg') { continue }
    if ($relative -notin $allowed -and
        $relative -notmatch '\A[\w.-]+\.(dll|winmd)\z' -and
        $relative -notmatch '\A[a-z]{2,3}(-[a-z0-9]+)+\\(Microsoft\.UI\.Xaml(\.Phone)?\.dll\.mui|[\w.-]+\.resources\.dll)\z') {
        throw "Unexpected file in publish: $relative. Use a clean Windows x64 publish folder."
    }
    $files[$relative] = $item.FullName
}
foreach ($file in $required) {
    if (-not $files.ContainsKey($file)) { throw "Missing required file: $file" }
}
if (-not ($files['FluentControl.pri'] -or $files['resources.pri'])) { throw 'Application PRI is missing.' }
foreach ($app in $apps) {
    $config = Get-Content -LiteralPath $files["$app.runtimeconfig.json"] -Raw | ConvertFrom-Json
    if ($config.runtimeOptions.framework -or $config.runtimeOptions.frameworks -or
        'Microsoft.NETCore.App' -notin $config.runtimeOptions.includedFrameworks.name) {
        throw "$app must be self-contained."
    }
    $reader = [IO.BinaryReader]::new([IO.File]::OpenRead($files["$app.exe"]))
    try {
        $reader.BaseStream.Position = 0x3c
        $reader.BaseStream.Position = $reader.ReadUInt32()
        if ($reader.ReadUInt32() -ne 0x4550 -or $reader.ReadUInt16() -ne 0x8664) { throw "$app must target x64." }
    } finally { $reader.Dispose() }
}
$info = [Diagnostics.FileVersionInfo]::GetVersionInfo($files['FluentControl.exe'])
if (-not $info.FileVersion) { throw 'Missing FluentControl.exe file version.' }
$build = $info.FileBuildPart
if (-not $PSBoundParameters.ContainsKey('Version')) { $Version = "1.3.$build.0" }
if ($Version -notmatch '\A[1-9][0-9]{0,4}(\.(0|[1-9][0-9]{0,4})){2}\.0\z' -or
    ([version]$Version).Major -gt 65535 -or ([version]$Version).Minor -gt 65535 -or ([version]$Version).Build -ne $build) {
    throw "Expected a four-part Store version major.minor.$build.0 with fields <= 65535 and major >= 1."
}
if (-not $MakeAppxPath) {
    $sdk = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Windows Kits\10\bin\*\x64\makeappx.exe'
    $nuget = Join-Path $env:USERPROFILE '.nuget\packages\microsoft.windows.sdk.buildtools\*\bin\*\x64\makeappx.exe'
    $tool = Get-ChildItem -Path $sdk,$nuget -File -ErrorAction SilentlyContinue |
        Sort-Object { [version]$_.Directory.Parent.Name } -Descending | Select-Object -First 1
    if (-not $tool) { throw 'Install the Windows SDK or provide -MakeAppxPath.' }
    $MakeAppxPath = $tool.FullName
}
$tool = Get-Item -LiteralPath $MakeAppxPath
if ($tool.Name -ne 'makeappx.exe' -or $tool.PSIsContainer) { throw 'Expected makeappx.exe.' }
Assert-NoLink $tool

$tag = if ($LayoutTest) { 'LAYOUT-ONLY-DO-NOT-UPLOAD' } else { 'Store' }
$out = Join-Path $artifacts ("msix-$tag-" + [guid]::NewGuid().ToString('N').Substring(0,8))
$layout = Join-Path $out 'layout'
$check = Join-Path $out 'unpacked'
$package = Join-Path $out "FluentControl-$Version-x64-$tag-UNSIGNED.msix"
$null = New-Item -ItemType Directory -Path $out
$null = New-Item -ItemType Directory -Path $layout
foreach ($relative in $files.Keys) {
    $path = Join-Path $layout $relative
    $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
    [IO.File]::Copy($files[$relative], $path)
}
$expected = $files.Clone()
Add-Type -AssemblyName System.Drawing.Common
$image = [Drawing.Image]::FromFile($icon.FullName)
try {
    foreach ($size in 50,44,150) {
        $asset = if ($size -eq 50) { 'Assets\StoreLogo.png' } else { "Assets\Square$($size)x$($size)Logo.png" }
        $expected[$asset] = Join-Path $layout $asset
        $bitmap = [Drawing.Bitmap]::new($size, $size)
        try {
            $graphics = [Drawing.Graphics]::FromImage($bitmap)
            try {
                $graphics.InterpolationMode = [Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
                $graphics.PixelOffsetMode = [Drawing.Drawing2D.PixelOffsetMode]::HighQuality
                $graphics.DrawImage($image, 0, 0, $size, $size)
            } finally { $graphics.Dispose() }
            $bitmap.Save($expected[$asset], [Drawing.Imaging.ImageFormat]::Png)
        } finally { $bitmap.Dispose() }
    }
} finally { $image.Dispose() }

$publisherXml = [Security.SecurityElement]::Escape($Publisher)
$publisherDisplayXml = [Security.SecurityElement]::Escape($PublisherDisplayName)
$expected['AppxManifest.xml'] = Join-Path $layout 'AppxManifest.xml'
@"
<?xml version="1.0" encoding="utf-8"?>
<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"
 xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10"
 xmlns:uap10="http://schemas.microsoft.com/appx/manifest/uap/windows10/10"
 xmlns:desktop="http://schemas.microsoft.com/appx/manifest/desktop/windows10"
 xmlns:rescap="http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities"
 IgnorableNamespaces="uap uap10 desktop rescap">
  <Identity Name="$Name" Publisher="$publisherXml" Version="$Version" ProcessorArchitecture="x64"/>
  <Properties>
    <DisplayName>$displayName</DisplayName>
    <PublisherDisplayName>$publisherDisplayXml</PublisherDisplayName>
    <Logo>Assets\StoreLogo.png</Logo>
  </Properties>
  <Resources>
    <Resource Language="zh-CN"/><Resource Language="zh-TW"/><Resource Language="en-US"/>
    <Resource Language="ja-JP"/><Resource Language="ko-KR"/><Resource Language="de-DE"/>
    <Resource Language="fr-FR"/><Resource Language="es-ES"/>
  </Resources>
  <Dependencies>
    <TargetDeviceFamily Name="Windows.Desktop" MinVersion="10.0.19041.0" MaxVersionTested="10.0.26100.0"/>
  </Dependencies>
  <Applications>
    <Application Id="FluentControl" Executable="FluentControl.exe" uap10:RuntimeBehavior="packagedClassicApp" uap10:TrustLevel="mediumIL">
      <uap:VisualElements DisplayName="$displayName" Description="FluentControl" BackgroundColor="transparent"
       Square150x150Logo="Assets\Square150x150Logo.png" Square44x44Logo="Assets\Square44x44Logo.png"/>
      <Extensions>
        <uap:Extension Category="windows.protocol"><uap:Protocol Name="fluentcontrol"/></uap:Extension>
        <desktop:Extension Category="windows.startupTask" Executable="FluentControl.exe" EntryPoint="Windows.FullTrustApplication" uap10:Parameters="--background">
          <desktop:StartupTask TaskId="FCBackground" Enabled="false" DisplayName="$displayName"/>
        </desktop:Extension>
      </Extensions>
    </Application>
  </Applications>
  <Capabilities><rescap:Capability Name="runFullTrust"/></Capabilities>
</Package>
"@ | Set-Content -LiteralPath $expected['AppxManifest.xml'] -Encoding utf8NoBOM

# Keep SDK semantic validation enabled and leave the logs beside the package.
& $tool.FullName pack /d $layout /p $package /v *> "$out\pack.log"
if ($LASTEXITCODE) { Get-Content -LiteralPath "$out\pack.log" -Tail 10; throw "MakeAppx pack failed. See $out\pack.log" }
& $tool.FullName unpack /p $package /d $check /v *> "$out\unpack.log"
if ($LASTEXITCODE) { Get-Content -LiteralPath "$out\unpack.log" -Tail 10; throw "MakeAppx unpack failed. See $out\unpack.log" }
foreach ($relative in $expected.Keys) {
    $actual = Get-FileHash -LiteralPath (Join-Path $check $relative) -Algorithm SHA256
    if ($actual.Hash -ne (Get-FileHash -LiteralPath $expected[$relative] -Algorithm SHA256).Hash) {
        throw "Unpacked file hash mismatch: $relative"
    }
}
[pscustomobject]@{
    Package = $package
    LayoutTest = [bool]$LayoutTest
    Signed = $false
    Name = $Name
    Version = $Version
    FileVersion = $info.FileVersion
    VerifiedPayloadFiles = $files.Count
    VerifiedGeneratedFiles = $expected.Count - $files.Count
    Bytes = (Get-Item -LiteralPath $package).Length
    SHA256 = (Get-FileHash -LiteralPath $package -Algorithm SHA256).Hash
} | ConvertTo-Json | Tee-Object -FilePath "$out\verified.json"
