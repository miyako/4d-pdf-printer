#Requires -Version 7.4
<#
.SYNOPSIS
Builds the corresponding-source archive for one renderer runtime (LGPL obligation).

.DESCRIPTION
Run after renderer/tools/build-windows.ps1 -Stage Test on the same machine. For every port in
the runtime's notices\ folder it reads vcpkg.spdx.json, finds each source resource in the vcpkg
downloads folder by its SHA-512, and copies it byte-for-byte. It adds the vcpkg port recipes,
this repository's renderer tree (overlay ports, patches, build scripts) and a README, then
writes one ZIP. Every port listed as LGPL in release-clearance.json must have its source
archive, or the script fails. Nothing is downloaded.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$RuntimeRoot,
    [Parameter(Mandatory)][string]$VcpkgRoot,
    [Parameter(Mandatory)][string]$Clearance,
    [Parameter(Mandatory)][string]$OutputZip
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$repo = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$clear = Get-Content -LiteralPath $Clearance -Raw | ConvertFrom-Json
if ($clear.schema -cne '4d-pdf-printer.release-clearance' -or $clear.version -ne 1 -or @($clear.lgpl_ports).Count -eq 0) {
    throw 'Invalid release-clearance.json.'
}
$notices = Join-Path $RuntimeRoot 'notices'
$downloads = Join-Path $VcpkgRoot 'downloads'
foreach ($path in $notices, $downloads, (Join-Path $VcpkgRoot 'ports')) {
    if (-not (Test-Path -LiteralPath $path -PathType Container)) { throw "Missing $path" }
}
if (Test-Path -LiteralPath $OutputZip) { throw "$OutputZip already exists." }
$vcpkgHead = (& git -C $VcpkgRoot rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or $vcpkgHead -cne $clear.vcpkg_commit) { throw "vcpkg checkout $vcpkgHead is not the cleared commit $($clear.vcpkg_commit)." }

$stage = Join-Path ([IO.Path]::GetTempPath()) ("runtime-source-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    # Index the downloaded archives by content; vcpkg's file names are not stable identifiers.
    $bySha = @{}
    foreach ($file in Get-ChildItem -LiteralPath $downloads -File) {
        if ($file.Name -match '\.(part|tmp)$') { continue }
        $bySha[(Get-FileHash -LiteralPath $file.FullName -Algorithm SHA512).Hash.ToLowerInvariant()] = $file
    }
    $records = foreach ($portDir in Get-ChildItem -LiteralPath $notices -Directory | Sort-Object Name) {
        $port = $portDir.Name
        $spdxPath = Join-Path $portDir.FullName 'vcpkg.spdx.json'
        $resources = @()
        if (Test-Path -LiteralPath $spdxPath) {
            $spdx = Get-Content -LiteralPath $spdxPath -Raw | ConvertFrom-Json
            $license = @($spdx.packages | Where-Object SPDXID -eq 'SPDXRef-port' | ForEach-Object licenseConcluded) -join ''
            foreach ($resource in @($spdx.packages | Where-Object { $_.SPDXID -like 'SPDXRef-resource-*' })) {
                $checksums = if ($resource.PSObject.Properties.Name -contains 'checksums') { @($resource.checksums) } else { @() }
                $sha = @($checksums | Where-Object algorithm -eq 'SHA512' | ForEach-Object { "$($_.checksumValue)".ToLowerInvariant() })
                $entry = [ordered]@{ name = $resource.name; url = $resource.downloadLocation; sha512 = ($sha | Select-Object -First 1); file = $null }
                if ($entry.sha512 -and $bySha.ContainsKey($entry.sha512)) {
                    $target = Join-Path $stage "sources/$port"
                    New-Item -ItemType Directory -Force -Path $target | Out-Null
                    Copy-Item -LiteralPath $bySha[$entry.sha512].FullName -Destination $target
                    $entry.file = "sources/$port/$($bySha[$entry.sha512].Name)"
                }
                $resources += $entry
            }
        } else { $license = 'unknown (no vcpkg.spdx.json)' }
        $recipe = $null
        foreach ($candidate in (Join-Path $repo "renderer/ports/$port"), (Join-Path $VcpkgRoot "ports/$port")) {
            if (Test-Path -LiteralPath $candidate -PathType Container) {
                $kind = if ($candidate.StartsWith($repo)) { 'overlay' } else { 'vcpkg' }
                $recipe = "recipes/$kind/$port"
                New-Item -ItemType Directory -Force -Path (Join-Path $stage "recipes/$kind") | Out-Null
                Copy-Item -LiteralPath $candidate -Destination (Join-Path $stage $recipe) -Recurse
                break
            }
        }
        if ($port -in $clear.lgpl_ports -and -not @($resources | Where-Object file).Count) {
            throw "LGPL port $port has no matching source archive in $downloads."
        }
        [ordered]@{ port = $port; license = $license; recipe = $recipe; resources = $resources }
    }
    foreach ($port in $clear.lgpl_ports) {
        if ($port -notin @($records | ForEach-Object port)) { throw "LGPL port $port is not in the runtime notices." }
    }

    $head = (& git -C $repo rev-parse HEAD).Trim()
    $paths = @('renderer', 'docs/renderer', 'desktop-pdf/THIRD-PARTY-SOFTWARE.md', 'LICENSE') | Where-Object {
        & git -C $repo cat-file -e "HEAD:$_" 2>$null; $LASTEXITCODE -eq 0 }
    if ('renderer' -notin $paths) { throw 'The commit has no renderer tree.' }
    & git -C $repo archive --format=zip -o (Join-Path $stage 'project-renderer-source.zip') HEAD @paths
    if ($LASTEXITCODE -ne 0) { throw 'git archive failed.' }
    [ordered]@{ schema = '4d-pdf-printer.runtime-source'; version = 1; project_commit = $head
        vcpkg_commit = $vcpkgHead; lgpl_ports = @($clear.lgpl_ports); ports = @($records) } |
        ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $stage 'sources.json') -Encoding utf8
    @"
# Corresponding source for the Generic Print to PDF renderer runtime

Built from project commit $head and vcpkg commit $vcpkgHead.

- ``sources/<port>/``: upstream source archives, byte-identical to those compiled. ``sources.json``
  lists each with its download location and SHA-512.
- ``recipes/vcpkg/<port>/``: the vcpkg port recipes (portfile, patches) at that commit.
- ``recipes/overlay/libgxps/``: this project's libgxps port, including its patches.
- ``project-renderer-source.zip``: this project's renderer tree at that commit, including
  ``renderer/tools/build-windows.ps1``.

To rebuild on Windows with Visual Studio 2022 (x64) or 2026 (ARM64), unzip
``project-renderer-source.zip`` and run ``renderer/tools/build-windows.ps1`` with ``-Stage Prepare``,
``-Stage Build`` and ``-Stage Test`` for your architecture. vcpkg verifies every downloaded source
against the same SHA-512 values; you can place the archives from ``sources/`` in vcpkg's
``downloads`` folder to build offline. To use a modified runtime with the installed app, see
``desktop-pdf/THIRD-PARTY-SOFTWARE.md`` (section "Using a modified library").
"@ | Set-Content -LiteralPath (Join-Path $stage 'SOURCE-README.md') -Encoding utf8
    Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $OutputZip
    [ordered]@{ zip = $OutputZip; sha256 = (Get-FileHash -LiteralPath $OutputZip -Algorithm SHA256).Hash.ToLowerInvariant()
        ports = @($records).Count; archives = @($records | ForEach-Object { $_.resources } | Where-Object file).Count } | ConvertTo-Json
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
}
