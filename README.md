# 4d-pdf-printer

Windows PDF virtual-printer feasibility and isolated libgxps/Cairo conversion
for 4D. **Not a finished PDF printer, installer or plugin.** No PDF size or
reliability improvement has been measured.

The [printer prototype](docs/printer/README.md) targets Windows 11 24H2+
(build 26100), using PSA v4 virtual-printer APIs, not a legacy v4 printer driver.
It includes a diagnostic OXPS-capture MSIX, separate Save As / no-file-UI endpoints,
a native GDI submission probe with an actual Windows-service entry point, and
Windows build automation. It does not render PDFs or launch an external helper.
The build explicitly selects x64 (default) or ARM64 with isolated, PE-checked
packages/probes; ARM64 is a compatibility/control test, not a proven queue fix.

**The headless service gate is open:** PSA activation and an allowed external
coordinator handoff must be demonstrated for a named-user Windows service before
desktop login and after sign-out. A hosted Windows build is not that evidence.
The first user-run Windows 11 installation reported package success but created
neither diagnostic queue; **queue registration is an earlier unresolved gate**.
No printing/service result is implied.
See the [runtime runbook](docs/printer/runbook.md),
[source-backed findings](docs/printer/sources.md), and
[conditional worker interface](docs/printer/handoff.md).

The independent renderer is developed separately under `renderer/` and
`docs/renderer/`. No AGPL component is selected by the printer prototype. Use
synthetic data only in this public repository.

## License

The project's own code is under the [MIT License](LICENSE). Third-party components keep
their own licences: the bundled renderer libraries (libgxps, including this project's
patches, cairo, GLib and others) are mostly LGPL; see `renderer/third-party/`,
`printer/THIRD-PARTY-NOTICES.txt` and [the renderer dependency notes](docs/renderer/dependencies.md).
The MIT License does not change those terms. How releases meet the LGPL (source archives on
each release, notices, using a modified renderer) is in
[desktop-pdf/THIRD-PARTY-SOFTWARE.md](desktop-pdf/THIRD-PARTY-SOFTWARE.md).

The separate [desktop integration source checkpoint](desktop-pdf/README.md)
combines on-demand full-trust activation with fresh renderer workers and both
system Save As and registered silent destinations. It is local source work,
not yet a Windows-built, installed or proven usable PDF printer; existing
diagnostic packages and queues are unchanged.
