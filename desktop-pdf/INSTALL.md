# Generic Print to PDF: install and use

Generic Print to PDF adds two virtual printers to Windows:

| Printer | What it does |
|---|---|
| **Generic Print to PDF** | Asks where to save, like *Microsoft Print to PDF*. |
| **Generic Print to PDF (Silent)** | Saves without any dialog to a file name that a program registered beforehand with `generic-pdf`. Built for automation (for example 4D). |

PDFs are rendered on your PC. Nothing is uploaded, and no service or background process stays
running between print jobs.

## Requirements

- Windows 11 version 24H2 (build 26100) or later.
- An x64 or ARM64 PC (each gets a native build).

## Install

### From the Microsoft Store (recommended)

Open the *Generic Print to PDF* page in the Microsoft Store and choose **Get**. Windows installs the
app with its dependencies and adds both printers within a few seconds. Updates arrive automatically.

### Sideload build (testing, or before the Store listing is live)

1. Unzip the release folder. It contains the `.msixbundle` (or `.msix`), `Install.cmd` and helper
   scripts (test builds also contain a `.cer` certificate).
2. Double-click **`Install.cmd`**. It:
   - checks the signature. Releases from the project's GitHub Releases page are signed by
     株式会社フォーディー・ジャパン and already trusted by Windows, so nothing is imported. Test builds
     signed with a development certificate include a `.cer`, which it trusts (one UAC prompt);
   - downloads the Microsoft Visual C++ runtime framework only if it is missing;
   - installs or updates the package for your user account;
     if the exact package is already installed, its payload is checked and redeployment is skipped;
   - waits for both printers and runs `VerifyInstall.ps1`. Missing queues, package or runtime
     problems, and Silent printer capability mismatches fail installation verification.

The installer may finish with a **Save As printer capability warning**. Windows may offer different
settings, with a default of 600 dpi instead of 300 dpi, and may silently substitute selected
settings. Not all advertised options have been validated; check the resulting PDF when these
settings matter. The warning does not mean the Silent printer passed with mismatched capabilities.

If the exact package is already installed but one or both queues are missing, the sideload script
stops instead of silently redeploying. After backing up app data and confirming all its jobs are
finished, an administrator or user may explicitly rerun it with `-RepairMissingQueues`. This
re-registers the verified package for the current user; it can recreate queues and change their
settings. It refuses to repair existing app queues with jobs or queues that are not ready.

Advanced: `powershell -ExecutionPolicy Bypass -File Install-Sideload.ps1 -Package <file> -Certificate <file.cer>`.

### Single-file offline setup

The offline installer is being validated; the published 0.2.7.0 assets are still the bundle and
sideload ZIP. Do not distribute unsigned setup builds.

When a verified **`GenericPrintToPDF-setup.exe`** is supplied, download that one file and run it.
Check its Digital Signatures publisher is **株式会社フォーディー・ジャパン**, then choose **Install**.
It contains the unchanged signed application and Microsoft-signed x64 and ARM64 Visual C++
frameworks, selects your PC's architecture, and installs for your current Windows account.
No network download, certificate import, administrator request, forced app shutdown, uninstall,
or printer reset is performed. Close active print jobs first. An existing newer version is not
downgraded; an exact installed package is verified rather than redeployed.
If that package is intact but its printers are missing, interactive setup asks before attempting
the current-user registration repair described above. Silent setup never approves repair.

Windows must already trust the Microsoft and application signing chains; setup fails rather
than importing certificates if offline trust validation fails. Missing/broken printers and
other verification failures are shown as errors, not success. The Save As capability warning
described above is shown on the completion page if applicable. Detailed logs are retained under
`%LOCALAPPDATA%\GenericPrintToPDF\Setup`. Uninstall the application through **Installed apps**;
the setup executable does not create a second uninstaller.

## Print with Save As

Print from any app and choose **Generic Print to PDF**. Windows asks for a file name and location.

After Windows activates the printer, it has up to one hour to receive print data. A canceled job
may leave a background task waiting until that limit; Windows may end it sooner.

