"""Source/provenance checks and isolated installer fixtures; never deploys the product."""
from pathlib import Path
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[2]
DEPENDENCY = "8b34e5669bec822bb82768fd61b0483bbdd74567"
PROOF = "12cc27915d08fcf29c5b1f00c422e0a16cc23e1b"
INTEGRATION_BASELINE = "245373012067c928781e5c85b7aafddd191b800d"
JOURNAL_BASELINE = "66740903d715cbd9a6572486eefb83c4fe7b9375"
OBSERVATION_BASELINE = "5f2382888fe8b892a83b07c832654818f7ec2fdd"
NS = {
    "m": "http://schemas.microsoft.com/appx/manifest/foundation/windows10",
    "u10": "http://schemas.microsoft.com/appx/manifest/uap/windows10/10",
    "desktop": "http://schemas.microsoft.com/appx/manifest/desktop/windows10",
    "psa": "http://schemas.microsoft.com/appx/manifest/printsupport/windows10/2",
}


def original(ref, path):
    return subprocess.check_output(["git", "show", f"{ref}:{path}"], cwd=ROOT)


# The only sanctioned drift from the pinned baselines' queue labels (post-0.1.0.8 rename).
QUEUE_RENAMES = (("4D PDF Integration (Save As)", "Generic Print to PDF"),
                 ("4D PDF Integration (Silent)", "Generic Print to PDF (Silent)"))


def renamed(raw):
    for old, new in QUEUE_RENAMES:
        if isinstance(raw, bytes):
            old, new = old.encode(), new.encode()
        raw = raw.replace(old, new)
    return raw


# The only sanctioned drift in the pinned worker sources: the Store release bundles the
# renderer under <InstalledPath>\Runtime, used when no developer runtime.json override exists.
BUNDLED_RUNTIME = {
    "desktop-pdf/WorkerProcess.cpp": (
        ("#include <winrt/Windows.Security.Cryptography.Core.h>\n",
         "#include <winrt/Windows.Security.Cryptography.Core.h>\n#include <winrt/Windows.ApplicationModel.h>\n"),
        ("Runtime InspectRuntime(fs::path const& root) {\n",
         "Runtime InspectRuntime(fs::path const& root, bool bundled) {\n"),
        ("    runtime.locks = SafeParents(root / L\"runtime-imports.json\", true);\n",
         "    if (!bundled) runtime.locks = SafeParents(root / L\"runtime-imports.json\", true);\n"),
        ("Runtime ConfiguredRuntime(StorageFolder const& root) {\n",
         "Runtime BundledRuntime() {\n"
         "    // The package install folder is OS-owned and read-only, so the profile-only SafeParents rule does not apply.\n"
         "    return InspectRuntime(fs::path(std::wstring(Windows::ApplicationModel::Package::Current().InstalledPath()))"
         " / L\"Runtime\", true);\n"
         "}\n"
         "Runtime ConfiguredRuntime(StorageFolder const& root) {\n"
         "    if (!Exists(root, L\"runtime.json\").get()) return BundledRuntime();\n"),
    ),
    "desktop-pdf/WorkerProcess.h": (
        ("Runtime InspectRuntime(fs::path const& root);\n",
         "Runtime InspectRuntime(fs::path const& root, bool bundled = false);\nRuntime BundledRuntime();\n"),
    ),
}


def bundled(path, raw):
    for old, new in BUNDLED_RUNTIME.get(path, ()):
        old, new = old.encode(), new.encode()
        assert raw.count(old) == 1, (path, old)
        raw = raw.replace(old, new, 1)
    return raw


def package_cache(path, raw):
    if path == "desktop-pdf/Job.h":
        old = (b'    auto package = Windows::ApplicationModel::Package::Current().Id();\n'
               b'    Require(package.Name() == L"Miyako.DesktopPdfIntegration" &&\n'
               b'        package.Publisher() == L"CN=DesktopPdfPrototypeDev", "integration package identity");\n')
        new = b'    // Windows scopes ApplicationData to the calling package, including release identities.\n'
        assert raw.count(old) == 1
        raw = raw.replace(old, new, 1)
    return raw


def offline_fixture(root):
    inputs = json.loads((ROOT / "desktop-pdf/setup/inputs.json").read_text(encoding="utf-8"))
    for entry in inputs["files"]:
        if entry["kind"] == "bundle":
            manifest = (
                f'<Bundle><Identity Name="{inputs["identity"]}" Publisher="{inputs["publisher"]}" '
                f'Version="{inputs["version"]}"/><Packages>'
                '<Package Architecture="x64"/><Package Architecture="arm64"/></Packages></Bundle>'
            )
            member = "AppxMetadata/AppxBundleManifest.xml"
        else:
            manifest = (
                f'<Package><Identity Name="{entry["identity"]}" Publisher="{entry["publisher"]}" '
                f'Version="{entry["version"]}" ProcessorArchitecture="{entry["architecture"]}"/>'
                '<Properties><Framework>true</Framework></Properties></Package>'
            )
            member = "AppxManifest.xml"
        with zipfile.ZipFile(root / entry["file"], "w") as archive:
            archive.writestr(member, manifest)
        entry["sha256"] = hashlib.sha256((root / entry["file"]).read_bytes()).hexdigest()
    (root / "inputs.json").write_text(json.dumps(inputs), encoding="utf-8")
    return inputs


