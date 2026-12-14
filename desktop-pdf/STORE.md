# Releasing Generic Print to PDF (Microsoft Store and sideload)

Maintainer procedure. End users read [INSTALL.md](INSTALL.md).

The engineering pipeline (`build.ps1` Build / Package / SignCopy) is unchanged and remains the
only producer of tested binaries. `release.ps1` turns its unsigned package into a release package:

| Release change | Why |
|---|---|
| Renderer runtime under `Runtime\` | No `configure-runtime` step for users. `ConfiguredRuntime` uses `<InstalledPath>\Runtime` when no developer `runtime.json` override exists, with the same inventory, hash, receipt and architecture checks. |
| `Microsoft.VCLibs.140.00.UWPDesktop` dependency | The renderer DLLs are /MD and import `vcruntime140.dll` / `msvcp140.dll`. The Store installs this framework automatically. |
| `generic-pdf.exe` execution alias on **Client** | Stable command name on `PATH` instead of the versioned `WindowsApps` path. |
| Client `AppListEntry="none"` | The command-line client has no Start menu tile. |
| Identity, version, display names | From Partner Center (below). `resources.pri` is rebuilt so `ms-resource:` labels resolve under the new identity name. |
| Assets | Generated "PDF" placeholders, or `-AssetsDirectory` with `StoreLogo`, `Square44x44Logo`, `Square150x150Logo`, `SplashScreen` (`.png`, scale variants allowed). |

## 1. Release clearance (blocking for the Store)

- [x] Renderer runtime release-cleared: `release-clearance.json` records the decision for the
      pinned renderer snapshot and vcpkg commit. The renderer still marks every runtime
      `INTERNAL-TEST-DELIVERY.txt`; `release.ps1 -ReleaseClearance` checks the runtime against the
      record, drops that marker from the packaged copy and adds `THIRD-PARTY-SOFTWARE.md`. Without
      it, `release.ps1` refuses an internal runtime unless `-AllowInternalTestRuntime` is given, and
      `Bundle` then refuses to write the `.msixupload`. LGPL obligations, met per release:
      - corresponding source: `tools/Collect-RuntimeSource.ps1` builds
        `GenericPrintToPDF-<version>-source-<arch>.zip` (upstream archives matched by SHA-512, vcpkg
        recipes, libgxps overlay patches, build scripts) and the release attaches it; it fails if any
        LGPL port lacks its source;
      - notices: `Runtime\notices\` plus `THIRD-PARTY-SOFTWARE.md` in the package and the kit;
      - using a modified library: the existing developer override,
        `generic-pdf configure-runtime <folder>` (described in `THIRD-PARTY-SOFTWARE.md`). Signed
        files inside the package are never replaced in place.
      Changing the renderer pin or vcpkg commit means reviewing and updating `release-clearance.json`.
- [x] Repository licence chosen: MIT for the project's own code (`LICENSE`).
- [ ] Native runtime for each shipped architecture (`build-runtime-x64`, `build-runtime-arm64`),
      each with a passed `native-test-receipt.json`.
- [ ] Privacy policy URL (the app collects nothing; Partner Center still asks for one).

## 2. Partner Center

1. Register as an individual developer at <https://storedeveloper.microsoft.com> (free for
   individuals).
2. *Apps and games > New product > MSIX or PWA app*; reserve **Generic Print to PDF**.
3. *Product management > Product identity*: copy
   `Package/Identity/Name` → `-IdentityName`, `Package/Identity/Publisher` → `-Publisher`
   (`CN=<GUID>`), `Package/Properties/PublisherDisplayName` → `-PublisherDisplayName`.

## 3. Build

Per architecture, on a native machine of that architecture, from a clean checkout of the release
commit (`release.ps1` requires the checkout's `Resources.resw` to match the engineering package's
`source_sha`). These are the `build.ps1` invocations used for the 0.1.0.8 device gates:

```powershell
$src = 'C:\src\4d-pdf-printer\desktop-pdf'
$out = 'C:\rel\0.2.0.0'
$common = @{ Architecture = 'ARM64'; VisualStudioVersion = '2022'; ValidationProfile = 'isolated-journal-v3'; CMakePath = $cmake }
& "$src\build.ps1" -Stage Build   @common -OutputRoot "$out\arm64-build" -PythonPath $python
& "$src\build.ps1" -Stage Package @common -OutputRoot "$out\arm64-package" -BuildDirectory "$out\arm64-build\build"
& "$src\release.ps1" -Stage Package -OutputRoot "$out\arm64-release" `
    -EngineeringPackage "$out\arm64-package\DesktopPdfIntegration.msix" `
    -RuntimeRoot 'C:\src\4d-pdf-renderer\renderer\build-runtime-arm64' `
    -IdentityName '<Name>' -Publisher 'CN=<GUID>' -PublisherDisplayName '<display name>' -Version 0.2.0.0
```

