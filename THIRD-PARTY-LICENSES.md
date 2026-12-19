# Third-party software in Hi-Lite

Hi-Lite itself is licensed under [GPL-3.0-or-later](LICENSE). The Windows installer
(`Hi-Lite Setup X.Y.Z.exe`, built by `.github/workflows/windows-build.yml` or
`scripts/build-windows.sh`) also contains the third-party software listed below. Each component
stays under its own licence; nothing here changes those licences.

The list is grouped by where each component ends up in an installed copy:

| Installed file | What it contains |
|---|---|
| `resources/bin/ffmpeg.exe`, `resources/bin/ffprobe.exe` | FFmpeg command-line tools |
| `resources/backend.exe` | Python runtime and the Python packages below (PyInstaller one-file bundle) |
| `Hi-Lite.exe` and its folder | Electron runtime (including Chromium and Node.js) |
| `resources/app.asar` | Hi-Lite's Electron code and its npm runtime dependencies |
| `resources/web/dist` | Hi-Lite's web UI (built by Vite; no third-party runtime libraries) |

## FFmpeg (ffmpeg.exe, ffprobe.exe)

- **Source of the binaries:** the "release essentials" Windows build published at
  <https://www.gyan.dev/ffmpeg/builds/>. The CI workflow downloads the latest release
  build each time the installer is built, so the FFmpeg version follows that build.
  Run `ffmpeg -version` in `resources/bin` of an installed copy to see the exact
  version and configuration that shipped.
- **Licence:** the gyan.dev essentials builds are configured with `--enable-gpl` and
  `--enable-version3`, which makes the binaries **GPL-3.0-or-later** as a whole
  (FFmpeg's own code is LGPL-2.1-or-later; the GPL libraries it is linked with make the
  combined binary GPL). See <https://ffmpeg.org/legal.html>.
- **Corresponding source:** FFmpeg's source for every release is available from
  <https://ffmpeg.org/releases/>, and the build configuration and the sources of the
  bundled libraries are linked from <https://www.gyan.dev/ffmpeg/builds/>.

### Written offer of corresponding source

For at least three years after the last time a given Hi-Lite installer version is
published on this repository's Releases page, the Hi-Lite maintainer (GitHub user
`seanng-1`) will give anyone who has that installer, on request and for no more than
the cost of providing it, a copy of the complete corresponding source code for the
FFmpeg binaries included in it. Ask by opening an issue at
<https://github.com/seanng-1/hi-lite/issues>.

## Python runtime and packages (backend.exe)

`backend.exe` is built by PyInstaller from `requirements-backend.txt`. Versions are not
pinned, so each build bundles whatever versions pip resolved at build time. Packages
pulled in only as dependencies of the ones below are covered by their own licences,
which ship inside their package metadata.

| Component | Licence | Notes |
|---|---|---|
| CPython 3.12 | PSF-2.0 | Python interpreter and standard library |
| PyInstaller bootloader | GPL-2.0-or-later with the PyInstaller bootloader exception | Starts `backend.exe` |
| Flask (and Werkzeug, Jinja2, MarkupSafe, ItsDangerous, Click, Blinker) | BSD-3-Clause | Local web server |
| Flask-CORS | MIT | |
| MoviePy | MIT | |
| imageio | BSD-2-Clause | Dependency of MoviePy |
| imageio-ffmpeg | BSD-2-Clause | Its Windows wheel also carries an FFmpeg executable, covered by the FFmpeg section above |
| Pillow | MIT-CMU (HPND) | Dependency of MoviePy |
| proglog, decorator | MIT, BSD-2-Clause | Dependencies of MoviePy |
| NumPy | BSD-3-Clause (bundled parts: 0BSD, MIT, Zlib, CC0-1.0; OpenBLAS is BSD-3-Clause) | |
| requests (and urllib3, idna, charset-normalizer, certifi) | Apache-2.0 (urllib3: MIT; idna: BSD-3-Clause; charset-normalizer: MIT; certifi: MPL-2.0) | |
| faster-whisper | MIT | Speech-to-text |
| CTranslate2 | MIT | Inference engine used by faster-whisper |
| ONNX Runtime | MIT | Voice activity detection |
| tokenizers | Apache-2.0 | |
| huggingface_hub | Apache-2.0 | Downloads Whisper models on first use |
| PyAV (`av`) | BSD-3-Clause | Its Windows wheel bundles FFmpeg shared libraries; see "Not verified" below |
| tqdm | MPL-2.0 AND MIT | |
| pandas | BSD-3-Clause | |
| openpyxl | MIT | |
| python-dotenv | BSD-3-Clause | |

## Whisper models (not bundled)

The installer does not include speech models. On first transcription, faster-whisper
downloads a converted Whisper model (for example `Systran/faster-whisper-small`) from
the Hugging Face Hub into `<data dir>/whisper_models`. The original Whisper weights are
released by OpenAI under the MIT licence; see each model's page on the Hub for the
converted model's terms.

## Electron app

| Component | Licence | Notes |
|---|---|---|
| Electron 31 | MIT | `LICENSE.electron.txt` ships next to `Hi-Lite.exe` |
| Chromium | BSD-3-Clause and others | `LICENSES.chromium.html` ships next to `Hi-Lite.exe` and lists every Chromium component |
| Node.js (inside Electron) | MIT | Covered by Electron's licence files |
| tree-kill 1.2.2 | MIT | |
| wait-on 7.2.0 | MIT | |
| axios 1.12.2, follow-redirects 1.15.11, form-data 4.0.4, proxy-from-env 1.1.0 | MIT | Dependencies of wait-on |
| joi 17.13.3, @hapi/hoek 9.3.0, @hapi/topo 5.1.0, @sideway/address 4.1.5, @sideway/formula 3.0.1, @sideway/pinpoint 2.0.0 | BSD-3-Clause | Dependencies of wait-on |
| rxjs 7.8.2 | Apache-2.0 | Dependency of wait-on |
| tslib 2.8.1 | 0BSD | Dependency of rxjs |
| lodash 4.17.21, minimist 1.2.8 | MIT | Dependencies of wait-on |
| asynckit, combined-stream, delayed-stream, mime-types, mime-db, es-set-tostringtag, es-errors, es-define-property, es-object-atoms, get-intrinsic, get-proto, dunder-proto, call-bind-apply-helpers, function-bind, gopd, has-symbols, has-tostringtag, hasown, math-intrinsics | MIT | Small helpers pulled in by form-data and axios; versions are in `electron/package-lock.json` |

## Not verified

- The exact FFmpeg build configuration changes with each gyan.dev release. The GPL-3.0
  statement above matches how gyan.dev describes its essentials builds; check
  `ffmpeg -version` on a shipped copy if you need the precise list of enabled libraries.
- PyAV's Windows wheels bundle their own FFmpeg libraries. Whether those were built in
  LGPL or GPL mode was not checked; either licence is compatible with Hi-Lite's
  GPL-3.0-or-later, and their source is available from the PyAV project
  (<https://github.com/PyAV-Org/PyAV>) and its FFmpeg build repository.
- Whether PyInstaller's hook for imageio-ffmpeg copies that package's FFmpeg executable
  into `backend.exe` depends on the PyInstaller hooks version used at build time.
