#Requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$SignedDirectory,
    [Parameter(Mandatory)][string]$BuildEvidence,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{64}$')][string]$ExpectedSetupSha256,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{40}$')][string]$ExpectedSourceSha,
    [Parameter(Mandatory)][ValidatePattern('^[1-9][0-9]*$')][string]$SigningRun,
    [Parameter(Mandatory)][ValidatePattern('^[1-9][0-9]*$')][string]$SigningAttempt,
    [Parameter(Mandatory)][string]$OutputDirectory
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($env:GITHUB_ACTIONS -cne 'true' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted') {
    throw 'Run this destructive test only on a fresh disposable GitHub-hosted runner.'
}
if (-not ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'The disposable runner must be an administrator.'
}
$env:PSModulePath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\Modules'
$inputs = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'inputs.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if (@(Get-AppxPackage -AllUsers -Name $inputs.identity).Count -or
    @(Get-AppxProvisionedPackage -Online | Where-Object DisplayName -ceq $inputs.identity).Count) {
    throw 'Not an isolated target: the product already exists.'
}
New-Item -ItemType Directory -Path $OutputDirectory -ErrorAction Stop | Out-Null
$setup = Join-Path $SignedDirectory 'signed\GenericPrintToPDF-setup.exe'
$original = Join-Path $SignedDirectory 'original\GenericPrintToPDF-setup.exe'
$evidence = Get-Content -LiteralPath (Join-Path $SignedDirectory 'evidence.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$build = Get-Content -LiteralPath $BuildEvidence -Raw -Encoding UTF8 | ConvertFrom-Json
$signedFile = @($evidence.files)
$sig = Get-AuthenticodeSignature -LiteralPath $setup
if ($signedFile.Count -ne 1 -or $signedFile[0].path -cne 'GenericPrintToPDF-setup.exe' -or
    $evidence.source.repository -cne 'miyako/4d-pdf-printer' -or
    $evidence.source.ref -cne 'refs/heads/main' -or
    $evidence.source.workflow_ref -cne 'miyako/4d-pdf-printer/.github/workflows/offline-setup.yml@refs/heads/main' -or
    $evidence.source.service_workflow_ref -cne 'miyako/4d-windows-signing/.github/workflows/sign-windows.yml@3475605632b06b03289b1aca3bc07bde658a7c8b' -or
    $evidence.source.commit -cne $ExpectedSourceSha -or "$($evidence.source.run_id)" -cne $SigningRun -or
    "$($evidence.source.run_attempt)" -cne $SigningAttempt -or
    $signedFile[0].signed_sha256 -cne $ExpectedSetupSha256 -or
    (Get-FileHash -LiteralPath $setup).Hash.ToLowerInvariant() -cne $ExpectedSetupSha256 -or
    (Get-FileHash -LiteralPath $original).Hash.ToLowerInvariant() -cne $signedFile[0].original_sha256 -or
    $build.setup_sha256 -cne $signedFile[0].original_sha256 -or
    $sig.Status -ne 'Valid' -or -not $sig.SignerCertificate -or
    $sig.SignerCertificate.Subject -cne $inputs.publisher -or -not $sig.TimeStamperCertificate) {
    throw 'Signed setup or provenance does not match the approved signing run.'
}

# Verify the backend against the signed build's recorded payload before running it separately.
$payload = Join-Path $env:RUNNER_TEMP 'offline-repair-payload'
New-Item -ItemType Directory -Path $payload | Out-Null
foreach ($name in 'inputs.json', 'Payload.ps1', 'Install-Offline.ps1') {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $payload
}
foreach ($name in 'Install-Sideload.ps1', 'VerifyInstall.ps1') {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "..\tools\$name") -Destination $payload
}
foreach ($name in 'inputs.json', 'Payload.ps1', 'Install-Offline.ps1', 'Install-Sideload.ps1', 'VerifyInstall.ps1') {
    $entry = @($build.payload | Where-Object file -ceq $name)
    if ($entry.Count -ne 1 -or (Get-FileHash -LiteralPath (Join-Path $payload $name)).Hash.ToLowerInvariant() -cne $entry[0].sha256) {
        throw "Backend file differs from signed setup build evidence: $name"
    }
}
foreach ($file in $inputs.files) {
    if ($file.file -notmatch '^[A-Za-z0-9._-]+$' -or $file.url -notmatch '^https://') { throw 'Invalid payload URL or name.' }
    Invoke-WebRequest -Uri $file.url -OutFile (Join-Path $payload $file.file) -UseBasicParsing
}
. (Join-Path $payload 'Payload.ps1')
Assert-Payload $payload $inputs

