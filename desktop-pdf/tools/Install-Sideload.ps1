# Installs a signed sideload build of Generic Print to PDF for the current user.
# Works in the inbox Windows PowerShell 5.1 and in PowerShell 7. Store installs need none of this.
#   1. trusts the package's signing certificate (one UAC prompt, only if not yet trusted;
#      releases signed by the GitHub release workflow chain to a Microsoft root and need none);
#   2. fetches the Microsoft VC++ desktop framework only if it is missing;
#   3. installs or updates the package and waits for both printer queues.
[CmdletBinding()]
param(
    [string]$Package,
    [string]$Certificate,
    [int]$QueueTimeoutSeconds = 120,
    [switch]$Offline,
    [switch]$RepairMissingQueues
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

function Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }
function Single([string]$Filter, [string]$What) {
    $found = @(Get-ChildItem -LiteralPath $PSScriptRoot -Filter $Filter -File)
    if ($found.Count -ne 1) { throw "Expected exactly one $What next to this script; pass -$What explicitly." }
    $found[0].FullName
}
function Read-ZipXml($Archive, [string]$Name) {
    $entry = $Archive.GetEntry($Name)
    if (-not $entry) { throw "Package is missing $Name." }
    $reader = [IO.StreamReader]::new($entry.Open())
    try { [xml]$reader.ReadToEnd() } finally { $reader.Dispose() }
}
function Repair-ExactPackageQueues($Installed, [switch]$Approved) {
    $prefix = "$($Installed.PackageFamilyName)_desktop-pdf:"
    $queues = @(Get-Printer | Where-Object { $_.PortName -like "$prefix*" })
    $missing = @('save-as', 'silent' | Where-Object {
        $kind = $_
        @($queues | Where-Object { $_.PortName -like "$prefix${kind}_*" }).Count -eq 0
    })
    if (-not $missing.Count) { return }
    if (-not $Approved) {
        $error = [InvalidOperationException]::new(
            "The exact package is installed, but these printer queues are missing: $($missing -join ', '). Repair requires your approval; it may recreate queues and change their settings.")
        $error.Data['MissingQueueRepair'] = $true
        throw $error
    }
    foreach ($queue in $queues) {
        if ($queue.JobCount -gt 0 -or $queue.PrinterStatus.ToString() -notin 'Normal', 'Idle' -or
            @(Get-PrintJob -PrinterName $queue.Name -ErrorAction Stop).Count -gt 0) {
            throw "Cannot repair while printer $($queue.Name) has jobs or is not ready. No repair was attempted."
        }
    }
    $manifest = Join-Path $Installed.InstallLocation 'AppxManifest.xml'
    if (-not (Test-Path -LiteralPath $manifest -PathType Leaf)) { throw 'Installed package manifest is missing; no repair was attempted.' }
    Step 'Repairing missing queues by re-registering the verified package for this user'
    Add-AppxPackage -Register $manifest -DisableDevelopmentMode -ErrorAction Stop
}
function Find-ExactInstalledPackage([string]$Path, [string]$Architecture, [string]$SignerThumbprint) {
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $stream = [IO.File]::Open($Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
    $archive = $null
    $innerStream = $null
    $inner = $null
    try {
        $signature = Get-AuthenticodeSignature -LiteralPath $Path
        if ($signature.Status -ne 'Valid' -or -not $signature.SignerCertificate -or
            $signature.SignerCertificate.Thumbprint -ne $SignerThumbprint) {
            throw "Package signature changed or is not valid: $($signature.StatusMessage)"
        }
        $archive = [IO.Compression.ZipArchive]::new($stream, [IO.Compression.ZipArchiveMode]::Read)
        $contents = $archive
        if ($Path -match '\.(msixbundle|appxbundle)$') {
            $bundle = Read-ZipXml $archive 'AppxMetadata/AppxBundleManifest.xml'
            $packages = @($bundle.SelectNodes('/*[local-name()="Bundle"]/*[local-name()="Packages"]/*[local-name()="Package"]') |
                Where-Object { $_.GetAttribute('Type') -ieq 'application' -and $_.GetAttribute('Architecture') -ieq $Architecture })
            if ($packages.Count -ne 1) { throw "Expected one $Architecture application package in bundle; found $($packages.Count)." }
            $entry = $archive.GetEntry($packages[0].GetAttribute('FileName'))
            if (-not $entry) { throw 'Bundle application package is missing.' }
            $innerStream = [IO.MemoryStream]::new()
            $entryStream = $entry.Open()
            try { $entryStream.CopyTo($innerStream) } finally { $entryStream.Dispose() }
            $innerStream.Position = 0
            $inner = [IO.Compression.ZipArchive]::new($innerStream, [IO.Compression.ZipArchiveMode]::Read)
            $contents = $inner
        }
        $manifest = Read-ZipXml $contents 'AppxManifest.xml'
        $identity = $manifest.SelectSingleNode('/*[local-name()="Package"]/*[local-name()="Identity"]')
        if (-not $identity) { throw 'Package identity is missing.' }
        $name = $identity.GetAttribute('Name')
        $publisher = $identity.GetAttribute('Publisher')
        $version = $identity.GetAttribute('Version')
        $packageArch = $identity.GetAttribute('ProcessorArchitecture')
        if (-not $name -or -not $publisher -or -not $version -or $packageArch -ine $Architecture) {
            throw 'Package identity or architecture is invalid.'
        }
        $matches = @(Get-AppxPackage -Name $name | Where-Object {
            $_.Name -ceq $name -and $_.Publisher -ceq $publisher -and $_.Version.ToString() -ceq $version -and
            $_.Architecture.ToString() -ieq $packageArch
        })
        if ($matches.Count -eq 0) { return $null }
        if ($matches.Count -ne 1 -or $matches[0].Status.ToString() -cne 'Ok') {
            throw "Installed $name $version is ambiguous or unhealthy; refusing to redeploy it automatically."
        }
        $installed = $matches[0]
        $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
        $sha = [Security.Cryptography.SHA256]::Create()
        try {
            foreach ($file in $contents.Entries) {
                if (-not $file.Name) { continue }
                $relative = $file.FullName
                if ($relative -ceq '[Content_Types].xml') { continue }
                if ($relative -match '(^/|\\|:|(^|/)\.\.?(/|$)|//)' -or -not $seen.Add($relative)) {
                    throw "Invalid package entry: $relative"
                }
                $target = Join-Path $installed.InstallLocation $relative.Replace('/', '\')
                if (-not (Test-Path -LiteralPath $target -PathType Leaf)) {
                    throw "Installed package payload is missing $relative; refusing to redeploy automatically."
                }
                $expected = $file.Open()
                try { $expectedHash = $sha.ComputeHash($expected) } finally { $expected.Dispose() }
                $actual = [IO.File]::OpenRead($target)
                try { $actualHash = $sha.ComputeHash($actual) } finally { $actual.Dispose() }
                if ([Convert]::ToBase64String($expectedHash) -cne [Convert]::ToBase64String($actualHash)) {
                    throw "Installed package payload differs at $relative; refusing to redeploy automatically."
                }
            }
        } finally { $sha.Dispose() }
        $installed
    } finally {
        if ($inner) { $inner.Dispose() }
        if ($innerStream) { $innerStream.Dispose() }
        if ($archive) { $archive.Dispose() }
        $stream.Dispose()
    }
}

$os = [Environment]::OSVersion.Version
if ($os.Build -lt 26100) { throw "Windows 11 24H2 (build 26100) or later is required; this is build $($os.Build)." }
$arch = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString().ToLowerInvariant()
if ($arch -notin 'x64', 'arm64') { throw "Unsupported Windows architecture $arch." }

if (-not $Package) {
    $Package = @(Get-ChildItem -LiteralPath $PSScriptRoot -File | Where-Object { $_.Extension -in '.msixbundle', '.msix' } |
        Sort-Object { $_.Extension -ne '.msixbundle' } | Select-Object -First 1 | ForEach-Object FullName)
    if (-not $Package) { throw 'No .msixbundle or .msix next to this script; pass -Package.' }
    $Package = "$Package"
}
$Package = (Resolve-Path -LiteralPath $Package).Path
$signature = Get-AuthenticodeSignature -LiteralPath $Package
if (-not $signature.SignerCertificate) { throw "$Package is not signed." }
$signer = $signature.SignerCertificate
if ($Offline -and $signature.Status -ne 'Valid') {
    throw 'Offline installation requires an already trusted package signature; no certificate will be imported.'
}

Step "Certificate $($signer.Subject) ($($signer.Thumbprint))"
$trusted = @(Get-ChildItem Cert:\LocalMachine\TrustedPeople, Cert:\LocalMachine\Root |
    Where-Object Thumbprint -eq $signer.Thumbprint).Count -gt 0
if ($signature.Status -eq 'Valid') {
    # The signature verifies and the signer chains to a trusted root (Azure Artifact Signing releases).
    Write-Host '    trusted by Windows (no certificate import needed)'
} elseif ($trusted) {
    Write-Host '    already trusted'
} else {
    if (-not $Certificate) { $Certificate = Single '*.cer' 'Certificate' }
    $certPath = (Resolve-Path -LiteralPath $Certificate).Path
    $file = [Security.Cryptography.X509Certificates.X509Certificate2]::new($certPath)
    if ($file.Thumbprint -ne $signer.Thumbprint) { throw "$Certificate is not the certificate that signed $Package." }
    Write-Host '    adding it to Local Machine > Trusted People (approve the UAC prompt)'
    $command = "Import-Certificate -FilePath '$($certPath -replace "'", "''")' -CertStoreLocation Cert:\LocalMachine\TrustedPeople | Out-Null"
    $process = Start-Process -FilePath "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -Verb RunAs -Wait -PassThru `
        -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', $command)
    if ($process.ExitCode -ne 0) { throw "Certificate import failed ($($process.ExitCode))." }
}
$signature = Get-AuthenticodeSignature -LiteralPath $Package
if ($signature.Status -ne 'Valid' -or -not $signature.SignerCertificate -or
    $signature.SignerCertificate.Thumbprint -ne $signer.Thumbprint) {
    throw "Package signature is not valid and trusted: $($signature.StatusMessage)"
}

$dependencies = @()
$framework = 'Microsoft.VCLibs.140.00.UWPDesktop'
$present = @(Get-AppxPackage -Name $framework | Where-Object {
    $_.Architecture.ToString().ToLowerInvariant() -eq $arch -and [version]$_.Version -ge [version]'14.0.30704.0' })
Step "Framework $framework ($arch)"
if ($present.Count -gt 0) {
    Write-Host "    present ($($present[0].Version))"
} else {
    if ($Offline) { throw "Required $arch framework is missing; offline installation will not download it." }
    $url = "https://aka.ms/Microsoft.VCLibs.$arch.14.00.Desktop.appx"
    $download = Join-Path ([IO.Path]::GetTempPath()) "Microsoft.VCLibs.$arch.14.00.Desktop.appx"
    Write-Host "    downloading $url"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $url -OutFile $download -UseBasicParsing
    $dependencies += $download
}

Step "Checking installed package against $([IO.Path]::GetFileName($Package))"
$installed = Find-ExactInstalledPackage $Package $arch $signer.Thumbprint
if ($installed) {
    foreach ($dependency in $dependencies) { Add-AppxPackage -Path $dependency }
    Write-Host "    exact package already installed; skipping redeployment"
    Repair-ExactPackageQueues $installed -Approved:$RepairMissingQueues
    if ($RepairMissingQueues) {
        $installed = Find-ExactInstalledPackage $Package $arch $signer.Thumbprint
    }
} else {
    Step "Installing $([IO.Path]::GetFileName($Package))"
    $deployment = @{ Path = $Package }
    if ($dependencies.Count) { $deployment.DependencyPath = $dependencies }
    if (-not $Offline) { $deployment.ForceApplicationShutdown = $true }
    Add-AppxPackage @deployment
    $installed = Find-ExactInstalledPackage $Package $arch $signer.Thumbprint
}
if (-not $installed) { throw 'Package installed but could not be found for this user.' }
Write-Host "    $($installed.PackageFullName)"

Step 'Waiting for the printer queues'
$deadline = (Get-Date).AddSeconds($QueueTimeoutSeconds)
do {
    $queues = @(Get-Printer | Where-Object { $_.PortName -like "$($installed.PackageFamilyName)_desktop-pdf:*" })
    if ($queues.Count -ge 2) { break }
    Start-Sleep -Seconds 2
} while ((Get-Date) -lt $deadline)
foreach ($queue in $queues) { Write-Host "    $($queue.Name)" }
if ($queues.Count -lt 2) { throw "Only $($queues.Count) of 2 queues appeared within $QueueTimeoutSeconds s; sign out and in, then run VerifyInstall.ps1." }

$verify = Join-Path $PSScriptRoot 'VerifyInstall.ps1'
if (-not (Test-Path -LiteralPath $verify -PathType Leaf)) { throw 'VerifyInstall.ps1 is required to verify the installation.' }
Step 'Verifying'
$report = & $verify -PackageName $installed.Name
$verifyExit = $LASTEXITCODE
$report | ForEach-Object { Write-Host $_ }
if ($verifyExit -ne 0) { throw "VerifyInstall reported a problem (exit $verifyExit)." }
$verification = ($report -join "`n") | ConvertFrom-Json
if (-not $verification.ok -or $null -eq $verification.warnings) {
    throw 'VerifyInstall returned an invalid success report.'
}
if ($verification.warnings) {
    Write-Warning 'Save As printer capability checks did not all pass. Its default may be 600 dpi instead of 300 dpi; Windows may silently substitute selected settings. Other advertised options are not fully validated.'
}
Step 'Done. Print to "Generic Print to PDF" to choose a file name; use generic-pdf.exe with the (Silent) queue for automation.'
