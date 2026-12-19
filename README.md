<div align="center">

<img src="web/src/assets/Hi-Lite-Logo.png" alt="Hi-Lite logo" width="120">

# Hi-Lite

**Turn hours of footage into a highlight reel, right on your own computer.**

Gameplay, podcasts, sports. No account, no sign-up, and your video never leaves your machine.

[**Download for Windows**](https://github.com/seanng-1/hi-lite/releases) ·
[How it works](#how-it-works) ·
[Privacy](#what-leaves-your-machine) ·
[Contributing](CONTRIBUTING.md)

</div>

<img src="docs/images/workspace.png" alt="The Hi-Lite workspace: video preview, transcript, AI Highlights panel and source timeline, with a finished reel ready to download">

## Why Hi-Lite?

- 🎯 **Find moments by what was said.** Skim a transcript instead of scrubbing through video.
- ✨ **Or just describe them.** Ask for "clutch rounds and funny moments" and let AI pick the clips.
- ✂️ **Edit video like text.** Trim, split and reorder passages. Your original is never touched.
- 📱 **Export for anywhere.** 9:16, 16:9 or 1:1, with styled captions.
- 🔒 **Private by default.** Transcription, editing and export all happen on your computer.

## How it works

### 1. Import a recording

Pick a video. Hi-Lite transcribes it on your machine and splits it into timestamped passages.

### 2. Pick your clips

Read, play and tick the passages you want, then hit **Create Reel from Selected Clips**.
This works fully offline, no AI needed.

<img src="docs/images/pick-clips.png" alt="Transcript passages with timestamps, checkboxes and Play buttons" width="520">

### 3. Or let AI find them

Describe what you're after and hit **Auto-Generate Highlight Reel**.

<img src="docs/images/describe-moments.png" alt="AI Highlights panel asking: What moments do you want to find?" width="300">

Hi-Lite scores the recording against your description, using loud reactions as a hint, and
builds a reel from the best moments. Here it kept 7 of 19:

<img src="docs/images/reel-ready.png" alt="Activity bar: Ready! 7 of 19 highlights, with a Download Auto-Generated Reel button" width="700">

This step needs a local model or your own API key. See [Auto-Generate setup](#auto-generate-setup).

### 4. Polish and export

Open the **transcript editor** to fine-tune the cut, edit captions and choose a crop. Then
export one reel or separate clips.

## Install (Windows)

1. Download the latest installer from [Releases](https://github.com/seanng-1/hi-lite/releases).
2. Run it and import a video.

No Python, Docker or Whisper setup needed. The speech model (~500 MB) downloads once, on
first use.

On another platform? See [Quick start for developers](#quick-start-for-developers).

## What's in the editor

| | |
|---|---|
| **Search** | Find any word or phrase across the whole recording |
| **Captions** | Edit, style and burn them in, or download SRT/VTT |
| **Presets** | One-click Shorts, Landscape and Square settings |
| **Cleanup** | Suggests cuts for silences and filler words; you approve each one |
| **Checkpoints** | Save named versions and try another cut without losing this one |
| **Projects** | Autosaved, so you can reopen recent work without transcribing again |
| **Shortcuts** | Space to play, J/L to seek, `/` to search, Ctrl/Cmd+Z to undo; full list in the editor |

<details>
<summary><b>Good to know: formats, storage and backups</b></summary>

- **Formats:** H.264/AAC MP4 previews most reliably. FFmpeg can still export some formats
  that the preview can't play.
- **Keep your original.** Previews and new exports need it. Back it up together with your
  project folder, and don't swap it for different footage.
- **Linked originals (desktop app):** link a video instead of copying it. If you move the
  file, use **Relink original** to point to it again without retranscribing.
- **Disk space:** rendering uses temporary files, including lossless audio, so leave some room.
- **Where projects live:** `HI_LITE_DATA_DIR/projects/<id>/`. A recording from an older
  version appears as **Previous recording**.
- **Checkpoints:** up to 50 per project. They don't include your media, so they aren't a
  full backup. Restoring one saves your current edit first.
- **Suggested clips:** suggestions labeled **local heuristics** are made offline without AI.
  You review every suggestion before it replaces your edit.
- **Two windows open?** Conflicting saves never overwrite each other.
- **Command line:** `python backend/main.py video.mp4 --render-segments` renders every segment up front.

</details>

## What leaves your machine

Your video and audio are never uploaded, under any feature.

| What you do | What goes over the network |
|---|---|
| Upload, transcribe, cut clips, review, select manually, export | Nothing |
| First transcription after install | One-time Whisper model download from Hugging Face (~500 MB) |
| Auto-Generate with a **local model** | Nothing — scoring runs on your own machine |
| Auto-Generate with an **API backend** | The transcript text of your video, sent to the provider **you** configured with your own key. With **Use audio peaks** on, lines near a loud moment carry a short `[LOUD 0.8]` mark; the audio itself is analysed on your machine and never sent |

**AI Settings** in the app always shows which backend is active and what it sends.

## Auto-Generate setup

Pick one. Without either, the button stays disabled and everything else still works.

**Option A: local model.** Nothing leaves your machine. Install [Ollama](https://ollama.com), then:

```bash
ollama pull qwen2.5:7b-instruct
```

Hi-Lite finds it automatically and prefers it over any API. Other servers with
OpenAI-compatible `/v1` routes, such as llama.cpp, work too.

**Option B: your own API key.** Open **AI Settings** and enter a base URL, model and key.
OpenAI, OpenRouter, Together and anything else that speaks `/v1/chat/completions` will work.
Your key is stored on your machine and only sent to the URL you entered.

Want to wire up something else for development or education? See
[Custom third-party providers](CONTRIBUTING.md#custom-third-party-providers). You are
responsible for complying with the terms of service of anything you integrate.

## Quick start for developers

```bash
# Backend (Flask, :8000), run from the repo root
pip install -r requirements.txt
python3 backend/web_interface.py

# Frontend (Vite, :5173 — proxies API calls to :8000)
cd web && npm install && npm run dev
```

Requires Python 3.12+, Node 20, and ffmpeg on PATH. A Docker dev environment is also
available — see [CONTRIBUTING.md](CONTRIBUTING.md) for that, the Electron shell, and
Windows packaging.

To see real exported output from synthetic footage, try the [export demo](demos/README.md).

<details>
<summary><b>Configuration (environment variables)</b></summary>

| Env var | Default | Purpose |
|---|---|---|
| `WHISPER_MODEL` | `small` | Whisper model size (`tiny` for quick tests) |
| `HI_LITE_PRE_BUFFER` / `HI_LITE_POST_BUFFER` | `0.5` / `0.75` | Seconds of padding around each clip |
| `HI_LITE_PORT` | `8000` | Backend port |
| `HI_LITE_DATA_DIR` | repo root | Where projects, uploads, exports, and models live |
| `HI_LITE_LLM_BACKEND` | auto | Force the Auto-Generate backend: `local` or `api` |
| `HI_LITE_LLM_BASE_URL` / `HI_LITE_LLM_API_KEY` / `HI_LITE_LLM_MODEL` | OpenAI / — / `gpt-4o-mini` | API backend settings (also editable in-app) |
| `HI_LITE_LLM_LOCAL_URL` / `HI_LITE_LLM_LOCAL_MODEL` | `http://127.0.0.1:11434` / `qwen2.5:7b-instruct` | Local backend settings |
| `HI_LITE_AUDIO_PEAKS` | `1` | Use loud moments in the audio to steer Auto-Generate (`0` turns it off; also a checkbox in the app) |

</details>

## Contributing

Issues and PRs welcome — [CONTRIBUTING.md](CONTRIBUTING.md) has the architecture tour,
dev environments, and the Windows-packaging gotchas that have bitten us before.

## License

Copyright (C) 2025 seanng-1

Hi-Lite is free software licensed under [GPL-3.0-or-later](LICENSE). It comes with
ABSOLUTELY NO WARRANTY, to the extent permitted by law.

The Windows installer bundles ffmpeg and other third-party software — see
[THIRD-PARTY-LICENSES.md](THIRD-PARTY-LICENSES.md) for their licenses and for the
written offer of corresponding source.