Repeat for x64, then bundle both:

```powershell
& "$src\release.ps1" -Stage Bundle -OutputRoot "$out\bundle" `
    -ReleasePackages "$out\arm64-release\<Name>_0.2.0.0_arm64.msix", "$out\x64-release\<Name>_0.2.0.0_x64.msix"
```

`Bundle` writes `<Name>_<Version>.msixbundle` and, when every runtime is release-cleared,
`<Name>_<Version>.msixupload`. Every stage writes `release-evidence.json` (inputs, hashes,
identity, runtime digests).

The version must be `major.minor.build.0`; the Store reserves the revision field. Each submission
needs a higher version than the last.

## 4. Test the exact Store identity before submitting

Sign a copy with a local code-signing certificate whose subject equals the Partner Center
publisher (`CN=<GUID>`), then install it with the sideload kit:

```powershell
& "$src\release.ps1" -Stage SignCopy -OutputRoot "$out\sideload" `
    -Package "$out\bundle\<Name>_0.2.0.0.msixbundle" -CertificateThumbprint <thumbprint>
& "$out\sideload\Install.cmd"
```

`SignCopy` also writes the public `.cer`, `Install.cmd`, `Install-Sideload.ps1`, `Uninstall.ps1`,
`VerifyInstall.ps1` and `INSTALL.md`, so the folder can be zipped as a sideload release.

Check: both queues with the new names, `VerifyInstall.ps1` exit 0, and inspect its warnings (a
Save As capability mismatch is permitted but does not validate its advertised options), a Save As
print from Notepad, and a silent print through `generic-pdf`. Uninstall before installing
the Store build: a sideloaded and a Store package with the same identity conflict.

The development identity (`Miyako.DesktopPdfIntegration`, `CN=DesktopPdfPrototypeDev`) is the
default, so a release built without identity parameters updates an installed engineering package
for device testing.

## 4a. Signed releases from GitHub Actions

