#Requires -Version 5.1
#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Setup,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$ExpectedSetupSha256,
    [Parameter(Mandatory)][string]$OutputDirectory
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($env:GITHUB_ACTIONS -cne 'true' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted') {
    throw 'Destructive isolation test: run only on a fresh disposable GitHub-hosted Windows runner, never a user PC.'
}
$env:PSModulePath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\Modules'
$inputs = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'inputs.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$architecture = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString().ToLowerInvariant()
if ([Environment]::OSVersion.Version.Build -lt 26100 -or $architecture -notin 'x64', 'arm64') {
    throw 'Clean test requires a supported Windows build/architecture.'
}
if (@(Get-AppxPackage -AllUsers -Name $inputs.identity).Count -or
    @(Get-AppxProvisionedPackage -Online | Where-Object DisplayName -ceq $inputs.identity).Count) {
    throw 'Not a clean target: product already present or provisioned.'
}
if ((Get-FileHash -LiteralPath $Setup).Hash -ine $ExpectedSetupSha256) { throw 'Signed setup hash mismatch.' }
$dependency = @($inputs.files | Where-Object { $_.kind -ceq 'framework' -and $_.architecture -ceq $architecture })[0]
$frameworks = @(Get-AppxPackage -Name $dependency.identity | Where-Object {
    $_.Architecture.ToString().ToLowerInvariant() -ceq $architecture
})
$packages = @(Get-AppxPackage)
foreach ($framework in $frameworks) {
    $dependents = @($packages | Where-Object {
        @($_.Dependencies | Where-Object PackageFullName -ceq $framework.PackageFullName).Count -gt 0
    })
    if ($dependents.Count) {
        throw 'Runner has apps depending on the target framework; use a clean image rather than remove unrelated apps.'
    }
    Remove-AppxPackage -Package $framework.PackageFullName -ErrorAction Stop
}
if (@(Get-AppxPackage -Name $dependency.identity | Where-Object {
    $_.Architecture.ToString().ToLowerInvariant() -ceq $architecture
}).Count) { throw 'Framework remains registered; missing-dependency test precondition failed.' }
New-Item -ItemType Directory -Path $OutputDirectory -ErrorAction Stop | Out-Null
$ruleName = 'GenericPrintToPDF-OfflineTest-' + [Guid]::NewGuid().ToString('N')
$ruleCreated = $false
try {
    New-NetFirewallRule -Name $ruleName -DisplayName $ruleName -Direction Outbound -Action Block `
        -Profile Any -Enabled True -ErrorAction Stop | Out-Null
    $ruleCreated = $true
    # Verify only after blocking network: do not warm the certificate chain online first.
    $signature = Get-AuthenticodeSignature -LiteralPath $Setup
    if ($signature.Status -ne 'Valid' -or -not $signature.SignerCertificate -or
        $signature.SignerCertificate.Subject -cne $inputs.publisher -or -not $signature.TimeStamperCertificate) {
        throw 'Setup signature/publisher/timestamp does not validate offline using existing Windows trust.'
    }
    foreach ($attempt in 'fresh', 'repeat') {
        $log = Join-Path $OutputDirectory "$attempt.log"
        $process = Start-Process -FilePath $Setup -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES',
            '/NORESTART', "/LOG=`"$log`"") -PassThru
        if (-not $process.WaitForExit(600000)) {
            Stop-Process -Id $process.Id -ErrorAction Stop
            throw 'Setup exceeded the ten-minute test bound.'
        }
        if ($process.ExitCode -ne 0) { throw "Offline $attempt setup failed ($($process.ExitCode)); inspect logs." }
        $package = @(Get-AppxPackage -Name $inputs.identity)
        if ($package.Count -ne 1 -or $package[0].Publisher -cne $inputs.publisher -or
            $package[0].Version.ToString() -cne $inputs.version -or $package[0].Status.ToString() -cne 'Ok') {
            throw 'Offline setup did not register the exact expected package.'
        }
        $report = & (Join-Path $PSScriptRoot '..\tools\VerifyInstall.ps1') -PackageName $inputs.identity
        if ($LASTEXITCODE -ne 0) { throw "Offline $attempt verification failed." }
        $report | Set-Content -LiteralPath (Join-Path $OutputDirectory "$attempt-verification.json") -Encoding UTF8
        if ($attempt -ceq 'fresh') {
            $state = Join-Path $env:LOCALAPPDATA "Packages\$($package[0].PackageFamilyName)\LocalState"
            New-Item -ItemType Directory -Path $state -Force | Out-Null
            $marker = Join-Path $state ('offline-setup-test-' + [Guid]::NewGuid().ToString('N') + '.txt')
            [IO.File]::WriteAllText($marker, 'Synthetic offline repeat-install preservation check.')
            $markerHash = (Get-FileHash -LiteralPath $marker).Hash
        } else {
            if ((Get-FileHash -LiteralPath $marker).Hash -cne $markerHash) {
                throw 'Repeat offline setup changed synthetic existing package data.'
            }
            $latest = Get-ChildItem -LiteralPath (Join-Path $env:LOCALAPPDATA 'GenericPrintToPDF\Setup') -File |
                Sort-Object LastWriteTime -Descending | Select-Object -First 1
            if (-not $latest -or (Get-Content -LiteralPath $latest.FullName -Raw) -notmatch 'skipping redeployment') {
                throw 'Repeat offline setup did not confirm exact-package deployment skip.'
            }
        }
    }
    [ordered]@{
        schema = '4d-pdf-printer.offline-device'; version = 1; outcome = 'passed'
        architecture = $architecture; os_build = [Environment]::OSVersion.Version.Build
        setup_sha256 = $ExpectedSetupSha256.ToLowerInvariant(); package_version = $inputs.version
        product_initially_absent = $true; framework_initially_absent = $true
        outbound_blocked = $true; offline_trust_valid = $true; fresh_and_repeat_passed = $true
        synthetic_existing_data_preserved = $true
    } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $OutputDirectory 'offline-device-evidence.json') -Encoding UTF8
} finally {
    if ($ruleCreated) { Remove-NetFirewallRule -Name $ruleName -ErrorAction Stop }
}
