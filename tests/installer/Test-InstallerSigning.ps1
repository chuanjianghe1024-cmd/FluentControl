# Offline fixtures only. Neither the signing provider nor Windows Installer runs.
$ErrorActionPreference = 'Stop'
$root = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$temp = (Resolve-Path -LiteralPath ([IO.Path]::GetTempPath())).Path
$fixture = Join-Path $temp ('fc-signing-' + [guid]::NewGuid())
$thumbprint = 'A' * 40
$signing = @{ CertificateThumbprint = $thumbprint; TimestampUrl = 'https://timestamp.invalid/' }
$signed = [Collections.Generic.List[string]]::new()
$summary = $env:GITHUB_STEP_SUMMARY

function Assert-BuildFailure([scriptblock]$Operation, [string]$Expected) {
    $failure = $null
    try { & $Operation | Out-Null } catch { $failure = $_.Exception.Message }
    if (-not $failure -or -not $failure.StartsWith($Expected)) { throw "Expected '$Expected', got '$failure'." }
}

function Get-AuthenticodeSignature([string]$LiteralPath) {
    if (-not $signed.Contains([IO.Path]::GetFileName($LiteralPath))) { return @{ Status = 'NotSigned' } }
    return $result
}

function dotnet {
    if ($args[3] -eq 'build') {
        $output = $args[[array]::IndexOf($args, '-o') + 1]
        Set-Content -LiteralPath $output -Value 'test MSI'
    }
    Set-Variable -Scope 1 -Name LASTEXITCODE -Value 0
}

try {
    # Keep fake versions, publisher data and hashes out of real build summaries.
    $env:GITHUB_STEP_SUMMARY = $null
    New-Item "$fixture/scripts", "$fixture/.config", "$fixture/installer/FluentControl.Setup",
        "$fixture/publish/Assets", "$fixture/publish/esptool" -ItemType Directory -Force | Out-Null
    foreach ($name in @('Build-Msi.ps1', 'Build-Setup.ps1', 'Get-ArtifactSignature.ps1')) {
        Copy-Item -LiteralPath "$root/scripts/$name" -Destination "$fixture/scripts/"
    }
    Copy-Item -LiteralPath "$root/.config/dotnet-tools.json" -Destination "$fixture/.config/"
    Copy-Item -LiteralPath "$root/installer/FluentControl.Setup/FluentControl.Setup.csproj" -Destination "$fixture/installer/FluentControl.Setup/"
    @'
param([string[]]$Path, $CertificateThumbprint, $TimestampUrl, [switch]$MachineStore, $SignToolPath)
foreach ($file in $Path) {
    $signed.Add([IO.Path]::GetFileName($file))
    Add-Content -LiteralPath $file -Value 'signed'
}
'@ | Set-Content -LiteralPath "$fixture/scripts/Sign-Artifacts.ps1"
    $result = @{
        Status = 'Valid'; SignatureType = 'Authenticode'; TimeStamperCertificate = $true
        SignerCertificate = @{ Thumbprint = $thumbprint; Subject = 'Test publisher' }
    }
    $msiBuild = "$fixture/scripts/Build-Msi.ps1"
    $setupBuild = "$fixture/scripts/Build-Setup.ps1"
    foreach ($build in @($msiBuild, $setupBuild)) {
        Assert-BuildFailure { & $build -RequireSigned } 'A signed release requires'
        Assert-BuildFailure { & $build -TimestampUrl $signing.TimestampUrl } 'A signed release requires'
        Assert-BuildFailure { & $build -CertificateThumbprint $thumbprint } 'Provide'
    }

    $apps = @('FluentControl', 'FluentControl.DdcHost', 'FluentControl.FcsGateway')
    $owned = @($apps | ForEach-Object { "$_.exe"; "$_.dll" })
    foreach ($file in $owned + @('FluentControl.pri', 'coreclr.dll', 'Microsoft.UI.Xaml.dll', 'Assets/FluentControl.ico',
            'FluentControl.DdcHost.deps.json', 'FluentControl.FcsGateway.deps.json', 'esptool/esptool.exe')) {
        Set-Content -LiteralPath "$fixture/publish/$file" -Value 'fixture'
    }
    foreach ($app in $apps) { Set-Content -LiteralPath "$fixture/publish/$app.runtimeconfig.json" -Value '{"runtimeOptions":{}}' }
    $msiName = 'FluentControl-0.3.0-x64.msi'
    $report = "$fixture/artifacts/obj/msi-0.3.0/signatures.json"
    & $msiBuild 6>$null | Out-Null
    $unsigned = Get-Content -LiteralPath $report -Raw | ConvertFrom-Json
    if ($signed.Count -or $unsigned.Count -ne 7 -or ($unsigned | Where-Object status -ne 'NotSigned')) {
        throw 'The unsigned developer build must not request signing.'
    }
    Assert-BuildFailure { & $msiBuild -RequireSigned @signing } 'Missing required offline payload: esptool/fcs-recovery.exe'
    Set-Content -LiteralPath "$fixture/publish/esptool/fcs-recovery.exe" -Value 'worker'
    & $msiBuild -RequireSigned @signing 6>$null | Out-Null
    $expected = $owned + @('fcs-recovery.exe', $msiName)
    $recorded = Get-Content -LiteralPath $report -Raw | ConvertFrom-Json
    if (($signed -join ',') -ne ($expected -join ',') -or ($recorded.file -join ',') -ne ($expected -join ',')) {
        throw 'Unexpected signing targets or incomplete signature report.'
    }
    $payload = Get-Content -LiteralPath "$fixture/artifacts/obj/msi-0.3.0/payload.json" -Raw | ConvertFrom-Json
    foreach ($item in $payload) {
        if ($item.sha256 -ne (Get-FileHash -LiteralPath "$fixture/publish/$($item.path)" -Algorithm SHA256).Hash) {
            throw "The payload manifest must reflect post-signing contents: $($item.path)"
        }
    }
    # Verify the embedded MSI before opening Windows Installer, even if the
    # signer supplied a thumbprint without explicitly passing -RequireSigned.
    function New-Object { throw 'Reached MSI metadata check' }
    Assert-BuildFailure { & $setupBuild @signing } 'Reached MSI metadata check'
    foreach ($case in @(
        @{ Status = 'NotSigned' }, @{ Status = 'HashMismatch' }, @{ SignatureType = 'Catalog' },
        @{ TimeStamperCertificate = $null }, @{ SignerCertificate = @{ Thumbprint = 'B' * 40; Subject = 'Test publisher' } }
    )) {
        $valid = $result
        $result = $valid.Clone()
        foreach ($key in $case.Keys) { $result[$key] = $case[$key] }
        Assert-BuildFailure { & $setupBuild @signing } 'Expected a valid embedded signature'
        Assert-BuildFailure { & $setupBuild @signing -RequireSigned } 'Expected a valid embedded signature'
        $result = $valid
    }
    Write-Host 'PASS: unsigned builds, signing targets, payload digests, publisher and timestamp checks (offline fixtures).'
}
finally {
    $env:GITHUB_STEP_SUMMARY = $summary
    if ((Split-Path -Parent $fixture).TrimEnd('\','/') -eq $temp.TrimEnd('\','/') -and
        (Split-Path -Leaf $fixture) -match '^fc-signing-[a-f0-9-]{36}$' -and (Test-Path -LiteralPath $fixture)) {
        Remove-Item -LiteralPath $fixture -Recurse -Force
    }
}