`.github/workflows/release.yml` produces sideload releases signed with the 4D Japan **Azure Artifact
Signing** profile (`fourD-japan/fourD-public`) through the central service
[miyako/4d-windows-signing](https://github.com/miyako/4d-windows-signing). No certificate or secret
lives in this repository, and users do not import a `.cer`: the signer chains to *Microsoft
Identity Verification Root Certificate Authority 2020*, which Windows already trusts.

| Mode | Content | Result |
|---|---|---|
| `canary` | Own code only, no `Runtime\` (cannot render PDFs) | Workflow artifact `signed-release-canary`; nothing published |
| `release` | Full bundle with the renderer runtime | Draft GitHub release `v<version>`; publish it by hand after a device check |

Run it from **main** only (*Actions > Signed release > Run workflow*). Pick `mode` and `bump`
(`patch`, `minor` or `major`); nothing else is needed. The version is the latest `v<major>.<minor>.<build>.0`
tag plus the bump (the first release is `0.2.0.0`); the run summary shows it. `version` optionally
overrides it with a higher `major.minor.build`, and `expected_sha` optionally makes the run stop if main
is not that commit. A draft release creates its tag only when you publish it, so publish or delete a
draft before cutting the next release. Tags cannot start a release: the central signer accepts only a
manual run on main. The jobs:

1. **preflight**: dispatch/ref/SHA/version checks. `release` also refuses while
   `desktop-pdf/release-clearance.json` is missing or invalid, while there is no `LICENSE`, or when
   the tag exists (section 1).
2. **build** (native x64 and ARM64): `build.ps1` Build + Package (CTests included), renderer runtime
   in `release` mode, then `release.ps1 -Stage Package` with Publisher set to the certificate subject
   `CN=株式会社フォーディー・ジャパン, O=株式会社フォーディー・ジャパン, L=渋谷区, S=Tokyo-to, C=JP`.
   Windows installs a package only when its signer subject equals this Publisher.
3. **bundle**: `release.ps1 -Stage Bundle`, then uploads exactly `GenericPrintToPDF.msixbundle` as
   `windows-unsigned-<run>-<attempt>`. This job has no OIDC permission.
4. **sign**: the central reusable workflow, pinned by full SHA. It re-checks this repository, workflow,
   branch, event, run and artifact digest against its policy, confirms the bundle and every member are
   unsigned with the expected Publisher, signs with SHA-256 and an RFC 3161 timestamp, and verifies
   subject, profile EKU and pinned roots.
5. **verify**: binds the signed bundle to this run and its unsigned input, then
   `release.ps1 -Stage Kit` checks the signature on Windows and assembles the kit (`Install.cmd`,
   scripts, `INSTALL.md`, `signing-evidence.json`) plus `SHA256SUMS.txt`.
6. **publish** (`release` only): draft GitHub release.

Only the package/bundle signature is added. The PE files inside are not individually signed: the
bundled runtime's hashes are pinned by `runtime-imports.json` and checked at print time, so signing
them would need a runtime inventory regenerated after signing.

Identity defaults: `FourDJapan.GenericPrintToPDF`, publisher display name
`株式会社フォーディー・ジャパン`. Override with the repository variables `RELEASE_IDENTITY_NAME` and
`RELEASE_PUBLISHER_DISPLAY_NAME`. The package family differs from the development identity, so a
signed release installs side by side with an engineering build rather than updating it. A Store
submission still uses the Partner Center identity (section 2) and is re-signed by the Store.

### One-time activation

1. Merge the 4d-windows-signing change that admits MSIX bundles. Merge it with a merge commit, not a
   squash, so the pinned commit `09964a4f21d39f2d2b26b0276e6a52ab22b30bcd` stays on its main.
2. Point the shared Entra flexible FIC's `job_workflow_ref` at
   `miyako/4d-windows-signing/.github/workflows/sign-windows.yml@09964a4f21d39f2d2b26b0276e6a52ab22b30bcd`.
   The pin in `release.yml` and the FIC must always name the same SHA.
3. Dispatch `oidc-subject-probe.yml` from main and check that its `sub` equals the policy entry's
   `oidc_subject` (`repo:miyako@1725068/4d-pdf-printer@1436676651:ref:refs/heads/main` assumed). Fix
   the policy if it differs, then merge the enrollment.
4. Dispatch `release.yml` with `mode=canary`, then install the canary kit on a Windows 11 24H2 device:
   `Install.cmd` must report "trusted by Windows" and both queues must appear. Uninstall it afterwards.

## 5. Submission

- *Packages*: upload the `.msixupload`. Device family: Windows 10/11 Desktop. The manifest's
  minimum is build 26100 (Windows 11 24H2); earlier builds cannot install it.
- *Restricted capability* `runFullTrust`, justification:
  > The app is a Print Support App virtual printer. Its full-trust host process renders the print
  > job (OXPS) to PDF with a bundled native renderer in a separate, job-object-limited worker
  > process and writes the PDF to the location the user chose in the Windows Save As dialog, or
  > to a file the user registered in advance with the included command-line tool. Rendering and
  > file publication cannot run inside the app container.
- *Pricing*: free. *Age rating*: questionnaire (no user content, no network).
- *Store listing*:
  - Short description: "Print to PDF from any app, with a Save As printer and a silent printer
    for automation."
  - Description: list both printers, the `generic-pdf` command, "rendered locally, nothing
    uploaded", and third-party open-source notices (also installed under `Runtime\notices`).
  - Screenshots (at least one, 1366×768 or larger): the print dialog listing both printers; the
    Save As dialog; a resulting PDF.
- *Notes for certification*: "Open Notepad, type text, File > Print, choose *Generic Print to PDF*,
  Print, choose a file name. The PDF is written there. The *(Silent)* printer is for automation
  and only writes files registered with `generic-pdf register`; without a registration it
  completes the job without output by design."

## Known review risks

- Launching the **SaveAs** app from Start opens an empty window (the PSA entry point has no UI).
  Reviewers may treat that as broken. Options: give it a short "how to use" page, or hide it with
  `AppListEntry="none"` (Store may then require another discoverable entry point).
- Print Support App virtual printers published by individuals are uncommon in the Store; if
  certification rejects the extension, the fallback is the signed sideload release from section 4a.
- The silent queue renders nothing for unregistered jobs, which a tester may report as a defect;
  the certification note above explains it.