## Print silently (automation)

The Silent printer never shows a dialog. It saves only jobs whose **document name** equals a
selector issued by `generic-pdf.exe`, which the package adds to your `PATH` (a Windows app execution
alias). Every command prints one JSON line.

1. `generic-pdf register <destination.pdf> [completion-ms] [registration-ms]`
   reserves one exact new file. The destination must be a `.pdf` under your user profile, its folder
   must exist, and the file must not exist yet. The reply holds `id` and `selector` (`4dpdf:<id>`).
   Defaults: the print must complete within 300000 ms of `submitted`, and must be submitted within
   600000 ms of `register`.
2. `generic-pdf submitted <id>` immediately before you start printing. This starts the completion
   budget; a registration is used once and cannot be resubmitted.
3. Print to **Generic Print to PDF (Silent)** with the document name set to the `selector`.
4. `generic-pdf wait <id>` blocks until the PDF has been published. Exit code 0 = PDF saved,
   1 = failed, 2 = timed out or unknown (a cancel is recorded). `generic-pdf status <id>` returns
   at once (exit 3 = still pending). `generic-pdf cancel <id>` withdraws a registration.

Silent jobs never overwrite an existing file. A job with any other document name fails without output.
The one-hour wait for print data also applies to the Silent printer, even if a longer completion
budget was registered.

Example (Windows PowerShell):

```powershell
$reg = generic-pdf register "$env:USERPROFILE\Documents\hello.pdf" | ConvertFrom-Json
Add-Type -AssemblyName System.Drawing
$doc = New-Object System.Drawing.Printing.PrintDocument
$doc.PrinterSettings.PrinterName = 'Generic Print to PDF (Silent)'
$doc.DocumentName = $reg.selector
$doc.add_PrintPage({ param($s, $e)
    $e.Graphics.DrawString('Hello', (New-Object System.Drawing.Font 'Segoe UI', 24), [System.Drawing.Brushes]::Black, 100, 100) })
generic-pdf submitted $reg.id | Out-Null
$doc.Print()
generic-pdf wait $reg.id
```

## Check an installation

Run `powershell -File VerifyInstall.ps1` (in the release folder, or `desktop-pdf\tools` in the
repository). It changes nothing and prints JSON. Exit 0 means no fatal checks failed; inspect
`warnings` and the individual checks because Save As capability or change-ID mismatches are warnings.
Exit 1 means a fatal check failed; exit 2 means verification could not run. It checks both queues,
their change IDs, reported capabilities and defaults (A4, portrait, 300 dpi, colour), and the
presence of required runtime files. A missing change ID can be reported even if capabilities match.

The verifier selects the release package when installed, otherwise the development package.
To check a specific package when both are installed, pass `-PackageName` followed by its identity
name, for example `-PackageName Miyako.DesktopPdfIntegration`.

If a queue offers 600 dpi or dozens of paper sizes, Windows created it without the app's
capabilities. Removing the package also removes its job records and other app data; back up any data
you need before uninstalling and reinstalling.

## Uninstall

*Settings > Apps > Installed apps > Generic Print to PDF > Uninstall*, or run `Uninstall.ps1`
(add `-RemoveCertificate` to also remove a sideload certificate; one UAC prompt). Windows removes
both printers and the app's job records. PDFs you saved are not touched.

## Third-party software

The PDF renderer bundled under `Runtime\` in the install folder uses open-source libraries
(cairo, libgxps, libarchive, GLib, FreeType, fontconfig and others). Their licences are in
`Runtime\notices\`. Several are LGPL: `THIRD-PARTY-SOFTWARE.md` in this kit lists them, says where
their source code is (the `*-source-<arch>.zip` files on the same GitHub release) and how to make
the app use a renderer you built yourself.

The offline setup wizard is built with unmodified [Inno Setup](https://jrsoftware.org/isinfo.php).
Its embedded framework packages are the Microsoft Visual C++ UWP Desktop Runtime packages.