class Source(unittest.TestCase):
    def test_offline_signing_artifact_contract(self):
        workflow = (ROOT / ".github/workflows/offline-setup.yml").read_text()
        upload = workflow.split("        id: upload\n", 1)[1].split(
            "\n      - uses: actions/upload-artifact@", 1
        )[0]
        self.assertIn("name: windows-unsigned-${{ github.run_id }}-${{ github.run_attempt }}\n", upload)
        self.assertIn("path: ${{ runner.temp }}/setup/GenericPrintToPDF-setup.exe\n", upload)
        self.assertIn("if-no-files-found: error\n", upload)
        self.assertIn("unsigned-artifact-id: ${{ needs.build.outputs.artifact-id }}", workflow)
        self.assertIn("unsigned-artifact-digest: ${{ needs.build.outputs.artifact-digest }}", workflow)

    @unittest.skipUnless(os.name == "nt", "requires Windows PowerShell")
    def test_offline_signing_gate_requires_owner_confirmation_and_exact_dispatch(self):
        workflow = (ROOT / ".github/workflows/offline-setup.yml").read_text()
        gate = textwrap.dedent(workflow.split("        run: |\n", 1)[1].split("\n  build:", 1)[0])
        pin = re.search(r"uses: miyako/4d-windows-signing/\.github/workflows/sign-windows.yml@([0-9a-f]{40})",
                        workflow).group(1)
        fic = json.loads((ROOT / "desktop-pdf/setup/offline-setup-fic.json").read_text())
        self.assertIn(f"claims['job_workflow_ref'] eq 'miyako/4d-windows-signing/.github/workflows/sign-windows.yml@{pin}'",
                      fic["claimsMatchingExpression"]["value"])
        baseline = {
            "EVENT_NAME": "workflow_dispatch", "MODE": "sign", "SOURCE_REF": "refs/heads/main",
            "SOURCE_SHA": "1" * 40, "EXPECTED_SHA": "1" * 40, "REPOSITORY": "miyako/4d-pdf-printer",
            "REPOSITORY_ID": "1436676651", "OWNER_ID": "1725068", "CONFIRMED_FIC_SHA": pin,
        }
        cases = [
            ("approved-sign-dispatch", {}, True),
            ("default-build", {"MODE": "build", "CONFIRMED_FIC_SHA": ""}, True),
            ("pr-build", {"EVENT_NAME": "pull_request", "MODE": "", "CONFIRMED_FIC_SHA": ""}, True),
            ("pr-sign", {"EVENT_NAME": "pull_request"}, False),
            ("push-sign", {"EVENT_NAME": "push"}, False),
            ("unknown-mode", {"MODE": "release"}, False),
            ("branch-sign", {"SOURCE_REF": "refs/heads/feature"}, False),
            ("wrong-repository", {"REPOSITORY": "miyako/other"}, False),
            ("wrong-repository-id", {"REPOSITORY_ID": "1"}, False),
            ("wrong-owner", {"OWNER_ID": "1"}, False),
            ("missing-source-approval", {"EXPECTED_SHA": ""}, False),
            ("different-source", {"EXPECTED_SHA": "2" * 40}, False),
            ("unconfirmed-fic", {"CONFIRMED_FIC_SHA": ""}, False),
            ("stale-fic", {"CONFIRMED_FIC_SHA": "3" * 40}, False),
        ]
        executable = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "gate.ps1").write_text(gate)
            (root / "cases.json").write_text(json.dumps({
                "baseline": baseline,
                "cases": [{"name": name, "env": env, "accepted": accepted} for name, env, accepted in cases],
            }))
            script = """
param($Root)
$ErrorActionPreference = 'Stop'
$data = Get-Content -LiteralPath (Join-Path $Root 'cases.json') -Raw | ConvertFrom-Json
foreach ($case in $data.cases) {
    foreach ($item in $data.baseline.PSObject.Properties) {
        [Environment]::SetEnvironmentVariable($item.Name, $item.Value, 'Process')
    }
    foreach ($item in $case.env.PSObject.Properties) {
        [Environment]::SetEnvironmentVariable($item.Name, $item.Value, 'Process')
    }
    $accepted = $true
    try { & (Join-Path $Root 'gate.ps1') } catch { $accepted = $false }
    if ($accepted -ne $case.accepted) { throw "Unexpected gate outcome: $($case.name)" }
}
'PASS'
"""
            path = root / "test.ps1"
            path.write_text(script)
            result = subprocess.run(
                [executable, "-NoProfile", "-NonInteractive", "-File", str(path), str(root)],
                capture_output=True, text=True, errors="replace", timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("PASS", result.stdout)

    @unittest.skipUnless(os.name == "nt", "requires Windows PowerShell")
    def test_sideload_offline_mode_never_imports_or_downloads(self):
        executable = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        installer = (ROOT / "desktop-pdf/tools/Install-Sideload.ps1").read_text()
        trust = "$signer = $signature.SignerCertificate" + installer.split(
            "$signer = $signature.SignerCertificate", 1
        )[1].split("\n$dependencies = @()", 1)[0]
        dependencies = "$dependencies = @()" + installer.split("\n$dependencies = @()", 1)[1].split(
            '\nStep "Checking installed package against', 1
        )[0]
        script = f"""
$ErrorActionPreference = 'Stop'
$Offline = $true; $arch = 'arm64'; $Package = 'fixture.msix'; $Certificate = 'must-not-be-imported.cer'
$signature = [pscustomobject]@{{ Status='NotTrusted'; SignerCertificate=[pscustomobject]@{{ Subject='CN=Test' }} }}
function Step([string]$Text) {{ }}
function Get-ChildItem {{ throw 'certificate store access should not be reached' }}
function Start-Process {{ throw 'elevation should not be reached' }}
function Invoke-WebRequest {{ throw 'download should not be reached' }}
function Get-AppxPackage {{ }}
try {{
{trust}
    throw 'untrusted signature accepted'
}} catch {{
    if ($_.Exception.Message -notlike 'Offline installation requires an already trusted*') {{ throw }}
}}
try {{
{dependencies}
    throw 'missing framework accepted'
}} catch {{
    if ($_.Exception.Message -notlike 'Required arm64 framework is missing; offline*') {{ throw }}
}}
'PASS'
"""
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        result = subprocess.run(
            [executable, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS", result.stdout)

    @unittest.skipUnless(os.name == "nt", "requires Windows PowerShell")
    def test_offline_payload_rejects_tampering_and_wrong_identity(self):
        executable = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for case in ("valid", "hash", "signature", "publisher", "bundle", "framework", "architecture"):
                fixture = root / case
                fixture.mkdir()
                inputs = offline_fixture(fixture)
                if case == "hash":
                    with (fixture / inputs["files"][0]["file"]).open("ab") as stream:
                        stream.write(b"tampered")
                elif case in ("bundle", "framework"):
                    entry = inputs["files"][0 if case == "bundle" else 1]
                    path = fixture / entry["file"]
                    with zipfile.ZipFile(path) as archive:
                        member = archive.namelist()[0]
                        manifest = archive.read(member).decode()
                    manifest = manifest.replace('Name="', 'Name="Wrong.', 1)
                    with zipfile.ZipFile(path, "w") as archive:
                        archive.writestr(member, manifest)
                    entry["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
                elif case == "architecture":
                    inputs["files"][1]["architecture"] = "x86"
                (fixture / "inputs.json").write_text(json.dumps(inputs), encoding="utf-8")
            script = f"""
$ErrorActionPreference = 'Stop'
$env:PSModulePath = Join-Path $env:SystemRoot 'System32\\WindowsPowerShell\\v1.0\\Modules'
. '{str(ROOT / "desktop-pdf/setup/Payload.ps1").replace("'", "''")}'
function Get-AuthenticodeSignature {{
    param($LiteralPath)
    $file = @($global:inputs.files | Where-Object file -ceq ([IO.Path]::GetFileName($LiteralPath)))[0]
    $subject = if ($file.kind -ceq 'bundle') {{ $global:inputs.publisher }} else {{ $file.publisher }}
    if ($global:case -ceq 'publisher') {{ $subject = 'CN=Wrong' }}
    $status = if ($global:case -ceq 'signature') {{ 'HashMismatch' }} else {{ 'Valid' }}
    [pscustomobject]@{{ Status=$status; SignerCertificate=[pscustomobject]@{{ Subject=$subject }} }}
}}
foreach ($global:case in 'valid','hash','signature','publisher','bundle','framework','architecture') {{
    $path = Join-Path '{str(root).replace("'", "''")}' $global:case
    $global:inputs = Get-Content -LiteralPath (Join-Path $path 'inputs.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $accepted = $true
    try {{ Assert-Payload $path $global:inputs }} catch {{
        if ($global:case -ceq 'valid') {{ throw }}
        $accepted = $false
    }}
    if ($accepted -ne ($global:case -ceq 'valid')) {{ throw "Unexpected payload result: $global:case" }}
}}
'PASS'
"""
            path = root / "test.ps1"
            path.write_text(script, encoding="utf-8-sig")
            result = subprocess.run(
                [executable, "-NoProfile", "-NonInteractive", "-File", str(path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("PASS", result.stdout)

    @unittest.skipUnless(os.name == "nt" and sys.getwindowsversion().build >= 26100,
                         "requires supported Windows build 26100+")
    def test_offline_backend_dependencies_warnings_and_failures(self):
        executable = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            offline_fixture(root)
            for name in ("Payload.ps1", "Install-Offline.ps1"):
                shutil.copyfile(ROOT / "desktop-pdf/setup" / name, root / name)
            (root / "Install-Sideload.ps1").write_text("""
param($Package, [switch]$Offline, [switch]$RepairMissingQueues)
if (-not $Offline) { throw 'Offline mode was not requested.' }
$global:calls.Add('main')
if ($global:case -ceq 'main-fail') { throw 'synthetic main failure' }
if ($global:case -ceq 'missing') {
    $failure = [InvalidOperationException]::new('synthetic missing queues')
    $failure.Data['MissingQueueRepair'] = $true
    throw $failure
}
""")
            (root / "VerifyInstall.ps1").write_text("""
param($PackageName)
if ($global:case -ceq 'verify-fail') { '{"ok":false,"warnings":false}'; exit 7 }
if ($global:case -ceq 'warning') { '{"ok":true,"warnings":true}'; exit 0 }
'{"ok":true,"warnings":false}'; exit 0
""")
            script = f"""
$ErrorActionPreference = 'Stop'
$root = '{str(root).replace("'", "''")}'
$env:LOCALAPPDATA = Join-Path $root 'profile'
$global:inputs = Get-Content -LiteralPath (Join-Path $root 'inputs.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$global:calls = [Collections.Generic.List[string]]::new()
function Get-AuthenticodeSignature {{
    param($LiteralPath)
    $file = @($global:inputs.files | Where-Object file -ceq ([IO.Path]::GetFileName($LiteralPath)))[0]
    $subject = if ($file.kind -ceq 'bundle') {{ $global:inputs.publisher }} else {{ $file.publisher }}
    $status = if ($global:case -ceq 'untrusted') {{ 'NotTrusted' }} else {{ 'Valid' }}
    [pscustomobject]@{{ Status=$status; SignerCertificate=[pscustomobject]@{{ Subject=$subject }} }}
}}
function Get-AppxPackage {{
    param($Name)
    if ($Name -ceq 'FourDJapan.GenericPrintToPDF') {{
        if ($global:case -in 'newer','busy') {{
            $version = if ($global:case -ceq 'newer') {{ '0.2.8.0' }} else {{ '0.2.7.0' }}
            [pscustomobject]@{{ Version=[version]$version; PackageFamilyName='family' }}
        }}
    }} elseif ($global:case -ceq 'present') {{
        [pscustomobject]@{{ Architecture=[Runtime.InteropServices.RuntimeInformation]::OSArchitecture;
            Version=[version]'14.0.33728.0'; Status='Ok'; Publisher=$global:inputs.files[1].publisher }}
    }}
}}
function Get-Printer {{
    [pscustomobject]@{{ PortName='family_desktop-pdf:save-as_test'; JobCount=1; PrinterStatus='Normal' }}
}}
function Add-AppxPackage {{
    param($Path)
    $global:calls.Add('dependency')
    if ($global:case -ceq 'framework-fail') {{ throw 'synthetic framework failure' }}
    $arch = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString().ToLowerInvariant()
    if ([IO.Path]::GetFileName($Path) -cne "Microsoft.VCLibs.$arch.14.00.Desktop.appx") {{
        throw 'wrong dependency architecture'
    }}
}}
foreach ($global:case in 'fresh','present','warning','untrusted','newer','busy','framework-fail','main-fail','verify-fail','missing') {{
    $global:calls.Clear()
    $result = Join-Path $root $global:case
    New-Item -ItemType Directory -Path $result | Out-Null
    & (Join-Path $root 'Install-Offline.ps1') -ResultDirectory $result
    $code = $LASTEXITCODE
    if ($global:case -ceq 'missing' -and $code -ne 3) {{ throw 'Missing queue repair signal lost.' }}
    $ok = $global:case -in 'fresh','present','warning'
    if (($code -eq 0) -ne $ok) {{ throw "Wrong exit for $global:case" }}
    $message = Get-Content -LiteralPath (Join-Path $result 'result.txt') -Raw -Encoding UTF8
    if (($message -match '600 dpi') -ne ($global:case -ceq 'warning')) {{ throw 'Warning was lost or invented.' }}
    $expected = switch ($global:case) {{
        'present' {{ 'main' }} 'untrusted' {{ '' }} 'newer' {{ '' }} 'busy' {{ '' }}
        'framework-fail' {{ 'dependency' }} default {{ 'dependency,main' }}
    }}
    if (($global:calls -join ',') -cne $expected) {{ throw "Wrong deployment calls for $global:case" }}
}}
'PASS'
"""
            path = root / "test.ps1"
            path.write_text(script, encoding="utf-8-sig")
            result = subprocess.run(
                [executable, "-NoProfile", "-NonInteractive", "-File", str(path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("PASS", result.stdout)

    @unittest.skipUnless(os.name == "nt" and sys.getwindowsversion().build >= 26100
                         and os.environ.get("INNO_SETUP_COMPILER"),
                         "requires supported Windows and explicit pinned Inno Setup compiler")
    def test_offline_executable_reports_backend_failure_and_missing_report(self):
        compiler = os.environ["INNO_SETUP_COMPILER"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for case, report, backend_exit, success in (
                ("ok", "Synthetic installation verified.", 0, True),
                ("warning", "WARNING: Synthetic 600 dpi warning.", 0, True),
                ("failed", "Synthetic package deployment failure.", 37, False),
                ("missing", None, 0, False),
                ("empty", "", 0, False),
                ("repair-required", "Synthetic missing printer queues.", 3, False),
            ):
                payload, out = root / case / "payload", root / case / "out"
                payload.mkdir(parents=True)
                out.mkdir()
                script = "param($ResultDirectory)\n"
                if report is not None:
                    script += (
                        f"[IO.File]::WriteAllText((Join-Path $ResultDirectory 'result.txt'), "
                        f"'{report}', [Text.UTF8Encoding]::new($false))\n"
                    )
                script += f"exit {backend_exit}\n"
                (payload / "Install-Offline.ps1").write_text(script)
                build = subprocess.run(
                    [compiler, "/Q", f"/DPayloadDirectory={payload}", f"/DOutputDirectory={out}",
                     "/DPackageVersion=0.2.7.0", "/DSetupMutexName=FourDJapan.GenericPrintToPDF.OfflineSetup.Test",
                     str(ROOT / "desktop-pdf/setup/OfflineSetup.iss")],
                    capture_output=True, text=True, errors="replace", timeout=120
                )
                self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
                log = out / "install.log"
                run = subprocess.run(
                    [str(out / "GenericPrintToPDF-setup.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES",
                     "/NORESTART", f"/LOG={log}"],
                    capture_output=True, timeout=90
                )
                with self.subTest(case=case):
                    self.assertEqual(run.returncode == 0, success, log.read_text(errors="replace"))
                    if report:
                        self.assertIn(report, log.read_text(encoding="utf-8-sig", errors="replace"))

    @unittest.skipUnless(os.name == "nt", "requires Windows PowerShell")
    def test_install_verifier_warning_and_fatal_checks(self):
        executable = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        verifier = ROOT / "desktop-pdf/tools/VerifyInstall.ps1"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Config").mkdir()
            (root / "Runtime").mkdir()
            (root / "Config/IntegrationPdc.xml").write_text(
                '<root xmlns:p="urn:test"><Page p:psftype="Feature">'
                '<Option p:psftype="Option" p:default="true"/></Page></root>'
            )
            (root / "Runtime/runtime-imports.json").write_text("{}")
            (root / "Runtime/native-test-receipt.json").write_text("{}")
            (root / "Runtime/build-provenance.json").write_text("{}")
            (root / "Runtime/pdf-render-worker.exe").touch()
            for case, marker, expected_exit, warnings in (
                ("normal", "1664389292", 0, False),
                ("save-marker", "$null", 0, True),
                ("save-marker", "''", 0, True),
                ("save-marker", "'V4_No_ChangeID_Present'", 0, True),
                ("save-marker", "'v4_no_changeid_present'", 0, True),
                ("silent-marker", "'V4_No_ChangeID_Present'", 1, False),
                ("saveas-capability", "1664389292", 0, True),
                ("saveas-default", "1664389292", 0, True),
                ("silent-capability", "1664389292", 1, False),
                ("silent-default", "1664389292", 1, False),
                ("missing-save", "1664389292", 1, False),
                ("missing-silent", "1664389292", 1, False),
                ("saveas-paused", "1664389292", 1, False),
                ("silent-pending", "1664389292", 1, False),
                ("bad-package", "1664389292", 1, False),
                ("bad-runtime", "1664389292", 1, False),
                ("bad-override", "1664389292", 1, False),
            ):
                runtime_worker = root / "Runtime/pdf-render-worker.exe"
                if case == "bad-runtime":
                    runtime_worker.unlink(missing_ok=True)
                else:
                    runtime_worker.touch()
                override = root / "Packages/FourDJapan.GenericPrintToPDF-family/LocalCache/DesktopPdf/runtime.json"
                if case == "bad-override":
                    override.parent.mkdir(parents=True, exist_ok=True)
                    (root / "InvalidRuntime").mkdir(exist_ok=True)
                    override.write_text(json.dumps({"root": str(root / "InvalidRuntime")}))
                else:
                    override.unlink(missing_ok=True)
                script = f"""
$env:LOCALAPPDATA = '{str(root).replace("'", "''")}'
$global:case = '{case}'
$global:mockMarker = {marker}
function Get-AppxPackage {{
    param([string]$Name)
    $status = if ($global:case -eq 'bad-package') {{ 'Error' }} else {{ 'Ok' }}
    [pscustomobject]@{{ Name=$Name; PackageFullName="$Name-full"; PackageFamilyName="$Name-family";
        InstallLocation='{str(root).replace("'", "''")}'; Status=$status }}
}}
function Get-Printer {{
    if ($global:case -ne 'missing-silent') {{
        $status = if ($global:case -eq 'silent-pending') {{ 'Paused, PendingDeletion' }} else {{ 'Normal' }}
        [pscustomobject]@{{ Name='Silent'; PortName='FourDJapan.GenericPrintToPDF-family_desktop-pdf:silent_test'; PrinterStatus=$status }}
    }}
    if ($global:case -ne 'missing-save') {{
        $status = if ($global:case -eq 'saveas-paused') {{ 'Paused' }} else {{ 'Normal' }}
        [pscustomobject]@{{ Name='SaveAs'; PortName='FourDJapan.GenericPrintToPDF-family_desktop-pdf:save-as_test'; PrinterStatus=$status }}
    }}
}}
function Get-Item {{
    param($LiteralPath)
    $marker = if (($global:case -eq 'save-marker' -and $LiteralPath -like '*:SaveAs') -or
        ($global:case -eq 'silent-marker' -and $LiteralPath -like '*:Silent')) {{ $global:mockMarker }} else {{ 1664389292 }}
    $sub = [pscustomobject]@{{ marker = $marker }}
    $sub | Add-Member ScriptMethod GetValue {{ param($name) $this.marker }}
    $key = [pscustomobject]@{{ sub = $sub }}
    $key | Add-Member ScriptMethod OpenSubKey {{ param($name) $this.sub }}
    $key
}}
function Get-PrintConfiguration {{
    param($PrinterName)
    $cap = if ($global:case -eq "$($PrinterName.ToLower())-capability") {{ 'Other' }} else {{ 'Option' }}
    $ticket = if ($global:case -eq "$($PrinterName.ToLower())-default") {{ 'Other' }} else {{ 'Option' }}
    [pscustomobject]@{{
        PrintCapabilitiesXML="<root><Feature name='x:Page'><Option name='x:$cap'/></Feature></root>"
        PrintTicketXML="<root><Feature name='x:Page'><Option name='x:$ticket'/></Feature></root>"
    }}
}}
& '{str(verifier).replace("'", "''")}'
exit $LASTEXITCODE
"""
                encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
                result = subprocess.run(
                    [executable, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60
                )
                with self.subTest(case=case, marker=marker):
                    self.assertEqual(result.returncode, expected_exit, result.stderr + result.stdout)
                    output = json.loads(result.stdout)
                    self.assertEqual(output["ok"], expected_exit == 0)
                    self.assertEqual(output["warnings"], warnings)
                    if case.endswith("-marker"):
                        checks = [check for check in output["checks"] if not check["ok"]]
                        self.assertEqual(len(checks), 1)
                        self.assertEqual(checks[0]["severity"], "warning" if warnings else "error")
                    if case in ("saveas-paused", "silent-pending"):
                        self.assertTrue(any(check["check"].endswith("queue ready") and
                                            check["severity"] == "error" for check in output["checks"]))

    @unittest.skipUnless(os.name == "nt", "requires Windows PowerShell")
    def test_exact_installed_package_payload(self):
        windows_ps = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        pwsh = shutil.which("pwsh")
        self.assertIsNotNone(pwsh)
        installer = (ROOT / "desktop-pdf/tools/Install-Sideload.ps1").read_text()
        functions = installer.split("function Read-ZipXml", 1)[1].split("\n$os =", 1)[0]
        functions = "function Read-ZipXml" + functions
        manifest = (b'<Package><Identity Name="Test.Package" Publisher="CN=Test" Version="1.2.3.0" '
                    b'ProcessorArchitecture="arm64"/></Package>')
        bundle_manifest = (b'<Bundle><Packages><Package Type="application" Architecture="arm64" '
                           b'FileName="arm64.msix"/></Packages></Bundle>')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            installed = root / "installed"
            installed.mkdir()
            package = root / "test.msix"
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("AppxManifest.xml", manifest)
                archive.writestr("Runtime/payload.bin", b"verified payload")
                archive.writestr("[Content_Types].xml", b"container metadata")
            (installed / "AppxManifest.xml").write_bytes(manifest)
            (installed / "Runtime").mkdir()
            payload = installed / "Runtime/payload.bin"
            bundle = root / "test.msixbundle"
            with zipfile.ZipFile(bundle, "w") as archive:
                archive.writestr("AppxMetadata/AppxBundleManifest.xml", bundle_manifest)
                archive.writestr("arm64.msix", package.read_bytes())
            for executable in (windows_ps, pwsh):
                cases = []
                for case, expected in (("matching", "MATCH"), ("different", "ERROR"),
                                       ("missing", "ERROR"), ("unhealthy", "ERROR"),
                                       ("signature-invalid", "ERROR"), ("signer-changed", "ERROR"),
                                       ("other-version", "ABSENT")):
                    status = "Error" if case == "unhealthy" else "Ok"
                    version = "1.2.2.0" if case == "other-version" else "1.2.3.0"
                    write = "modified" if case == "different" else "verified payload"
                    setup = f"[IO.File]::WriteAllText('{str(payload).replace(chr(39), chr(39)*2)}', '{write}')"
                    if case == "missing":
                        setup += f"; [IO.File]::Delete('{str(payload).replace(chr(39), chr(39)*2)}')"
                    for candidate in (package, bundle):
                        cases.append(f"""
$global:caseVersion = '{version}'; $global:caseStatus = '{status}'; $global:caseName = '{case}'
{setup}
try {{
    $result = Find-ExactInstalledPackage '{str(candidate).replace("'", "''")}' 'arm64' 'fixture'
    $actual = if ($result) {{ 'MATCH' }} else {{ 'ABSENT' }}
}} catch {{ $actual = 'ERROR' }}
if ($actual -cne '{expected}') {{ throw '{case} {candidate.name}: expected {expected}, got ' + $actual }}
""")
                script = f"""
$ErrorActionPreference = 'Stop'
function Get-AppxPackage {{
    param([string]$Name)
    [pscustomobject]@{{ Name='Test.Package'; Publisher='CN=Test'; Version=[version]$global:caseVersion;
        Architecture='Arm64'; Status=$global:caseStatus; InstallLocation='{str(installed).replace("'", "''")}' }}
}}
function Get-AuthenticodeSignature {{ param($LiteralPath)
    $status = if ($global:caseName -eq 'signature-invalid') {{ 'HashMismatch' }} else {{ 'Valid' }}
    $thumbprint = if ($global:caseName -eq 'signer-changed') {{ 'other' }} else {{ 'fixture' }}
    [pscustomobject]@{{ Status=$status; StatusMessage=$status;
        SignerCertificate=[pscustomobject]@{{ Thumbprint=$thumbprint }} }}
}}
{functions}
{''.join(cases)}
'PASS'
"""
                script_path = root / "payload-test.ps1"
                script_path.write_text(script, encoding="utf-8-sig")
                result = subprocess.run(
                    [executable, "-NoProfile", "-NonInteractive", "-File", str(script_path)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120
                )
                with self.subTest(executable=executable):
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), "PASS", result.stderr)

    @unittest.skipUnless(os.name == "nt", "requires Windows PowerShell")
    def test_sideload_exact_package_deployment_gate(self):
        windows_ps = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        installer = (ROOT / "desktop-pdf/tools/Install-Sideload.ps1").read_text()
        block = installer.split('Step "Checking installed package against', 1)[1]
        block = 'Step "Checking installed package against' + block.split("\nif (-not $installed)", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Config").mkdir()
            (root / "Config/IntegrationPdc.xml").touch()
            script = f"""
$ErrorActionPreference = 'Stop'
$Package = 'package.msix'; $arch = 'arm64'
$signer = [pscustomobject]@{{ Subject = 'CN=Test'; Thumbprint = 'fixture' }}
$global:calls = [Collections.Generic.List[string]]::new()
$candidate = [pscustomobject]@{{ Name='Test.Package'; Publisher='CN=Test'; Architecture='arm64';
    InstallLocation='{str(root).replace("'", "''")}'; PackageFullName='Test.Package-full' }}
function Step([string]$Text) {{ }}
function Find-ExactInstalledPackage {{ param($Path, $Architecture, $SignerThumbprint)
    if ($SignerThumbprint -cne 'fixture') {{ throw 'wrong signer' }}
    if ($global:case -eq 'mismatch') {{ throw 'payload mismatch' }}
    if ($global:case -notin 'new','offline-new' -or $global:calls.Contains('package.msix')) {{ $candidate }}
}}
function Add-AppxPackage {{ param($Path, $DependencyPath, [switch]$ForceApplicationShutdown)
    if ($global:case -ceq 'offline-new' -and $ForceApplicationShutdown) {{ throw 'offline forced shutdown' }}
    $global:calls.Add($Path)
}}
function Get-AppxPackage {{ $candidate }}
function Repair-ExactPackageQueues {{ param($Installed, [switch]$Approved) }}
foreach ($global:case in 'exact', 'dependency', 'new', 'offline-new', 'mismatch') {{
    $global:calls.Clear()
    $Offline = $global:case -ceq 'offline-new'
    $dependencies = if ($global:case -eq 'dependency') {{ @('dependency.appx') }} else {{ @() }}
    try {{
{block}
        if ($global:case -eq 'mismatch') {{ throw 'missing mismatch error' }}
        $expected = switch ($global:case) {{ 'exact' {{ '' }} 'dependency' {{ 'dependency.appx' }} 'new' {{ 'package.msix' }} 'offline-new' {{ 'package.msix' }} }}
        if (($global:calls -join ',') -cne $expected) {{ throw "unexpected deployments for $global:case" }}
    }} catch {{
        if ($global:case -ne 'mismatch' -or $_.Exception.Message -cne 'payload mismatch' -or $global:calls.Count) {{ throw }}
    }}
}}
'PASS'
"""
            encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
            result = subprocess.run(
                [windows_ps, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertIn("PASS", result.stdout)

    @unittest.skipUnless(os.name == "nt", "requires Windows PowerShell")
    def test_repair_device_test_refuses_non_hosted_environment(self):
        executable = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        harness = ROOT / "desktop-pdf/setup/Test-OfflineRepair.ps1"
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "must-not-exist"
            environment = dict(os.environ, GITHUB_ACTIONS="false", RUNNER_ENVIRONMENT="github-hosted")
            result = subprocess.run(
                [executable, "-NoProfile", "-NonInteractive", "-File", str(harness),
                 "-SignedDirectory", directory, "-BuildEvidence", "unused",
                 "-ExpectedSetupSha256", "0" * 64, "-ExpectedSourceSha", "0" * 40,
                 "-SigningRun", "1", "-SigningAttempt", "1", "-OutputDirectory", str(output)],
                env=environment, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("only on a fresh disposable GitHub-hosted runner", result.stderr)
            self.assertFalse(output.exists())

    @unittest.skipUnless(os.name == "nt", "requires Windows PowerShell")
    def test_exact_package_missing_queue_repair_requires_approval_and_idle_queues(self):
        executable = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        installer = (ROOT / "desktop-pdf/tools/Install-Sideload.ps1").read_text()
        repair = "function Repair-ExactPackageQueues" + installer.split(
            "function Repair-ExactPackageQueues", 1
        )[1].split("\nfunction Find-ExactInstalledPackage", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "AppxManifest.xml").touch()
            script = f"""
$ErrorActionPreference = 'Stop'
$package = [pscustomobject]@{{ PackageFamilyName='fixture'; InstallLocation='{str(root).replace("'", "''")}' }}
$global:calls = [Collections.Generic.List[string]]::new()
function Step([string]$Text) {{ }}
function Get-Printer {{
    if ($global:case -in 'both','partial','busy','paused','job-enumerated','job-error','failure') {{
        $status = if ($global:case -ceq 'paused') {{ 'Paused' }} else {{ 'Normal' }}
        $jobs = if ($global:case -ceq 'busy') {{ 1 }} else {{ 0 }}
        [pscustomobject]@{{ Name='Save As'; PortName='fixture_desktop-pdf:save-as_user'; JobCount=$jobs; PrinterStatus=$status }}
    }}
    if ($global:case -ceq 'both') {{
        [pscustomobject]@{{ Name='Silent'; PortName='fixture_desktop-pdf:silent_user'; JobCount=0; PrinterStatus='Normal' }}
    }}
}}
function Get-PrintJob {{
    param($PrinterName)
    if ($global:case -ceq 'job-error') {{ throw 'cannot inspect jobs' }}
    if ($global:case -ceq 'job-enumerated') {{ [pscustomobject]@{{ Id=1 }} }}
}}
function Add-AppxPackage {{
    param($Register, [switch]$DisableDevelopmentMode)
    if ($Register -cne (Join-Path $package.InstallLocation 'AppxManifest.xml') -or -not $DisableDevelopmentMode) {{
        throw 'wrong registration parameters'
    }}
    $global:calls.Add('register')
    if ($global:case -ceq 'failure') {{ throw 'registration failed' }}
}}
{repair}
foreach ($global:case in 'both','missing-unapproved','missing-approved','partial','busy','paused','job-enumerated','job-error','failure') {{
    $global:calls.Clear()
    $approved = $global:case -ne 'missing-unapproved'
    $errorRecord = $null
    try {{ Repair-ExactPackageQueues $package -Approved:$approved }} catch {{ $errorRecord = $_ }}
    $expectedCalls = if ($global:case -in 'missing-approved','partial','failure') {{ 1 }} else {{ 0 }}
    $expectedError = $global:case -in 'missing-unapproved','busy','paused','job-enumerated','job-error','failure'
    if ($global:calls.Count -ne $expectedCalls -or (($null -ne $errorRecord) -ne $expectedError)) {{
        throw "Unexpected repair behavior: $global:case"
    }}
    if ($global:case -ceq 'missing-unapproved' -and -not $errorRecord.Exception.Data['MissingQueueRepair']) {{
        throw 'Missing approval signal'
    }}
}}
'PASS'
"""
            path = root / "repair-test.ps1"
            path.write_text(script, encoding="utf-8-sig")
            result = subprocess.run(
                [executable, "-NoProfile", "-NonInteractive", "-File", str(path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("PASS", result.stdout)

    @unittest.skipUnless(os.name == "nt", "requires Windows PowerShell")
    def test_sideload_rechecks_trusted_signature(self):
        windows_ps = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        installer = (ROOT / "desktop-pdf/tools/Install-Sideload.ps1").read_text()
        gate = installer.rsplit("$signature = Get-AuthenticodeSignature -LiteralPath $Package", 1)[1]
        gate = "$signature = Get-AuthenticodeSignature -LiteralPath $Package" + gate.split("\n$dependencies =", 1)[0]
        script = f"""
$ErrorActionPreference = 'Stop'
$Package = 'package.msix'
$signer = [pscustomobject]@{{ Thumbprint = 'original' }}
function Get-AuthenticodeSignature {{ param($LiteralPath)
    $certificate = if ($global:case -eq 'changed') {{ 'other' }} else {{ 'original' }}
    $status = if ($global:case -eq 'invalid') {{ 'HashMismatch' }} else {{ 'Valid' }}
    [pscustomobject]@{{ Status = $status; StatusMessage = $status;
        SignerCertificate = [pscustomobject]@{{ Thumbprint = $certificate }} }}
}}
foreach ($global:case in 'valid','invalid','changed') {{
    try {{
{gate}
        if ($global:case -ne 'valid') {{ throw 'signature gate accepted an invalid package' }}
    }} catch {{
        if ($global:case -eq 'valid' -or $_.Exception.Message -notlike 'Package signature is not valid*') {{ throw }}
    }}
}}
'PASS'
"""
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        result = subprocess.run(
            [windows_ps, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("PASS", result.stdout)

    @unittest.skipUnless(os.name == "nt", "requires Windows PowerShell")
    def test_install_verifier_selects_release_or_explicit_package(self):
        executable = shutil.which("pwsh")
        self.assertIsNotNone(executable, "PowerShell 7 is required to exercise the verifier")
        verifier = ROOT / "desktop-pdf/tools/VerifyInstall.ps1"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Config").mkdir()
            (root / "Config/IntegrationPdc.xml").write_text(
                '<root xmlns:p="urn:test"><Page p:psftype="Feature">'
                '<Option p:psftype="Option"/></Page></root>'
            )
            for release_count, dev_count, explicit, selected, expected_exit in (
                (1, 1, "", "FourDJapan.GenericPrintToPDF", 1),
                (0, 1, "", "Miyako.DesktopPdfIntegration", 1),
                (1, 1, "Miyako.DesktopPdfIntegration", "Miyako.DesktopPdfIntegration", 1),
                (2, 1, "", "FourDJapan.GenericPrintToPDF", 2),
                (0, 0, "", "Miyako.DesktopPdfIntegration", 2),
            ):
                script = f"""
function Get-AppxPackage {{
    param([string]$Name)
    $count = if ($Name -eq 'FourDJapan.GenericPrintToPDF') {{ {release_count} }} else {{ {dev_count} }}
    for ($i = 0; $i -lt $count; $i++) {{
        [pscustomobject]@{{ Name=$Name; PackageFullName="$Name-full"; PackageFamilyName="$Name-family";
            InstallLocation='{str(root).replace("'", "''")}'; Status='Ok' }}
    }}
}}
function Get-Printer {{ }}
$params = @{{}}
if ('{explicit}') {{ $params.PackageName = '{explicit}' }}
& '{str(verifier).replace("'", "''")}' @params
exit $LASTEXITCODE
"""
                encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
                result = subprocess.run(
                    [executable, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60
                )
                with self.subTest(release_count=release_count, dev_count=dev_count, explicit=explicit):
                    self.assertEqual(result.returncode, expected_exit, result.stderr)
                    output = json.loads(result.stdout)
                    if expected_exit == 1:
                        self.assertEqual(output["checks"][0]["detail"], f"{selected}-full status Ok")
                    else:
                        self.assertIn(f"Expected exactly one installed {selected}", output["error"])

    @unittest.skipUnless(os.name == "nt", "requires Windows command processor")
    def test_sideload_wrapper_module_paths_and_exit_status(self):
        executable = shutil.which("pwsh")
        self.assertIsNotNone(executable, "PowerShell 7 is required to exercise the wrapper")
        result = subprocess.run(
            [executable, "-NoProfile", "-NonInteractive", "-Command", "$env:PSModulePath"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=True
        )
        inherited = result.stdout.strip()
        self.assertIn("PowerShell", inherited)
        modules = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/Modules"
        available = [name for name in ("Appx", "PrintManagement")
                     if (modules / name / f"{name}.psd1").is_file()]
        wrapper = (ROOT / "desktop-pdf/tools/Install.cmd").read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Install.cmd").write_bytes(wrapper)
            (root / "Install-Sideload.ps1").write_text(
                "param([switch]$Fail)\n"
                "$ErrorActionPreference = 'Stop'\n"
                "Get-AuthenticodeSignature -LiteralPath (Join-Path $PSHOME 'powershell.exe') | Out-Null\n"
                "foreach ($name in 'Appx', 'PrintManagement') {\n"
                "    if (Test-Path -LiteralPath (Join-Path $PSHOME \"Modules\\$name\\$name.psd1\")) {\n"
                "        Import-Module $name -ErrorAction Stop; Write-Output \"synthetic-imported:$name\"\n"
                "    }\n"
                "}\n"
                "Write-Output 'synthetic-installer-completed'\n"
                "if ($Fail) { exit 37 }\n"
            )
            for mode in ("registry", "inherited-pwsh7"):
                env = os.environ.copy()
                for key in list(env):
                    if key.lower() == "psmodulepath":
                        del env[key]
                if mode == "inherited-pwsh7":
                    env["PSModulePath"] = inherited
                for fail in (False, True):
                    command = subprocess.list2cmdline([os.environ["ComSpec"], "/d", "/s", "/c"])
                    command += f' ""{root / "Install.cmd"}"{" -Fail" if fail else ""}"'
                    result = subprocess.run(
                        command,
                        input="\n", capture_output=True, text=True, encoding="utf-8",
                        errors="replace", timeout=120, env=env
                    )
                    with self.subTest(mode=mode, fail=fail):
                        self.assertEqual(result.returncode, 37 if fail else 0, result.stderr)
                        self.assertIn("synthetic-installer-completed", result.stdout)
                        for name in available:
                            self.assertIn(f"synthetic-imported:{name.strip()}", result.stdout)

    @unittest.skipUnless(os.name == "nt", "requires Windows PowerShell")
    def test_sideload_requires_and_reports_verifier(self):
        windows_ps = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        pwsh = shutil.which("pwsh")
        self.assertIsNotNone(pwsh, "PowerShell 7 is required to test both installer hosts")
        installer = (ROOT / "desktop-pdf/tools/Install-Sideload.ps1").read_text()
        footer = installer.split("$verify = Join-Path $PSScriptRoot 'VerifyInstall.ps1'", 1)[1]
        with tempfile.TemporaryDirectory() as directory:
            verify = Path(directory) / "VerifyInstall.ps1"
            for case, report, exit_code, succeeds in (
                ("ok", '{"ok":true,"warnings":false}', 0, True),
                ("warning", '{"ok":true,"warnings":true}', 0, True),
                ("fatal", '{"ok":false,"warnings":false}', 7, False),
                ("malformed", '{"ok":true}', 0, False),
                ("missing", "", 0, False),
            ):
                if case == "missing":
                    verify.unlink(missing_ok=True)
                else:
                    verify.write_text(
                        f"param([string]$PackageName)\nWrite-Output '{report}'\nexit {exit_code}\n"
                    )
                for executable in (windows_ps, pwsh):
                    script = f"""
$ErrorActionPreference = 'Stop'
$verify = '{str(verify).replace("'", "''")}'
$installed = [pscustomobject]@{{ Name = 'Test.Package' }}
function Step([string]$Text) {{ Write-Output "step:$Text" }}
{footer}
"""
                    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
                    result = subprocess.run(
                        [executable, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
                    )
                    with self.subTest(case=case, executable=executable):
                        self.assertEqual(result.returncode == 0, succeeds, result.stderr + result.stdout)
                        self.assertEqual("may be 600 dpi" in result.stdout + result.stderr, case == "warning")
                        if case == "fatal":
                            self.assertIn("VerifyInstall reported a problem", result.stderr)

    def test_package_cache_uses_calling_package_identity(self):
        job = (ROOT / "desktop-pdf/Job.h").read_text()
        journal = (ROOT / "desktop-pdf/ActivationJournalReport.h").read_text()
        root = job.split("inline IAsyncOperation<StorageFolder> Root() {", 1)[1].split("\n}", 1)[0]
        cache = journal.split("inline StorageFolder JournalCache() {", 1)[1].split("\n}", 1)[0]
        for body in (root, cache):
            self.assertIn("ApplicationData::Current().LocalCacheFolder()", body)
            self.assertNotIn("Package::Current", body)
            self.assertNotIn("DesktopPdfPrototypeDev", body)
            self.assertNotIn("Miyako.DesktopPdfIntegration", body)

    def test_scoped_build_profile_is_not_full_suite(self):
        helper = (ROOT / "desktop-pdf/build.ps1").read_text()
        checks = (ROOT / "desktop-pdf/BuildValidation.ps1").read_text()
        self.assertIn("$ValidationProfile = 'full-suite'", helper)
        self.assertIn("Clean exact-source checkout required", helper)
        self.assertIn("Assert-BuildValidation $build $ValidationProfile $sha $sourceTree", helper)
        self.assertIn("Unsigned package validation profile mismatch.", helper)
        self.assertIn("'IntegrationApp', 'IntegrationTask', 'IntegrationHost', 'IntegrationClient', 'IntegrationContract', 'IntegrationNative'", helper)
        self.assertIn("Checked $ctest @('--test-dir'", helper)
        scoped = helper.split("$checks = @(Invoke-ScopedBuildChecks", 1)[1].split("$receipt.build_directory", 1)[0]
        self.assertNotIn("ctests = 'passed'", scoped)
        self.assertIn("validation_status='passed'", scoped)
        self.assertIn("Scoped source changed during checks", scoped)
        self.assertIn("@('contract','isolated-journal-v3')", checks)
        self.assertIn("@('--isolated-journal',$testRoot)", checks)
        self.assertNotIn("ctest", checks.split("function Invoke-ScopedBuildChecks", 1)[1])
        self.assertNotIn("Remove-Item", checks)
        self.assertNotIn("Stop-Process", checks)
        self.assertIn("started_utc=", checks)
        self.assertIn("image_after=", checks)
        self.assertIn("Exact four scoped payloads required", checks)
        self.assertIn("Scoped compiler/SDK/tool facts mismatch", checks)

    def test_isolated_native_task_seam_only(self):
        task = (ROOT / "desktop-pdf/Task.cpp").read_text()
        seam = """private:
    std::shared_ptr<activation::Trace> const diagnosticOverride;
public:
    Task() = default;
    explicit Task(std::shared_ptr<activation::Trace> trace) : diagnosticOverride(std::move(trace)) {
        Require(diagnosticOverride != nullptr, "explicit task diagnostic override");
    }
"""
        self.assertEqual(task.count(seam), 1)
        old = task.replace(seam, "", 1).replace(
            "diagnosticOverride ? diagnosticOverride : std::make_shared<activation::Trace>()",
            "std::make_shared<activation::Trace>()", 1)
        self.assertEqual(hashlib.sha256(old.encode()).hexdigest(),
                         "0777a4df1d2fc940367623831209e80abbea0c8539a8f590b343ceae66eea076")
        run = task.split("void Run(", 1)[1]
        self.assertLess(run.index("diagnostics = diagnosticOverride ?"), run.index("Point::RunEnter"))
        self.assertLess(run.index("Point::RunEnter"), run.index("task.GetDeferral()"))
        self.assertLess(run.index("task.GetDeferral()"), run.index("task.Canceled("))
        for path, digest in {
            "ActivationDiagnostics.h": "991cbd412b9e5c41bf4510c1133f9642edf5f1cdc93db48817591294c843f8c4",
            "ActivationObservations.h": "16c76b4c965387ba4ce9c73b2485dc2d1d35f6bcac68eab2a88589e143fb65b2",
            "ObservationWire.h": "23b4daaa921de9ffe581c3d8f9cd2cf795c464aa457e93f9ea325b01172a67f5",
            "tools/journal.py": "0348fc6c6acfe644d1d7854193f22bb2a1fe8daed9f3811f3bdcf17b9e4deb68",
        }.items():
            self.assertEqual(hashlib.sha256((ROOT / "desktop-pdf" / path).read_bytes()).hexdigest(), digest)

    def test_isolated_native_selector_and_retention(self):
        native = (ROOT / "desktop-pdf/tests/Native.cpp").read_text()
        selected = native.split("if (argc != 1) {", 1)[1].split("\n        init_apartment", 1)[0]
        self.assertIn('argc == 3 && std::wstring_view(argv[1]) == L"--isolated-journal"', selected)
        self.assertIn("tests::FreshTrialRoot root(argv[2]);", selected)
        self.assertIn("tests::NativeJournalChecks(&root);", selected)
        self.assertIn("return 0;", selected)
        for forbidden in ("make_shared", "JournalChecks();", "ReportChecks();", "LifetimeChecks("):
            self.assertNotIn(forbidden, selected)
        journal = (ROOT / "desktop-pdf/tests/ActivationJournalNative.h").read_text()
        self.assertNotIn("TrialDirectory directory;", journal)
        directory = journal.split("struct TrialDirectory", 1)[1].split("struct TrialIo", 1)[0]
        self.assertIn("retained(suite != nullptr)", directory)
        self.assertLess(directory.index("if (retained) return;"), directory.index("remove_all"))
        self.assertIn("if (suite) path = suite->NewCase();", directory)
        for label in ("successful case tree retained", "failed case tree retained", "pending owner tree retained"):
            self.assertIn(label, journal)
        root = (ROOT / "desktop-pdf/tests/NativeTrialRoot.h").read_text()
        for forbidden in ("remove_all", "remove(", "temp_directory", "Package::", "ApplicationData::"):
            self.assertNotIn(forbidden, root)

    def test_isolated_native_injection_and_lifetime(self):
        journal = (ROOT / "desktop-pdf/tests/ActivationJournalNative.h").read_text()
        self.assertNotIn("make_shared<Trace>()", journal)
        self.assertNotIn("Package::Current", journal)
        self.assertNotIn("ApplicationData::Current", journal)
        self.assertIn("make_self<::Task>(std::shared_ptr<Trace>{})", journal)
        reentry = journal.split("for (unsigned instanceIndex", 1)[1].split("for (bool dataOwner", 1)[0]
        self.assertIn("instanceIndex < 2", reentry)
        self.assertIn("make_self<::Task>(injected)", reentry)
        self.assertIn("task->Run(instance.as<IBackgroundTaskInstance>());", reentry)
        self.assertIn("task->diagnostics == injected", reentry)
        self.assertLess(reentry.index("task->diagnostics.reset()"), reentry.index("!weak.expired()"))
        self.assertLess(reentry.index("task = nullptr;"), reentry.index("ReleasedTest(weak)"))
        self.assertEqual(journal.count("std::wstring Cache() override { return path; }"), 2)
        for forbidden in ("StorageFolder", "StorageFile", "FileIO::", "IAsyncInfo"):
            self.assertNotIn(forbidden, journal)
        report = journal.split("activation::ReportResult Report(", 1)[1].split("struct TestDeferral", 1)[0]
        self.assertIn("activation::NativeReportBackend backend(path, id);", report)
        self.assertNotIn("JournalIo::Report", report)

    def test_isolated_native_root_and_io_guards(self):
        root = (ROOT / "desktop-pdf/tests/NativeTrialRoot.h").read_text()
        constructor = root.split("explicit FreshTrialRoot(", 1)[1]
        self.assertLess(constructor.index("TrialPathText("), constructor.index("GetDriveTypeW("))
        self.assertLess(constructor.index("Hold(current)"), constructor.index("create_directory(path)"))
        self.assertIn("DRIVE_FIXED", constructor)
        self.assertIn("FILE_FLAG_OPEN_REPARSE_POINT", root)
        self.assertIn("FILE_ATTRIBUTE_REPARSE_POINT", root)
        self.assertNotIn("FILE_SHARE_DELETE", root)
        self.assertIn("OPEN_EXISTING", root)
        self.assertIn("path.parent_path().relative_path()", root)
        self.assertIn('path / (L"case-" + RandomId())', root)
        self.assertIn('part == L"." || part == L".."', root)
        self.assertIn('stem == L"CON"', root)
        self.assertIn("TrialPathChecks()", root)
        journal = (ROOT / "desktop-pdf/tests/ActivationJournalNative.h").read_text()
        self.assertEqual(journal.count("= Confined(target);"), 2)
        self.assertEqual(journal.count("= Confined(from);"), 1)
        self.assertEqual(journal.count("= Confined(to);"), 1)
        self.assertIn("Id(std::wstring_view(leaf).substr(8))", journal)
        self.assertNotIn("std::wstring_view(Confined(", journal)
        self.assertIn('leaf.ends_with(L".json")', journal)
        self.assertIn("FreshTrialRoot existing(suite->path.wstring());", journal)
        self.assertIn('io->Confined(suite->path.wstring() + L"\\\\DesktopPdf")', journal)
        self.assertIn("parent.find(L\"\\\\..\") == std::wstring::npos", journal)
        # 007: holding blocks the single native writer thread on a test-controlled event.
        write = journal.split("void Write(handle file, std::string_view bytes) override {", 1)[1].split("void Rename(", 1)[0]
        self.assertLess(write.index("SetEvent(entered.get());"), write.index("WaitTest(release.get(), 30000);"))
        self.assertLess(write.index("WaitTest(release.get(), 30000);"), write.index("JournalIo::Write(std::move(file), bytes);"))
        self.assertIn("SetEvent(writeExited.get())", write)
        self.assertIn("Native journal timing: %u records published in %.3f ms (%.3f ms/record)", journal)
        self.assertIn("fwprintf(stderr,", journal)

    def test_journal_preserves_routing_job_and_worker_sources(self):
        for path in ("printer/psa/App.cpp", "desktop-pdf/Client.cpp", "desktop-pdf/Contract.h",
                     "desktop-pdf/WorkerProcess.cpp", "desktop-pdf/WorkerProcess.h", "desktop-pdf/Job.h",
                     "printer/package/DiagnosticPdc.xml", "desktop-pdf/package/Strings/en-US/Resources.resw"):
            with self.subTest(path=path):
                self.assertEqual((ROOT / path).read_bytes(),
                                 package_cache(path, bundled(path, renamed(original(INTEGRATION_BASELINE, path)))))
        helper = (ROOT / "desktop-pdf/HostArguments.h").read_text()
        self.assertIn('L"/InvokerPRAID: SaveAs --mode Silent --job "', helper)
        self.assertIn("return ParseActivation(raw.substr(owner.size()));", helper)
        self.assertIn("return ParseActivation(raw);", helper)
        host = (ROOT / "desktop-pdf/Host.cpp").read_text()
        baseline_host = original(INTEGRATION_BASELINE, "desktop-pdf/Host.cpp").decode()
        self.assertEqual(host, baseline_host.replace('#include "WorkerProcess.h"',
                         '#include "WorkerProcess.h"\n#include "HostArguments.h"', 1)
                         .replace("auto activation = ParseActivation(raw);", "auto activation = ParseHostActivation(raw);", 1))
        native = (ROOT / "desktop-pdf/tests/Native.cpp").read_text()
        self.assertIn('ParseHostActivation(L"/InvokerPRAID: SaveAs --mode Silent --job " + job)', native)
        self.assertIn('Validate(request, hostActivation.id, hostActivation.mode, L"request")', native)
        build = (ROOT / "desktop-pdf/build.ps1").read_text()
        baseline_build = original(INTEGRATION_BASELINE, "desktop-pdf/build.ps1").decode()
        prefix = build.split("function Manifest(", 1)[0]
        prefix = prefix.replace("    [ValidateSet('full-suite', 'isolated-journal-v3')][string]$ValidationProfile = 'full-suite',\n", "", 1)
        prefix = prefix.replace(". (Join-Path $root 'BuildValidation.ps1')\n", "", 1)
        self.assertEqual(prefix, baseline_build.split("function Manifest(", 1)[0])
        self.assertEqual(build.split("function PackageEvidence(", 1)[1].split("\nFresh $OutputRoot", 1)[0],
                         renamed(baseline_build.split("function PackageEvidence(", 1)[1].split("\nFresh $OutputRoot", 1)[0]))
        self.assertIn("$receipt.app_ids = @('SaveAs', 'Client')", build)
        workflow = (ROOT / ".github/workflows/renderer-windows.yml").read_text()
        baseline_workflow = original(INTEGRATION_BASELINE, ".github/workflows/renderer-windows.yml").decode()
        fetch = f"git fetch --no-tags --depth=1 origin {DEPENDENCY} {PROOF} ae53b92a5e1f3fa442f41246079cde7e2f4afd47"
        self.assertEqual(baseline_workflow.count(fetch), 1)
        # The renderer Prepare step uses the inline VS expression that the pinned
        # renderer/tests/Check-BuildSupport.ps1 requires; the matrix maps to the same values.
        vs_matrix = "            -VisualStudioVersion '${{ matrix.visualStudio }}'"
        vs_inline = "            -VisualStudioVersion '${{ matrix.arch == 'arm64' && '2026' || '2022' }}'"
        self.assertEqual(baseline_workflow.count(vs_matrix), 1)
        self.assertEqual(workflow.count(vs_inline), 1)
        self.assertEqual(workflow, baseline_workflow.replace(
            fetch, fetch + " " + INTEGRATION_BASELINE + " " + JOURNAL_BASELINE + " " + OBSERVATION_BASELINE, 1
        ).replace(vs_matrix, vs_inline, 1))
        refs = re.search(r"git fetch --no-tags --depth=1 origin ([^\n]+)", workflow).group(1).split()
        self.assertEqual(refs, [DEPENDENCY, PROOF, "ae53b92a5e1f3fa442f41246079cde7e2f4afd47",
                                INTEGRATION_BASELINE, JOURNAL_BASELINE, OBSERVATION_BASELINE])

    def test_activation_diagnostics_are_separate_and_bounded(self):
        trace = (ROOT / "desktop-pdf/ActivationDiagnostics.h").read_text()
        task = (ROOT / "desktop-pdf/Task.cpp").read_text()
        self.assertIn("EventLimit = 32, IdentityChars = 256, RecordLimit = 8192", trace)
        self.assertIn("++counter;", trace)
        self.assertIn("~ScopedCounter() noexcept { --counter; }", trace)
        self.assertIn("ModuleLifetime() noexcept : ScopedCounter<ModuleCounter>(get_module_lock())", trace)
        self.assertIn("class Trace : private ModuleLifetime, public std::enable_shared_from_this<Trace>", trace)
        self.assertIn("defined(WINRT_NO_MODULE_LOCK) || defined(WINRT_CUSTOM_MODULE_LOCK)", trace)
        for forbidden in ("FreeLibrary", "LoadLibrary", "HMODULE"):
            self.assertNotIn(forbidden, trace)
        self.assertIn("accepted == EventLimit - 1", trace)
        self.assertIn("events[accepted++] = finish", trace)
        self.assertIn('L"4d-pdf-printer.activation-diagnostic"', trace)
        self.assertIn('L"ActivationDiagnostics"', trace)
        self.assertIn("GetCurrentApplicationUserModelId(&length, buffer.data())", trace)
        self.assertIn("identity.error == APPMODEL_ERROR_NO_APPLICATION", trace)
        for state in ('L"available"', 'L"unavailable"', 'L"invalid-response"', 'L"error"'):
            self.assertIn(state, trace)
        self.assertIn('L"identity_error"', trace)
        self.assertIn('L"identity_validation_error"', trace)
        self.assertIn("CoIncrementMTAUsage(&cookie)", trace)
        self.assertIn("CoDecrementMTAUsage(cookie)", trace)
        self.assertIn("Require(type == APTTYPE_MTA", trace)
        writer = trace.split("static fire_and_forget Drain(", 1)[1].split("\npublic:\n", 1)[0]
        self.assertLess(writer.index("co_await resume_background()"), writer.index("Apartment apartment"))
        self.assertLess(writer.index("co_await resume_background()"), writer.index("if (self->folder.empty()) Initialize(self);"))
        self.assertEqual(writer.split("static fire_and_forget WriteReceipt(", 1)[0].count("co_await"), 1)
        self.assertIn("if (self->state.stop || !self->state.journal.Pop(event))", writer)
        self.assertIn("self->state.Fail(static_cast<std::uint32_t>(hr.value))", writer)
        enqueue_failure = trace.split('Failure(L"activation diagnostics enqueue"', 1)[1]
        self.assertIn("state.Fail(static_cast<std::uint32_t>(hr.value))", enqueue_failure)
        self.assertIn('Failure(L"activation diagnostics write", hr)', trace)
        self.assertNotIn("get_strong", trace)
        self.assertNotIn("BackgroundTaskDeferral", trace)
        for forbidden in ("JobTitle", "destination", "SourceContent", "source.oxps",
                          "Jobs", "Registrations", "init_apartment", "std::thread",
                          "StartDoc", "SetPrinter", "WaitForSingleObject"):
            self.assertNotIn(forbidden, trace)
        add = trace.split("void Add(", 1)[1].split("void Cancel(", 1)[0]
        self.assertNotIn("co_await", add)
        self.assertNotIn("Publish(", add)
        begin = task.split("fire_and_forget Begin()", 1)[1].split("DataAdmission AdmitData(", 1)[0]
        before_start = begin.split("session.Start();", 1)[0]
        self.assertNotIn("co_await", before_start)
        self.assertIn("Trace(activation::Point::StartBefore)", before_start)
        self.assertIn("Trace(activation::Point::StartReturned)", begin)
        self.assertIn("CallbackWaitMs = 60ull * 60 * 1000", task)
        self.assertLess(begin.index("auto deadline = callbackDeadline.load();"),
                        begin.index("Trace(activation::Point::StartReturned)"))
        self.assertIn("callbackDeadline = GetTickCount64() + CallbackWaitMs;", task)
        self.assertIn("arrival < callbackDeadline.load()", task)
        self.assertIn("RecordFinish(activation::Reason::CallbackDeadline, false, 1, true)", task)
        self.assertIn("while (gate.Waiting() && GetTickCount64() < deadline)", begin)
        self.assertIn("co_await resume_after(std::chrono::seconds(1))", begin)
        self.assertIn("ClaimCallbackTimeout([]() noexcept { return GetTickCount64(); })", begin)
        self.assertIn("StartFinalizer();", begin)
        metadata = task.split('stage = L"capture"', 1)[0]
        for point in ("RunEnter", "TriggerBefore", "TriggerAcquired", "SessionBefore", "SessionSubscribed",
                      "DataEnter", "EndpointChecked", "ContentChecked", "ConfigurationChecked",
                      "SelectorChecked", "RegistrationChecked", "SubmissionChecked", "MetadataValidated"):
            self.assertIn(f"activation::Point::{point}", metadata)
        self.assertIn("Trace(job ? activation::Point::DataFailure : activation::Point::PreJobFailure, primary)", task)
        self.assertLess(task.index("auto timeout = DefaultCompletionMs, deadline = Deadline(Now(), timeout);"),
                        task.index("Trace(activation::Point::ConfigurationChecked)"))
        factory = task.split("struct Factory", 1)[1]
        self.assertNotIn("activation::", factory)

    def test_activation_instrumentation_preserves_job_finalizer(self):
        task = (ROOT / "desktop-pdf/Task.cpp").read_text()
        baseline = original(OBSERVATION_BASELINE, "desktop-pdf/Task.cpp").decode()
        def block(text, start, end):
            return text.split(start, 1)[1].split(end, 1)[0]
        for start, end in (
            ("void ReleaseDeferral()", "fire_and_forget Finalize()"),
            ("auto uri = session.Printer()", "auto tickEnd = GetTickCount64()"),
            ("StorageFile target{nullptr};", "auto launchEnd = GetTickCount64()"),
            ("auto result = launch.GetResults();", "if (stop() || regCanceled) {"),
            ("if (!cancelSent) {", "if (mode == Mode::SaveAs"),
        ):
            self.assertEqual(block(task, start, end), block(baseline, start, end))
        self.assertIn("return stopSample.Evaluate", task)
        self.assertIn("if (stop() || regCanceled) {", task)
        for call in ("launch.Status()", "launch.Cancel()", "launch.GetResults()", "args.CompleteJob(status)"):
            self.assertEqual(task.count(call), baseline.count(call), call)
        launch = block(task, "auto launchEnd", "auto result = launch.GetResults();")
        self.assertLess(launch.index("launch.Cancel();"), launch.index('throw hresult_error(HRESULT_FROM_WIN32(ERROR_TIMEOUT)'))
        self.assertEqual(task.count("args.CompleteJob(status);"), 1)
        self.assertIn("auto deadline = callbackDeadline.load();", task)
        self.assertIn("auto elected = reserved || gate.ClaimFinish(dataOwner);", task)
        self.assertIn("if (RecordFinish(reason, dataOwner, caller)) StartFinalizer();", task)
        self.assertIn("if (!gate.ClaimData())", task)
        self.assertIn("activation::FinalAttempt release", task)
        self.assertIn("auto reason = finalReason.load();", task)
        self.assertIn("co_await diagnostics->Finish(reason, deferral != nullptr, began)", task)
        self.assertEqual(task.count("deferral.Complete();"), 1)
        tail = '        if (primary.value < 0 && job) {'
        observed_tail = task.split(tail, 1)[1].split("struct Factory", 1)[0]
        for addition in (
            "        bool completeOwned = false;\n",
            "            if (diagnostics) completeOwned = diagnostics->Observe().CompleteEnter(\n"
            "                {activation::ObservationStamp(), static_cast<std::uint32_t>(status)});\n",
            "            if (diagnostics) diagnostics->Observe().CompleteReturn(completeOwned, {activation::ObservationStamp(), {}});\n",
            "            if (diagnostics) diagnostics->Observe().CompleteReturn(\n"
            "                completeOwned, {activation::ObservationStamp(), static_cast<std::uint32_t>(primary.value)});\n",
            "            try { if (diagnostics) co_await diagnostics->FlushBeforeComplete(); }\n"
            "            catch (...) { Failure(L\"journal pre-complete flush\", to_hresult()); }\n",
        ):
            self.assertEqual(observed_tail.count(addition), 1)
            observed_tail = observed_tail.replace(addition, "", 1)
        observed_tail = observed_tail.replace("primary = to_hresult();\n            Trace(",
                                              "primary = to_hresult(); Trace(", 1)
        self.assertEqual(observed_tail,
                         baseline.split(tail, 1)[1].split("struct Factory", 1)[0].replace(
                             "Finish(activation::Reason::Normal, true);", "Finish(activation::Reason::Normal, true, 4);", 1).replace(
                             'co_await Publish(job, L"completion.json", completion);',
                             'PublishNative(std::wstring(job.Path()), L"completion.json", completion);', 1))
        # 008: completion.json is written synchronously (Win32) so Finish seals right after CompleteJob.
        self.assertEqual(task.count("PublishNative("), 2)
        self.assertNotIn('Publish(job, L"completion.json"', task)
        native = task.split("inline void PublishNative(", 1)[1].split("\n}\n", 1)[0]
        self.assertNotIn("co_await", native)
        self.assertIn('io.Write(io.Create(pending), "\\xEF\\xBB\\xBF" + text);', native)
        self.assertIn('io.Rename(pending, path + L"\\\\" + std::wstring(name));', native)
        self.assertIn("primary = to_hresult(); Trace(activation::Point::CompleteFailure, primary);", observed_tail)
        self.assertIn("Failure(stage.c_str(), primary);", task)
        # 006: bounded journal flush strictly between CompleteBefore and CompleteJob entry.
        data_tail = task.split(tail, 1)[1].split("struct Factory", 1)[0]
        self.assertEqual(task.count("FlushBeforeComplete()"), 2)
        late = task.split("if (admission != DataAdmission::OnTime)", 1)[1].split("StorageFolder job", 1)[0]
        self.assertLess(late.index("Finish(activation::Reason::CallbackDeadline"), late.index("FlushBeforeComplete()"))
        self.assertLess(late.index("FlushBeforeComplete()"), late.index("CompleteEnter("))
        self.assertLess(data_tail.index("Trace(activation::Point::CompleteBefore);"),
                        data_tail.index("co_await diagnostics->FlushBeforeComplete();"))
        self.assertLess(data_tail.index("co_await diagnostics->FlushBeforeComplete();"),
                        data_tail.index("CompleteEnter("))
        self.assertLess(data_tail.index("CompleteEnter("), data_tail.index("args.CompleteJob(status);"))
        # 006: framework cancellation is post-complete teardown only after published CompleteJob entry.
        canceled = task.split("auto token = task.Canceled(", 1)[1].split("bool installed;", 1)[0]
        self.assertIn("teardown = context.origin == 0 && complete.entry.state == 2;", canceled)
        self.assertLess(canceled.index("auto complete = observations.ReadComplete();"),
                        canceled.index("teardown = context.origin == 0"))
        self.assertLess(canceled.index("context = observations.EnterCancel(context);"),
                        canceled.index("teardown = context.origin == 0"))
        self.assertIn("auto chosen = teardown ? activation::Reason::PostCompleteTeardown : activation::Reason::Canceled;",
                      canceled)
        self.assertIn("self->ObserveCancellation(context, chosen);", canceled)
        self.assertIn("self->Finish(chosen, false, 3);", canceled)
        self.assertEqual(task.count("PostCompleteTeardown"), 2)
        # 007: only post-complete teardown asks the journal to keep draining within the cancel budget.
        self.assertEqual(task.count(
            "diagnostics->Cancel(GetTickCount64(), context, reason == activation::Reason::PostCompleteTeardown);"), 1)
        self.assertEqual(task.count("ObserveCancellation(context);"), 1)
        # The SDK COM header declares this export without noexcept; body/factory stay exact.
        unload = 'extern "C" HRESULT __stdcall DllCanUnloadNow()'
        baseline_factory = baseline.split("struct Factory", 1)[1]
        self.assertEqual(task.split("struct Factory", 1)[1], baseline_factory)
        self.assertIn(unload, task)

    def test_journal_terminal_backend_and_ack_boundary(self):
        trace = (ROOT / "desktop-pdf/ActivationDiagnostics.h").read_text()
        backend = (ROOT / "desktop-pdf/ActivationJournalReport.h").read_text()
        self.assertIn("DrainMs = 1500, FinalizeMs = 2000, ReportMs = 500, CancelMs = 250", trace)
        self.assertIn("published = event.sequence", trace)
        publish = trace.split("static void PublishEvent(", 1)[1].split("static fire_and_forget Drain(", 1)[0]
        self.assertLess(publish.index("self->io->Create(staging)"), publish.index("self->io->Write(std::move(file), bytes)"))
        self.assertLess(publish.index("self->io->Write(std::move(file), bytes)"), publish.index("self->io->Rename("))
        self.assertLess(publish.index("self->io->Rename("), publish.index("self->state.Published(event)"))
        self.assertIn('auto bytes = "\\xEF\\xBB\\xBF" + to_string(record.Stringify());', publish)
        self.assertIn('self->folder + L"\\\\" + std::to_wstring(event.sequence) + L".json"', publish)
        self.assertIn("self->io->Folder(folder, false);", publish)
        self.assertEqual(publish.count("self->io->Folder(root, true);"), 1)
        self.assertEqual(publish.count("self->io->Folder(parent, true);"), 1)
        # 007: per-record writes are synchronous native Win32 on the background writer; no WinRT storage.
        io = trace.split("struct JournalIo {", 1)[1].split("\n};\n", 1)[0]
        self.assertIn("CreateDirectoryFromAppW(path.c_str(), nullptr)", io)
        self.assertIn("if (!openIfExists || error != ERROR_ALREADY_EXISTS)", io)
        self.assertIn("CreateFile2FromAppW(path.c_str(), GENERIC_WRITE, FILE_SHARE_READ, CREATE_NEW, &options)", io)
        self.assertIn("FILE_FLAG_OPEN_REPARSE_POINT", io)
        self.assertIn("WriteFile(file.get(), bytes.data()", io)
        self.assertIn("if (count != bytes.size())", io)
        self.assertIn("MoveFileFromAppW(from.c_str(), to.c_str())", io)
        self.assertIn("return TerminalCachePath();", io)
        for forbidden in ("FlushFileBuffers(", "MoveFileEx", "REPLACE_EXISTING", "DeleteFile", "co_await", "IAsync"):
            self.assertNotIn(forbidden, io)
        for forbidden in ("StorageFolder", "StorageFile", "FileIO::", "CreateFolderAsync", "CreateFileAsync",
                          "RenameAsync", "WriteTextAsync", "IAsyncInfo", "IAsyncOperation", "CancelOperation",
                          "CancelCurrent", "TrackedOperation", "Track(", "ApiEntry(", "cancelRequested"):
            self.assertNotIn(forbidden, trace)
        self.assertIn("inline constexpr std::uint64_t TeardownDrainMs = 125;", trace)
        self.assertIn("if (!failure) failure =", trace)
        self.assertIn("Require(!decision", trace)
        self.assertIn('{"deferral_release_observed", "false"}', trace)
        self.assertIn('{"version", Number(version, 5)}', trace)
        self.assertIn('{"cancel_requested", "false"}', trace)
        self.assertIn('if (version == 5) wire += std::string(",\\"cancellation_drain\\":")', trace)
        self.assertIn("PreCompleteFlushMs = 500, PreCompleteSliceMs = 25;", trace)
        self.assertIn("std::uint8_t version = 5) {", trace)
        self.assertIn("version == 2 ? 2300u : 3300u", trace)
        baseline = original(OBSERVATION_BASELINE, "desktop-pdf/ActivationDiagnostics.h").decode()
        state = trace.split("class PublicationState {", 1)[1].split("\ninline std::string ReceiptWire", 1)[0]
        cancel = state.split("void Cancel(std::uint64_t tick, bool postComplete = false) noexcept {", 1)[1].split("\n    }\n", 1)[0]
        self.assertIn("auto& cutoff = postComplete ? teardown : canceled;", cancel)
        self.assertNotIn("stop", cancel)
        self.assertIn("if (finalizing && (canceled || now >= DrainEnd(*finalizing))) stop = true;", state)
        self.assertIn("return teardown ? (std::min)(end, *teardown + TeardownDrainMs) : end;", state)
        self.assertIn("auto state = canceled ? DrainState::Canceled :", state)
        self.assertIn("!canceled && teardown.has_value(), deferral", state)
        finish = trace.split("IAsyncAction Finish(", 1)[1]
        old_finish = baseline.split("IAsyncAction Finish(", 1)[1]
        for old, new in (
            ("end = (std::min)(began + DrainMs, FinalizeDeadline(began, state.canceled));", "end = state.DrainEnd(began);"),
            ("FinalizeDeadline(began, state.canceled), deferral);",
             "FinalizeDeadline(began, state.Cutoff()), deferral);\n"
             "                    decision.observations.first = firstApplied;\n"
             "                    decision.observations.minimum = minimumApplied;\n"
             "                    decision.flush = preComplete;"),
            ("        CancelOperation();\n", ""),
            ("(std::min)(reportEnd, FinalizeDeadline(began, state.canceled));",
             "(std::min)(reportEnd, FinalizeDeadline(began, state.Cutoff()));"),
        ):
            self.assertEqual(old_finish.count(old), 1, old)
            old_finish = old_finish.replace(old, new, 1)
        self.assertEqual(finish, old_finish)
        self.assertIn("co_await resume_on_signal", trace)
        self.assertNotRegex(trace, r"\b(?:action|operation|launch)\.get\(")
        self.assertIn("CREATE_NEW", backend)
        self.assertIn("MoveFileFromAppW", backend)
        self.assertIn("FlushFileBuffers", backend)
        for forbidden in ("DeleteFile", "MoveFileEx", "REPLACE_EXISTING", "FileIO::", "SetSecurity"):
            self.assertNotIn(forbidden, backend)
        self.assertIn('L"\\\\DesktopPdfJournal-"', backend)
        self.assertIn("PRIVATE OneCore", (ROOT / "desktop-pdf/CMakeLists.txt").read_text())
        self.assertIn("else result.secondaryCloseError = closeError;", backend)
        self.assertIn("ReportFailures(result,", trace)
        self.assertIn('L"journal terminal secondary close"', trace)

    def test_dependency_snapshot_exact(self):
        names = subprocess.check_output(
            ["git", "ls-tree", "-r", "--name-only", DEPENDENCY, "--", "renderer", "docs/renderer"],
            cwd=ROOT, text=True,
        ).splitlines()
        actual = subprocess.check_output(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--",
             "renderer", "docs/renderer"], cwd=ROOT, text=True,
        ).splitlines()
        self.assertEqual(len(names), 33)
        self.assertEqual(set(actual), set(names), "Unexpected/missing dependency source")
        for name in names:
            with self.subTest(path=name):
                self.assertEqual((ROOT / name).read_bytes(), original(DEPENDENCY, name))

    def test_corrected_geometry_is_exact_extraction(self):
        self.assertEqual(
            (ROOT / "desktop-pdf/tests/PhysicalMapping.h").read_bytes(),
            original(PROOF, "desktop/proof/PhysicalMapping.h"),
        )

    def test_distinct_identity_and_endpoints(self):
        manifest_bytes = (ROOT / "desktop-pdf/package/AppxManifest.xml").read_bytes()
        self.assertEqual(manifest_bytes.count(b'Version="0.1.0.8"'), 1)
        self.assertEqual(manifest_bytes.replace(b'Version="0.1.0.8"', b'Version="0.1.0.2"', 1),
                         renamed(original(JOURNAL_BASELINE, "desktop-pdf/package/AppxManifest.xml")))
        helper_bytes = (ROOT / "desktop-pdf/build.ps1").read_bytes()
        self.assertEqual(helper_bytes.count(b"'0.1.0.8'"), 1)
        def manifest_guard(raw):
            return raw.split(b"function Manifest(", 1)[1].split(b"function PackageEvidence(", 1)[0]
        self.assertEqual(manifest_guard(helper_bytes).replace(b"'0.1.0.8'", b"'0.1.0.2'", 1),
                         manifest_guard(original(JOURNAL_BASELINE, "desktop-pdf/build.ps1")))
        package = ET.parse(ROOT / "desktop-pdf/package/AppxManifest.xml").getroot()
        identity = package.find("m:Identity", NS)
        self.assertEqual(identity.attrib["Name"], "Miyako.DesktopPdfIntegration")
        self.assertEqual(identity.attrib["Publisher"], "CN=DesktopPdfPrototypeDev")
        self.assertEqual(identity.attrib["Version"], "0.1.0.8")
        apps = {app.attrib["Id"]: app for app in package.findall("m:Applications/m:Application", NS)}
        self.assertEqual(len(package.findall("m:Applications/m:Application", NS)), 2)
        self.assertEqual(set(apps), {"SaveAs", "Client"})
        app = apps["SaveAs"]
        self.assertEqual(app.attrib["Executable"], "IntegrationApp.exe")
        self.assertEqual(app.attrib["EntryPoint"], "DesktopPdfIntegration.App")
        self.assertEqual(app.attrib[f"{{{NS['u10']}}}SupportsMultipleInstances"], "true")
        extensions = app.findall("m:Extensions/psa:Extension", NS)
        self.assertEqual(len(extensions), 2)
        queues = {ext.find("psa:PrintSupportVirtualPrinter", NS).attrib["PrinterUri"]:
                  ext.find("psa:PrintSupportVirtualPrinter", NS) for ext in extensions}
        self.assertEqual(set(queues), {"desktop-pdf:save-as", "desktop-pdf:silent"})
        baseline = ET.fromstring(original(INTEGRATION_BASELINE, "desktop-pdf/package/AppxManifest.xml"))
        for app_id, uri in (("SaveAs", "desktop-pdf:save-as"), ("Silent", "desktop-pdf:silent")):
            queue = queues[uri]
            self.assertEqual(queue.attrib["PrinterUri"], uri)
            self.assertEqual(queue.attrib["PreferredInputFormat"], "application/oxps")
            self.assertEqual(queue.attrib.get("OutputFileTypes"), "pdf" if app_id == "SaveAs" else None)
            before = baseline.find(f"m:Applications/m:Application[@Id='{app_id}']/m:Extensions/psa:Extension", NS)
            after = next(ext for ext in extensions if ext.find("psa:PrintSupportVirtualPrinter", NS).attrib["PrinterUri"] == uri)
            self.assertEqual(ET.tostring(after), ET.tostring(before), "PSA extension must move unchanged")
        self.assertEqual(len(app.findall("m:Extensions/*", NS)), 3)
        hosts = package.findall("m:Applications/m:Application/m:Extensions/desktop:Extension", NS)
        self.assertEqual(len(hosts), 1)
        self.assertEqual(hosts[0].attrib, {
            "Category": "windows.fullTrustProcess", "Executable": "IntegrationHost.exe",
        })
        client = apps["Client"]
        self.assertEqual(ET.tostring(client), ET.tostring(baseline.find("m:Applications/m:Application[@Id='Client']", NS)))
        self.assertEqual(client.attrib[f"{{{NS['u10']}}}RuntimeBehavior"], "packagedClassicApp")
        self.assertEqual(client.attrib[f"{{{NS['u10']}}}TrustLevel"], "mediumIL")

    def test_labels_and_pdc_stage_wiring(self):
        resw = ET.parse(ROOT / "desktop-pdf/package/Strings/en-US/Resources.resw").getroot()
        self.assertEqual({item.attrib["name"]: item.findtext("value") for item in resw}, {
            "SaveAsQueue": "Generic Print to PDF",
            "SilentQueue": "Generic Print to PDF (Silent)",
        })
        cmake = (ROOT / "desktop-pdf/CMakeLists.txt").read_text()
        self.assertIn("DiagnosticPdc.xml", cmake)
        self.assertIn("IntegrationPdc.xml", cmake)
        native_targets = re.search(r"foreach\(target (.*?)\)(.*?)endforeach\(\)", cmake, re.S)
        self.assertEqual(set(native_targets.group(1).split()), {
            "IntegrationContract", "IntegrationWorkerProcess", "IntegrationTask", "IntegrationApp",
            "IntegrationHost", "IntegrationClient", "IntegrationNative", "IntegrationProcessTests",
            "IntegrationWorkerFixture",
        })
        self.assertIn("UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX", native_targets.group(2))
        self.assertIn("/W4 /WX /EHsc /permissive- /utf-8", native_targets.group(2))
        self.assertIn("target_link_libraries(${target} PRIVATE windowsapp ole32)", native_targets.group(2))
        self.assertIn('CMAKE_GENERATOR_PLATFORM STREQUAL "ARM64"', cmake)
        self.assertIn("set(PDF_PACKAGE_ARCH arm64)", cmake)
        self.assertIn('install(FILES "${CMAKE_CURRENT_BINARY_DIR}/AppxManifest.xml"', cmake)
        installed = re.search(r"install\(TARGETS (.*?) RUNTIME", cmake).group(1).split()
        self.assertEqual(set(installed), {"IntegrationApp", "IntegrationTask", "IntegrationHost", "IntegrationClient"})
        self.assertIn("IntegrationProcessTests PRIVATE IntegrationWorkerProcess", cmake)
        cases = re.search(r"foreach\(case (.*?)\)", cmake).group(1).split()
        self.assertEqual(set(cases), {
            "success", "crash", "deadline", "cancel", "precancel", "malformed", "duplicate",
            "trailing", "missing", "mismatch", "exit24", "exit71", "descendant", "breakaway",
            "handles", "channel", "killclose", "publish", "existing", "race", "pubcancel",
            "journal", "validation",
        })
        self.assertEqual(len(cases), 23)
        process = (ROOT / "desktop-pdf/tests/Process.cpp").read_text()
        for call in ("Render(", "PublishNew(", "Reconcile(", "Observe(", "area->StopOwned()"):
            self.assertIn(call, process)
        self.assertIn('std::string_view(error.what()) == "destination exists/unsupported"', process)
        self.assertIn('Require(existingReason, "expected exact existing-file semantic rejection', process)
        self.assertLess(process.index("Original publication rejection HRESULT="), process.index('"publication branch outcome"'))
        self.assertIn("std::rethrow_exception(primary)", process)
        worker = (ROOT / "desktop-pdf/WorkerProcess.cpp").read_text()
        self.assertIn('IsWellKnownSid(sid, WinBuiltinAdministratorsSid) ||', worker)
        self.assertIn('NonPropagatingDirectoryTraversalGrant(ace->Mask, header->AceFlags)', worker)
        header = (ROOT / "desktop-pdf/WorkerProcess.h").read_text()
        self.assertIn("inline constexpr bool NonPropagatingDirectoryTraversalGrant(ACCESS_MASK mask, BYTE flags) noexcept", header)
        self.assertIn("constexpr ACCESS_MASK allowed = FILE_TRAVERSE | SYNCHRONIZE;", header)
        self.assertIn("(flags == 0 || flags == INHERITED_ACE) && (mask & ~allowed) == 0", header)
        self.assertIn("NonPropagatingDirectoryTraversalGrant(0x00100020u, 0)", process)
        self.assertIn("constexpr ACCESS_MASK subsets[]{0, FILE_TRAVERSE, SYNCHRONIZE, allowed};", process)
        self.assertIn("flags != 256", process)
        self.assertIn("bit != 32", process)
        self.assertIn("NonPropagatingDirectoryTraversalGrant(right | allowed, flags)", process)
        validation = process.split("void Validation(", 1)[1]
        self.assertLess(validation.index("bit != 32"), validation.index("SafeParents("))
        self.assertNotIn("S-1-", worker + header)
        for forbidden in ("SetNamedSecurityInfo", "SetSecurityInfo", "SetFileSecurity"):
            self.assertNotIn(forbidden, worker + header + process)
        for field in ("; directory=", "; sid=", "; ace_type=", "; ace_flags=", "; access_mask="):
            self.assertIn(field, worker)
        self.assertIn("ConvertSidToStringSidW", worker)
        self.assertNotIn("LookupAccountSid", worker)
        host = (ROOT / "desktop-pdf/Host.cpp").read_text()
        self.assertLess(host.index("ConfiguredRuntime(root)"), host.index("Render(runtime,"))
        helper = (ROOT / "desktop-pdf/build.ps1").read_text()
        self.assertIn("$identity.Version -cne '0.1.0.8'", helper)
        self.assertIn("'Build', 'Package', 'SignCopy'", helper)
        self.assertIn("No automatic fetch/install.", helper)
        for ref in (DEPENDENCY, PROOF):
            self.assertIn(ref, helper)
        for forbidden in ("New-SelfSignedCertificate", "Import-Certificate", "Add-AppxPackage",
                          "Assert-PrinterPackage", "Assert-PrinterResourceDump", "printer/build.ps1",
                          "'/nv'", "Invoke-WebRequest", "git fetch"):
            self.assertNotIn(forbidden, helper)
        package_marker = "} else {\n            $build = if ($ValidationProfile -ceq 'isolated-journal-v3') {"
        self.assertEqual(helper.count(package_marker), 1)
        package = helper[helper.index(package_marker):]
        self.assertNotIn("'--build'", package)
        self.assertNotIn("Checked $ctest", package)
        self.assertIn("PackageEvidence $package $pri", package)
        self.assertIn("ConvertFrom-ScopedBuildReceipt ([IO.File]::ReadAllText", package)
        self.assertIn("Get-Content -LiteralPath (Join-Path $BuildDirectory 'own-build.json') -Raw | ConvertFrom-Json", package)

    def test_install_verifier_is_read_only(self):
        text = (ROOT / "desktop-pdf/tools/VerifyInstall.ps1").read_text()
        allowed = {"ConvertFrom-Json", "ConvertTo-Json", "ForEach-Object", "Get-AppxPackage", "Get-Content",
                   "Get-Item", "Get-PrintConfiguration", "Get-Printer", "Join-Path", "Set-StrictMode",
                   "Sort-Object", "Test-Path", "Where-Object"}
        used = set(re.findall(r"\b[A-Z][a-z]+-[A-Z][A-Za-z]+\b", text))
        self.assertEqual(used - allowed, set())
        for forbidden in ("SetValue", "DeleteValue", "CreateSubKey", "OpenSubKey($", "WriteAll", "Invoke-",
                          "Start-Process", "IntegrationClient.exe", "Out-File", "> "):
            self.assertNotIn(forbidden, text)
        self.assertIn("OpenSubKey('PrinterDriverData')", text)
        self.assertIn("V4_PDC_ChangeID", text)

    def test_workflow_execution_contract(self):
        # Deliberately static guards, not a YAML parser or Windows execution proof.
        text = (ROOT / ".github/workflows/renderer-windows.yml").read_text()
        header, jobs = text.split("\njobs:\n", 1)
        own, renderer = jobs.split("\n  standalone:\n", 1)
        self.assertTrue(own.startswith("  integration:\n"))
        self.assertIn("  pull_request:\n", header)
        self.assertIn("  push:\n    branches: [main]\n", header)
        for path in ("renderer/**", "docs/renderer/**", "desktop-pdf/**",
                     "printer/psa/App.cpp", "printer/package/DiagnosticPdc.xml",
                     "printer/BuildSupport.ps1", ".github/workflows/renderer-windows.yml"):
            self.assertEqual(header.count(f"'{path}'"), 2, path)
        self.assertIn("options: [own-code, full]\n        default: full\n        required: true", header)
        self.assertRegex(header, r"expected_sha:\n(?:        .*\n)*?        required: true")
        self.assertIn("permissions:\n  contents: read\n", header)
        self.assertIn("GIT_CONFIG_COUNT: '1'", header)
        self.assertIn("GIT_CONFIG_KEY_0: core.autocrlf", header)
        self.assertIn("GIT_CONFIG_VALUE_0: 'false'", header)
        self.assertEqual(text.count("ref: ${{ github.event.pull_request.head.sha || github.sha }}"), 2)
        self.assertEqual(text.count("persist-credentials: false"), 2)
        self.assertNotIn("refs/pull/", text)
        for section in (own, renderer):
            self.assertIn("fail-fast: false", section)
            for arch, runner, vs in (("x64", "windows-2022", "2022"),
                                     ("arm64", "windows-11-arm", "2026")):
                self.assertIn(f"- arch: {arch}\n            runner: {runner}\n"
                              f"            visualStudio: '{vs}'", section)
        self.assertIn("EXPECTED_SHA: ${{ inputs.expected_sha }}", own)
        self.assertIn("SELECTED_SCOPE: ${{ github.event_name == 'workflow_dispatch' && inputs.scope || 'full' }}", own)
        self.assertIn("$head -cne $env:SOURCE_SHA", own)
        self.assertIn("'^[0-9a-fA-F]{40}$'", own)
        self.assertIn("$head -cne $env:EXPECTED_SHA.ToLowerInvariant()", own)
        self.assertIn("Automatic events must run full regressions.", own)
        self.assertLess(own.index("id: guard"), own.index("git fetch"))
        self.assertLess(own.index("id: guard"), own.index("Checked cmake"))
        self.assertIn(f"git fetch --no-tags --depth=1 origin {DEPENDENCY} {PROOF} "
                      "ae53b92a5e1f3fa442f41246079cde7e2f4afd47", own)
        self.assertIn("$actual -cne $env:TARGET_ARCH", own)
        self.assertIn("Get-PrinterBuildPlan", own)
        self.assertIn("[version]'4.2.0'", own)
        self.assertIn("[version]'3.24.0'", own)
        self.assertIn("-T', 'v143'", own)
        self.assertIn("-DCMAKE_SYSTEM_VERSION=10.0.26100.0", own)
        self.assertIn("Windows Kits/10/Include/10.0.26100.0/um/Windows.h", own)
        self.assertIn("Assert-PrinterPeMachine", own)
        for binary in ("IntegrationApp.exe", "IntegrationTask.dll", "IntegrationHost.exe",
                       "IntegrationClient.exe", "IntegrationContract.exe", "IntegrationNative.exe",
                       "IntegrationProcessTests.exe", "IntegrationWorkerFixture.exe"):
            self.assertIn(f"'{binary}'", own)
        ctest = re.search(r"Checked ctest @\((.*?)\)", own, re.S).group(1)
        self.assertIn("'--no-tests=error'", ctest)
        self.assertNotRegex(ctest, r"'-(?:R|E|L|LE)'")
        self.assertIn("desktop-pdf/tests/Source.py", own)
        self.assertIn("git show --format= --check HEAD", own)
        for forbidden in ("renderer/tools/build-windows.ps1", "actions/setup-python@",
                          "pip install", "vcpkg.exe", "makeappx", "makepri", "--install", "-Stage SignCopy"):
            self.assertNotIn(forbidden, own)
        self.assertIn("if: ${{ success() && steps.native.outcome == 'success' }}", own)
        self.assertIn("./desktop-pdf/build.ps1 -Stage Package", own)
        self.assertLess(own.index("Checked ctest"), own.index("id: package"))
        self.assertIn("PACKAGE_OUTCOME: ${{ steps.package.outcome }}", own)
        self.assertIn("packaging_outcome = $env:PACKAGE_OUTCOME", own)
        self.assertIn("unsigned_package_verified = ($env:PACKAGE_OUTCOME -eq 'success')", own)
        self.assertIn("schema = '4d-pdf-printer.own-code-ci'; version = 2", own)
        self.assertIn("needs: integration\n", renderer)
        self.assertIn("if: ${{ needs.integration.result == 'success' && "
                      "(github.event_name != 'workflow_dispatch' || inputs.scope == 'full') }}", renderer)
        stages = [renderer.index(f"-Stage {stage}") for stage in ("Prepare", "Build", "Test")]
        self.assertEqual(stages, sorted(stages))
        self.assertEqual(renderer.count("& renderer/tools/build-windows.ps1"), 3)
        self.assertNotIn("inventory-windows.ps1", renderer)
        self.assertNotIn("-RuntimeRoot", renderer)
        self.assertIn("VCPKG_BINARY_SOURCES: clear", renderer)
        self.assertNotIn("continue-on-error", text)
        self.assertNotIn("actions/cache@", text)
        self.assertNotIn("[skip ci]", text)
        uploads = re.findall(r"(?m)^          path: \|\n((?:            .+\n)+)", text)
        self.assertEqual(len(uploads), 2)
        self.assertEqual({line.strip() for line in uploads[0].splitlines()}, {
            "${{ env.EVIDENCE }}/receipt.json", "${{ env.EVIDENCE }}/pe-machines.json",
            "${{ env.EVIDENCE }}/source-checks.txt", "${{ env.EVIDENCE }}/build-and-tests.txt",
            "${{ env.EVIDENCE }}/native-ctest.txt",
            "${{ env.EVIDENCE }}/package-evidence.json",
        })
        self.assertEqual({line.strip() for line in uploads[1].splitlines()}, {
            "renderer/build-evidence-${{ matrix.arch }}/runtime-imports.json",
            "renderer/build-evidence-${{ matrix.arch }}/build-provenance.json",
            "renderer/build-evidence-${{ matrix.arch }}/native-test-receipt.json",
            "renderer/build-evidence-${{ matrix.arch }}/test-results.txt",
            "renderer/build-evidence-${{ matrix.arch }}/notices/*/copyright",
            "renderer/build-evidence-${{ matrix.arch }}/notices/*/vcpkg.spdx.json",
            "renderer/build-windows-${{ matrix.arch }}/Testing/Temporary/LastTest.log",
        })
        for receipt_field in ("renderer_executed", "psa_activation_tested", "packaged_publication_tested", "productUsable"):
            self.assertIn(f"{receipt_field} = $false", own)
        self.assertIn("NATIVE_OUTCOME: ${{ steps.native.outcome }}", own)
        self.assertIn("head_verified = ($env:GUARD_OUTCOME -eq 'success')", own)
        for field in ("requested_visual_studio", "requested_sdk", "requested_toolset"):
            self.assertIn(f"{field} =", own)


if __name__ == "__main__":
    unittest.main()