function Run-Setup([string]$Name) {
    $log = Join-Path $OutputDirectory "$Name.log"
    $process = Start-Process -FilePath $setup -PassThru -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES',
        '/NORESTART', "/LOG=`"$log`"")
    if (-not $process.WaitForExit(600000)) {
        Stop-Process -Id $process.Id -ErrorAction Stop
        throw "$Name setup timed out."
    }
    $process.ExitCode
}
if ((Run-Setup 'fresh') -ne 0) { throw 'Fresh signed setup failed on the isolated runner.' }
$package = @(Get-AppxPackage -Name $inputs.identity)
if ($package.Count -ne 1 -or $package[0].Status.ToString() -cne 'Ok' -or
    $package[0].Publisher -cne $inputs.publisher -or $package[0].Version.ToString() -cne $inputs.version) {
    throw 'Fresh setup did not install the expected healthy package.'
}
$prefix = "$($package[0].PackageFamilyName)_desktop-pdf:"
$queues = @(Get-Printer | Where-Object { $_.PortName -like "$prefix*" })
if ($queues.Count -ne 2 -or
    @($queues | Where-Object { $_.PortName -like "${prefix}save-as_*" }).Count -ne 1 -or
    @($queues | Where-Object { $_.PortName -like "${prefix}silent_*" }).Count -ne 1) {
    throw 'Fresh setup did not create exactly the two expected product queues.'
}
foreach ($queue in $queues) {
    if ($queue.JobCount -ne 0 -or @(Get-PrintJob -PrinterName $queue.Name -ErrorAction Stop).Count -ne 0) {
        throw 'Fixture queue has jobs; refusing to remove it.'
    }
}
$state = Join-Path $env:LOCALAPPDATA "Packages\$($package[0].PackageFamilyName)\LocalState"
New-Item -ItemType Directory -Path $state -Force | Out-Null
$marker = Join-Path $state ('repair-fixture-' + [Guid]::NewGuid().ToString('N') + '.txt')
[IO.File]::WriteAllText($marker, 'Synthetic package data for the isolated repair test.')
$markerHash = (Get-FileHash -LiteralPath $marker).Hash
foreach ($queue in $queues) { Remove-Printer -Name $queue.Name -ErrorAction Stop }
if (@(Get-Printer | Where-Object { $_.PortName -like "$prefix*" }).Count -ne 0) {
    throw 'Could not establish the missing-queue fixture.'
}
if ((Run-Setup 'silent-missing') -eq 0 -or
    (Get-Content -LiteralPath (Join-Path $OutputDirectory 'silent-missing.log') -Raw) -notmatch 'Repair requires your approval' -or
    @(Get-Printer | Where-Object { $_.PortName -like "$prefix*" }).Count -ne 0) {
    throw 'Silent setup did not refuse missing-queue repair.'
}
$result = Join-Path $OutputDirectory 'approved'
New-Item -ItemType Directory -Path $result | Out-Null
$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$process = Start-Process -FilePath $powershell -PassThru -ArgumentList @('-NoProfile', '-NonInteractive',
    '-ExecutionPolicy', 'Bypass', '-File', "`"$(Join-Path $payload 'Install-Offline.ps1')`"",
    '-ResultDirectory', "`"$result`"", '-RepairMissingQueues')
if (-not $process.WaitForExit(600000)) {
    Stop-Process -Id $process.Id -ErrorAction Stop
    throw 'Approved backend repair timed out.'
}
if ($process.ExitCode -ne 0) { throw "Approved backend repair failed ($($process.ExitCode))." }
$verify = & (Join-Path $payload 'VerifyInstall.ps1') -PackageName $inputs.identity
if ($LASTEXITCODE -ne 0) { throw 'Repair verification failed.' }
$verify | Set-Content -LiteralPath (Join-Path $OutputDirectory 'repair-verification.json') -Encoding UTF8
if ((Get-FileHash -LiteralPath $marker).Hash -cne $markerHash) { throw 'Repair changed the synthetic data marker.' }
[ordered]@{
    outcome = 'passed'; setup_sha256 = $ExpectedSetupSha256; source_sha = $ExpectedSourceSha
    signing_run = $SigningRun; signing_attempt = $SigningAttempt; fresh_setup = 'passed'
    silent_repair_refused = $true; approved_backend_repair = 'passed'
    synthetic_data_preserved = $true; interactive_setup_repair_tested = $false
    missing_framework_offline_tested = $false; printing_tested = $false
} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $OutputDirectory 'result.json') -Encoding UTF8
