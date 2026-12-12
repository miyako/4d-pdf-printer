# Third-party software in Generic Print to PDF

Generic Print to PDF's own code is under the MIT License (`LICENSE` in the source repository,
<https://github.com/miyako/4d-pdf-printer>). The PDF renderer bundled under `Runtime\` in the
install folder is a separate program, `pdf-render-worker.exe`, that loads open-source libraries
as separate DLLs. They keep their own licences. The full copyright and licence text of every
library is in `Runtime\notices\<library>\copyright`, with its source origin in
`Runtime\notices\<library>\vcpkg.spdx.json`.

## LGPL libraries

These libraries are under the GNU Lesser General Public License (LGPL) 2.1 or later
(cairo: LGPL 2.1 or MPL 1.1):

| Library | DLLs |
|---|---|
| libgxps 0.3.2, with this project's patches | `gxps-2.dll` |
| cairo 1.18.6 | `cairo-2.dll` |
| GLib 2.90.1 | `glib-2.0-0.dll`, `gobject-2.0-0.dll`, `gio-2.0-0.dll`, `gmodule-2.0-0.dll` |
| gettext-libintl 0.22.5 | `intl-8.dll` |
| libiconv 1.19 | `iconv-2.dll` |

The other bundled libraries (FreeType under its FTL licence, fontconfig, pixman, libpng,
libjpeg-turbo, libtiff, LCMS, libarchive, Expat, libffi, PCRE2, zlib, bzip2, liblzma, LZ4,
Zstandard, Brotli) use permissive licences; their notices are in the same folder.
Portions of this software are copyright © The FreeType Project (www.freetype.org).
All rights reserved.

You may use, study, modify and redistribute these libraries under their licences. Nothing in
Generic Print to PDF's terms restricts that, including reverse engineering for debugging such
modifications.

## Source code

Each GitHub release that contains the renderer also contains
`GenericPrintToPDF-<version>-source-<arch>.zip` next to the installer. It holds, for that exact
build:

- the upstream source archive of every bundled library, byte-identical to what was compiled
  (each is listed with its SHA-512 in `sources.json`);
- the vcpkg port recipes (build scripts and patches) at the pinned vcpkg commit;
- this project's libgxps patches and the renderer build scripts.

`SOURCE-README.md` inside the archive explains how to rebuild.

## Using a modified library

The installed package is signed and read-only: Windows does not allow files inside it to be
replaced, and a replaced DLL would no longer match the package signature. Instead, Generic Print
to PDF can use a renderer runtime **that you build yourself**, kept in a folder you own:

1. Build a runtime for your PC's architecture (x64 or ARM64) from the source archive, with your
   modified library, using the included `renderer/tools/build-windows.ps1`
   (`-Stage Prepare`, `-Stage Build`, then `-Stage Test`). The result is the folder
   `renderer\build-runtime-<arch>`: `pdf-render-worker.exe`, its DLLs, `runtime-imports.json`,
   `native-test-receipt.json` and `build-provenance.json`. It must pass `-Stage Test`.
2. Copy that folder to a normal folder inside your user profile, for example
   `%USERPROFILE%\PdfRuntime`. It must be on a local fixed drive and must not be a link,
   a OneDrive or other cloud-synced folder, or shared with other users.
3. Run:

   ```text
   generic-pdf configure-runtime C:\Users\<you>\PdfRuntime
   ```

   From then on every print uses your runtime. The app checks that the folder's files still
   match its `runtime-imports.json`; if you change a file afterwards, run the command again.
4. To return to the bundled runtime, delete
   `%LOCALAPPDATA%\Packages\<package family name>\LocalCache\DesktopPdf\runtime.json`
   (the package family name is shown by `Get-AppxPackage *GenericPrintToPDF*`).
   Uninstalling the app also removes it.

## Written offer

If a release does not include the source archive, or you received the software without it,
write to the project through <https://github.com/miyako/4d-pdf-printer/issues> within three years
of that release and you will be given the complete corresponding source for it.
