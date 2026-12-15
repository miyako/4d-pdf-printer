#Requires -Version 7.4
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$OutputRoot,
    [Parameter(Mandatory)][string]$InputDirectory,
    [Parameter(Mandatory)][string]$ISCCPath
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if (-not $IsWindows) { throw 'Windows only.' }
foreach ($path in $OutputRoot, $InputDirectory, $ISCCPath) {
    if (-not [IO.Path]::IsPathFullyQualified($path)) { throw 'Use absolute paths.' }
}
if (Test-Path -LiteralPath $OutputRoot) { throw 'OutputRoot must be new.' }
if (-not (Test-Path -LiteralPath $ISCCPath -PathType Leaf)) { throw 'Inno Setup 6.7.4 ISCC.exe is required.' }
if ((Get-FileHash -LiteralPath $ISCCPath).Hash -ine 'f02fa0e5f237b47d7ed1edae9b991866ec94fe02af61eb6a73e94f92fe8e0604') {
    throw 'Use ISCC.exe from the pinned Inno Setup 6.7.4 distribution.'
}
$inputs = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'inputs.json') -Raw -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $PSScriptRoot 'Payload.ps1')
New-Item -ItemType Directory -Path $InputDirectory -Force | Out-Null
New-Item -ItemType Directory -Path $OutputRoot | Out-Null
$payload = Join-Path $OutputRoot 'payload'
New-Item -ItemType Directory -Path $payload | Out-Null

function Fetch($Entry) {
    if ($Entry.file -notmatch '^[A-Za-z0-9._-]+$' -or $Entry.url -notmatch '^https://' -or
        $Entry.sha256 -cnotmatch '^[0-9a-f]{64}$') { throw 'Invalid pinned download.' }
    $path = Join-Path $InputDirectory $Entry.file
    if (-not (Test-Path -LiteralPath $path)) { Invoke-WebRequest -Uri $Entry.url -OutFile $path }
    if ((Get-FileHash -LiteralPath $path).Hash.ToLowerInvariant() -cne $Entry.sha256) {
        throw "Pinned input hash differs: $($Entry.file). Do not silently refresh the lock file."
    }
    $path
}

$kit = Fetch $inputs.kit
foreach ($file in $inputs.files) { Copy-Item -LiteralPath (Fetch $file) -Destination $payload }
Assert-Payload $payload $inputs
$archive = [IO.Compression.ZipFile]::OpenRead($kit)
try {
    foreach ($name in 'release-evidence.json', 'signing-evidence.json', 'THIRD-PARTY-SOFTWARE.md') {
        $entry = $archive.GetEntry($name)
        if (-not $entry) { throw "Validated kit lacks $name." }
        $reader = [IO.StreamReader]::new($entry.Open())
        try { $text = $reader.ReadToEnd() } finally { $reader.Dispose() }
        [IO.File]::WriteAllText((Join-Path $payload $name), $text, [Text.UTF8Encoding]::new($false))
    }
    $bundleEntry = $archive.GetEntry(@($inputs.files | Where-Object kind -ceq 'bundle')[0].file)
    if (-not $bundleEntry) { throw 'Bundle missing from validated kit.' }
    $stream = $bundleEntry.Open()
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $kitBundleHash = [Convert]::ToHexString($sha.ComputeHash($stream)).ToLowerInvariant() }
    finally { $stream.Dispose(); $sha.Dispose() }
    if ($kitBundleHash -cne @($inputs.files | Where-Object kind -ceq 'bundle')[0].sha256) {
        throw 'Bundle in kit differs from the validated release.'
    }
} finally { $archive.Dispose() }
$signing = Get-Content -LiteralPath (Join-Path $payload 'signing-evidence.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$release = Get-Content -LiteralPath (Join-Path $payload 'release-evidence.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$bundle = @($inputs.files | Where-Object kind -ceq 'bundle')[0]
if ($signing.source.repository -cne 'miyako/4d-pdf-printer' -or $signing.source.ref -cne 'refs/heads/main' -or
    $signing.source.commit -cne $inputs.source_sha -or "$($signing.source.run_id)" -cne $inputs.run_id -or
    @($signing.files).Count -ne 1 -or $signing.files[0].signed_sha256 -cne $bundle.sha256 -or
    -not $signing.files[0].signature.valid -or -not $signing.files[0].signature.timestamped -or
    $signing.files[0].signature.subject -cne $inputs.publisher -or
    $release.outcome -cne 'success' -or $release.stage -cne 'Kit' -or
    $release.signed_sha256 -cne $bundle.sha256 -or $release.identity.name -cne $inputs.identity -or
    $release.identity.publisher -cne $inputs.publisher -or $release.identity.version -cne $inputs.version) {
    throw 'Original signed package provenance does not match the validated release.'
}
foreach ($name in 'inputs.json', 'Payload.ps1', 'Install-Offline.ps1') {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $payload
}
foreach ($name in 'Install-Sideload.ps1', 'VerifyInstall.ps1') {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "..\tools\$name") -Destination $payload
}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot '..\INSTALL.md') -Destination $payload
& $ISCCPath "/DPayloadDirectory=$payload" "/DOutputDirectory=$OutputRoot" "/DPackageVersion=$($inputs.version)" `
    (Join-Path $PSScriptRoot 'OfflineSetup.iss')
if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed ($LASTEXITCODE)." }
$setup = Join-Path $OutputRoot 'GenericPrintToPDF-setup.exe'
if (-not (Test-Path -LiteralPath $setup -PathType Leaf)) { throw 'Compiler did not produce the setup executable.' }
[ordered]@{
    schema = '4d-pdf-printer.offline-setup'; version = 1; stage = 'Build'; outcome = 'unsigned'
    package_version = $inputs.version; package_sha256 = $bundle.sha256
    package_source_sha = $inputs.source_sha; package_run_id = $inputs.run_id
    compiler = 'Inno Setup 6.7.4'; compiler_sha256 = (Get-FileHash -LiteralPath $ISCCPath).Hash.ToLowerInvariant()
    setup_sha256 = (Get-FileHash -LiteralPath $setup).Hash.ToLowerInvariant()
    payload = @(Get-ChildItem -LiteralPath $payload -File | Sort-Object Name | ForEach-Object {
        [ordered]@{ file = $_.Name; sha256 = (Get-FileHash -LiteralPath $_.FullName).Hash.ToLowerInvariant() }
    })
} | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $OutputRoot 'setup-build-evidence.json') -Encoding UTF8
Write-Warning 'UNSIGNED build output: do not distribute. Central signing and clean offline device validation are required.'
