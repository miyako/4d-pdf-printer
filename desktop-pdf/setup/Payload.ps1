# Shared build-time and install-time validation; no deployment or network access.
Set-StrictMode -Version Latest
Add-Type -AssemblyName System.IO.Compression.FileSystem

function Read-PackageXml([string]$Path, [string]$Entry) {
    $zip = [IO.Compression.ZipFile]::OpenRead($Path)
    try {
        $member = $zip.GetEntry($Entry)
        if (-not $member) { throw "Package is missing $Entry." }
        $reader = [IO.StreamReader]::new($member.Open())
        try { [xml]$reader.ReadToEnd() } finally { $reader.Dispose() }
    } finally { $zip.Dispose() }
}

function Assert-Payload([string]$Directory, $Inputs) {
    if ($Inputs.identity -cne 'FourDJapan.GenericPrintToPDF' -or
        $Inputs.version -notmatch '^\d+\.\d+\.\d+\.0$') { throw 'Unexpected offline package identity/version.' }
    $files = @($Inputs.files)
    if ($files.Count -ne 3 -or @($files | Where-Object kind -ceq 'bundle').Count -ne 1 -or
        (@($files | Where-Object kind -ceq 'framework' | ForEach-Object architecture | Sort-Object) -join ',') -cne 'arm64,x64') {
        throw 'Expected one bundle and the x64/ARM64 frameworks.'
    }
    foreach ($file in $files) {
        if ($file.file -notmatch '^[A-Za-z0-9._-]+$' -or $file.sha256 -cnotmatch '^[0-9a-f]{64}$') {
            throw 'Invalid offline payload entry.'
        }
        $path = Join-Path $Directory $file.file
        if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() -cne $file.sha256) {
            throw "Offline payload hash mismatch: $($file.file)."
        }
        $signature = Get-AuthenticodeSignature -LiteralPath $path
        $publisher = if ($file.kind -ceq 'bundle') { $Inputs.publisher } else { $file.publisher }
        if ($signature.Status -ne 'Valid' -or -not $signature.SignerCertificate -or
            $signature.SignerCertificate.Subject -cne $publisher) {
            throw "Offline payload signature/publisher is not trusted: $($file.file)."
        }
        if ($file.kind -ceq 'bundle') {
            $xml = Read-PackageXml $path 'AppxMetadata/AppxBundleManifest.xml'
            $identity = $xml.DocumentElement.SelectSingleNode('*[local-name()="Identity"]')
            $packages = @($xml.SelectNodes('/*/*[local-name()="Packages"]/*[local-name()="Package"]'))
            if ($identity.Name -cne $Inputs.identity -or $identity.Publisher -cne $Inputs.publisher -or
                $identity.Version -cne $Inputs.version -or $packages.Count -ne 2 -or
                (@($packages | ForEach-Object Architecture | Sort-Object) -join ',') -cne 'arm64,x64') {
                throw 'Offline bundle identity/architectures differ from the validated release.'
            }
        } else {
            $xml = Read-PackageXml $path 'AppxManifest.xml'
            $identity = $xml.DocumentElement.SelectSingleNode('*[local-name()="Identity"]')
            $framework = $xml.SelectSingleNode('/*/*[local-name()="Properties"]/*[local-name()="Framework"]')
            if ($file.kind -cne 'framework' -or $file.identity -cne 'Microsoft.VCLibs.140.00.UWPDesktop' -or
                $file.publisher -cne 'CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=Washington, C=US' -or
                [version]$file.version -lt [version]'14.0.30704.0' -or
                $identity.Name -cne $file.identity -or $identity.Publisher -cne $file.publisher -or
                $identity.Version -cne $file.version -or $identity.ProcessorArchitecture -cne $file.architecture -or
                -not $framework -or $framework.InnerText -cne 'true') {
                throw "Offline framework identity/version differs: $($file.file)."
            }
        }
    }
}
