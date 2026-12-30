param(
    [Parameter(Mandatory)][string[]]$Path,
    [string]$CertificateThumbprint
)
$ErrorActionPreference = 'Stop'
foreach ($target in $Path) {
    $signature = Get-AuthenticodeSignature -LiteralPath $target
    if ($CertificateThumbprint -and (
        $signature.Status -ne 'Valid' -or $signature.SignatureType -ne 'Authenticode' -or
        $signature.SignerCertificate.Thumbprint -ne $CertificateThumbprint -or
        -not $signature.TimeStamperCertificate
    )) {
        throw "Expected a valid embedded signature from the selected publisher with a timestamp: $target"
    }
    [pscustomobject][ordered]@{
        file = [IO.Path]::GetFileName($target)
        status = [string]$signature.Status
        publisher = $signature.SignerCertificate.Subject
        thumbprint = $signature.SignerCertificate.Thumbprint
        timestamped = [bool]$signature.TimeStamperCertificate
    }
}
