#Requires -Version 5.1
[CmdletBinding()]
param([Parameter(Mandatory)][string]$ResultDirectory, [switch]$RepairMissingQueues)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$env:PSModulePath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\Modules'
$transcribing = $false
$code = 1
try {
    $logs = Join-Path $env:LOCALAPPDATA 'GenericPrintToPDF\Setup'
    New-Item -ItemType Directory -Path $logs -Force | Out-Null
    $log = Join-Path $logs ("setup-{0}-{1}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'), [Guid]::NewGuid().ToString('N'))
    Start-Transcript -LiteralPath $log | Out-Null
    $transcribing = $true
    $inputs = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'inputs.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    . (Join-Path $PSScriptRoot 'Payload.ps1')
    if ([Environment]::OSVersion.Version.Build -lt 26100) { throw 'Windows 11 24H2 (build 26100) or later is required.' }
    $architecture = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString().ToLowerInvariant()
    if ($architecture -notin 'x64', 'arm64') { throw "Unsupported architecture: $architecture." }
    Assert-Payload $PSScriptRoot $inputs
    $installed = @(Get-AppxPackage -Name $inputs.identity)
    if (@($installed | Where-Object { [version]$_.Version -gt [version]$inputs.version }).Count) {
        throw 'A newer version is installed. Setup will not downgrade or remove it.'
    }
    foreach ($package in $installed) {
        $blocked = @(Get-Printer | Where-Object {
            $_.PortName.StartsWith("$($package.PackageFamilyName)_desktop-pdf:", [StringComparison]::OrdinalIgnoreCase) -and
            ($_.JobCount -gt 0 -or $_.PrinterStatus.ToString() -match '\b(Paused|PendingDeletion)\b')
        })
        if ($blocked.Count) { throw 'Existing PDF printers have jobs or are paused/pending deletion. Setup will not reset them.' }
    }
    $dependency = @($inputs.files | Where-Object { $_.kind -ceq 'framework' -and $_.architecture -ceq $architecture })[0]
    $present = @(Get-AppxPackage -Name $dependency.identity | Where-Object {
        $_.Architecture.ToString().ToLowerInvariant() -ceq $architecture -and
        $_.Publisher -ceq $dependency.publisher -and [version]$_.Version -ge [version]$dependency.version -and
        $_.Status.ToString() -ceq 'Ok'
    })
    if ($present.Count -eq 0) { Add-AppxPackage -Path (Join-Path $PSScriptRoot $dependency.file) -ErrorAction Stop }
    $bundle = @($inputs.files | Where-Object kind -ceq 'bundle')[0]
    & (Join-Path $PSScriptRoot 'Install-Sideload.ps1') -Package (Join-Path $PSScriptRoot $bundle.file) -Offline `
        -RepairMissingQueues:$RepairMissingQueues
    $report = & (Join-Path $PSScriptRoot 'VerifyInstall.ps1') -PackageName $inputs.identity
    if ($LASTEXITCODE -ne 0) { throw "Installation verification failed: $($report -join ' ')" }
    $verification = ($report -join "`n") | ConvertFrom-Json
    if (-not $verification.ok -or $null -eq $verification.warnings) { throw 'Invalid installation verification result.' }
    $report | Set-Content -LiteralPath (Join-Path $ResultDirectory 'verification.json') -Encoding UTF8
    $message = 'Both PDF printers are installed for your Windows account.'
    if ($verification.warnings) {
        $message += "`r`nWARNING: Save As capabilities differ. Its default may be 600 dpi instead of 300 dpi; Windows may silently substitute selected settings. Not all advertised options have been validated."
    }
    $message += "`r`nPrint to Generic Print to PDF to choose a file. Use generic-pdf.exe and the (Silent) printer for automation.`r`nLog: $log"
    $code = 0
} catch {
    if ($_.Exception.Data['MissingQueueRepair']) { $code = 3 }
    $message = "Setup failed: $($_.Exception.Message)"
    if ($transcribing) { $message += "`r`nLog: $log" }
    Write-Error -Message $message -ErrorAction Continue
} finally {
    if ($transcribing) { Stop-Transcript | Out-Null }
}
[IO.File]::WriteAllText((Join-Path $ResultDirectory 'result.txt'), $message, [Text.UTF8Encoding]::new($false))
exit $code
