# gen-center

A self-hosted studio for AI video, image and music generation. One web panel drives [ComfyUI](https://github.com/comfyanonymous/ComfyUI)
on your own GPU: it writes the prompts, queues the work, recovers from crashes, and shows what it made in a gallery
that works as well on a phone as on a desktop.

It has four sides, which share one GPU queue:

| | Shorts | Video | Image | Music |
|---|---|---|---|---|
| Makes | Vertical YouTube Shorts from a topic: script, narration, stock footage and a lip-synced AI presenter | A film from one image and a brief, from a single 5-second clip up to 10 minutes | Sets of up to 100 images, from text or by editing images you give it | Songs with vocals from a style and lyrics, up to 6 minutes each (YuE2) |
| Audio | Always narrated | None, an uploaded file, or text to speech | None | The song |
| Workflows | Those saved in ComfyUI ending in `_shorts` | Every other workflow saved in ComfyUI | Those saved in ComfyUI starting `image_` | Those saved in ComfyUI starting `music_`, or that save audio |
| Result | Uploads to YouTube | Download | Download | Play and download |
| Details | [docs/shorts.md](docs/shorts.md) | [docs/video.md](docs/video.md) | [docs/image.md](docs/image.md) | [docs/music.md](docs/music.md) |

## Screenshots

On a desktop, Status, Generate and Output sit side by side:

![The panel on a desktop, Video side](docs/screenshots/desktop-video.png)

![The panel on a desktop, Image side](docs/screenshots/desktop-image.png)

On a phone, one section shows at a time, and you swipe between them:

<p>
  <img src="docs/screenshots/mobile-video.png" alt="The panel on a phone, Video side" width="300">
  <img src="docs/screenshots/mobile-image.png" alt="The panel on a phone, Image side" width="300">
</p>

## Highlights

- **Your own ComfyUI workflows become forms.** The panel reads each workflow you save in ComfyUI, works out its model
  family from its files and nodes, and builds a form from its settings: sampler, resolution, LoRAs, model files. A new
  workflow needs no code.
- **One GPU queue that doesn't lose work.** Every run saves checkpoints, so a stopped or failed run continues where it
  left off. A hung, crashed or frozen ComfyUI is detected, restarted and the job retried.
- **An LLM writes the prompts.** Gemini, or a local Gemma or Qwen model running inside ComfyUI, turns a short brief into
  one prompt per image or shot, varied as you choose. Or your own prompt is used word for word.
- **Built for a phone.** Installable as an app over Tailscale's HTTPS, with push notifications that follow the queue
  even when the app is closed.
- **About a thousand tests**, run against a fake ComfyUI and Gemini, plus Node checks of the page's scripts and
  Playwright browser tests, on GitHub Actions.

## What it can do

### Generation

- **YouTube Shorts, start to finish.** Gemini picks a topic and writes the script, Gemini TTS narrates it, stock
  footage comes from Pexels or Pixabay, ComfyUI generates a lip-synced presenter, and ffmpeg edits it all together
  with transitions and silence removal. The finished Short can upload to YouTube by itself.
- **Films from an image.** An LLM looks at the image and writes a prompt for every shot. You can read and edit the shot
  list before rendering. ComfyUI renders each clip (LTX-2.3, MiniMax H3, Wan) and ffmpeg joins them.
- **Image sets.** Text to image, image to image, edit, inpaint, outpaint and "new picture from references", with
  Krea-2, Qwen-Image 2.1, MiniMax H3, Fibo or any other workflow you save in ComfyUI.
- **Songs.** A style and lyrics with [Verse] and [Chorus] parts become songs with vocals, with YuE2 or any music
  workflow that takes lyrics, played and downloaded in Output.
- **Inpainting editor.** Paint what to change, or click an object to select all of it (MobileSAM on the CPU), and give
  each colour its own prompt.
- **Visual wizard.** Pick a look card by card (style, theme, mood, light, framing, angle, lens, layout and camera
  motion), each card showing a sample picture made with your own model.
- **Comparisons.** Side-by-side sets that vary one thing on a fixed seed: a LoRA's strength across its range, every
  style LoRA, each model, text encoder or VAE file, every workflow, or each prompt-writing LLM.
- **Statistics.** What you kept, upscaled and deleted, by workflow, model, LoRA and prompt writer.

### Workflows and settings

- **Model families found by themselves.** Each workflow's family (Krea-2, Qwen-Image, FLUX, Wan, LTX and about 30
  more) is read from its model file, its nodes, or the type its text encoder loads as. Each family is a file in
  [core/models/](core/models/), or a line in its others.py.
- **Tags for when a guess is wrong.** Settings, Workflows shows which node each input was found on. Where one is wrong,
  put a tag in that node's title in ComfyUI: `gc:prompt`, `gc:negative`, `gc:image 2`, `gc:width`, `gc:height`,
  `gc:seconds`, `gc:frames`, `gc:fps`, `gc:audio`, `gc:text_to_video`, or `gc:keep` to leave a Load Image as saved.
  `gc:prompt.text` names the input as well.
- **Presets** save any combination of settings. Every workflow is a preset of its own too, with its model family's
  defaults on top. Each finished run remembers exactly what it was made with, so it can be opened again or continued.
- **LoRA stacks**, each LoRA with its own strength, and a suggested range from our own comparisons and the author's
  advice.

### Queue and reliability

- **One shared GPU queue** for all four sides. Reorder it, sort it by estimated time, pause it, or put a job at the
  top. Time estimates are learned from your own past runs.
- **Never pays twice.** A stopped or failed run continues where it left off and only redoes what you changed.
- **Crash recovery.** A hung or crashed ComfyUI is restarted and the job retried. So is one frozen mid-render (a GPU
  driver reset): five minutes with no progress and the GPU idle. Interrupted work comes back on hold after a restart.
- **API quota tracking.** When a provider says a model is used up for the day, every run moves to the next model until
  it resets.
- **GPU housekeeping.** Between jobs, ComfyUI unloads its models and frees VRAM for the next job or the local LLM.
  Optional low process priority, a RAM reserve, and shutting the PC down when the queue is empty.
- **Temperature and fans.** Past 78°C, the panel restarts MSI Afterburner once to recover fan control, and it can switch
  Afterburner profiles while a run generates (run `scripts/afterburner_profiles.ps1` once to allow it without a UAC
  prompt).

### The panel

- **Desktop and phone.** A responsive layout with swipe navigation, a pinch-to-zoom viewer, and instant feedback when
  you delete or move something. Reachable anywhere through Tailscale, with password sign-in.
- **Gallery** with collections, drag-to-arrange batches, downloads and generated titles.
- **Bin.** What you delete waits 3 days: put it back where it was, move it into a collection, or delete it for good.
- **Live status** over a compressed event stream: progress, ETA, and a log grouped by stage.
- **Notifications**, also with the app closed: a live one that stays while the queue runs (what's being made, how
  far, when the queue is done, with Pause and Resume), and each finished set with its last picture, each failure, the
  queue being done and ComfyUI restarting. Each device chooses its own.
- **Local chat** with the local LLMs, saved on the server so it's the same on every device.
- **16 themes**, saved for every device.

## Technologies

| Area | Used |
|---|---|
| Backend | Python 3.11+, Flask, Server-Sent Events with gzip streaming, pydantic |
| Frontend | Plain JavaScript, HTML and CSS, no build step |
| Generation | ComfyUI over its HTTP and WebSocket API, PyTorch on the ComfyUI side |
| Models | LTX-2.3, MiniMax H3, Wan, Krea-2, Qwen-Image 2.1, Fibo, YuE2; local LLMs Gemma 4 and Qwen3 running inside ComfyUI |
| Cloud AI | Google Gemini (`google-genai`) for scripts, prompts, titles and text to speech; Edge TTS |
| Media | FFmpeg (`ffmpeg-python`), Pillow, mutagen |
| Computer vision | MediaPipe (lip-sync checks), ONNX Runtime with MobileSAM (click-to-select), NumPy |
| External APIs | YouTube Data API (OAuth), Pexels, Pixabay, Web Push |
| System | psutil (processes and priority), Tailscale (remote access and HTTPS), PowerShell shortcuts |
| Testing | `unittest` with a fake ComfyUI and Gemini, Node page checks, Playwright with headless Chromium, GitHub Actions on Windows (Python 3.11 and 3.13), ruff |

## Setup

You need Python 3.11+, ffmpeg on the PATH, and ComfyUI with the models your workflows use.

```
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env`. `APP_PASSWORD` lets you reach the panel from a phone. `COMFYUI_LAUNCHER` lets the panel start ComfyUI.

For local LLMs and verified cleanup between jobs, install the ComfyUI integration with
`python scripts/install_comfy_cleanup.py` (or supply `--comfy-root`), then restart ComfyUI when it's idle.

For the Windows x64 / Python 3.13 baseline, pinned versions are in `constraints-windows-py313.txt`:

```
python -m pip install -r requirements.txt -c constraints-windows-py313.txt
python -m pip check
```

## Running it

```
powershell -ExecutionPolicy Bypass -File scripts/create_shortcut.ps1
```

That makes a **gen-center** shortcut, which starts the panel and opens it at http://localhost:8800. `/shorts`,
`/video` and `/image` open each side directly. **Shut down** in Settings stops it. Or run
`python webapp.py --host 0.0.0.0 --port 8800`. Add `-Startup` to the shortcut script to start the panel when you sign
in to Windows.

**From your phone, anywhere:** install [Tailscale](https://tailscale.com/download) on this PC and your phone and sign
in to the same account on both. Settings shows the address to open on your phone (`http://100.x.y.z:8800`).

**As an app on your phone:** in Tailscale's admin console, DNS page, turn on MagicDNS and HTTPS Certificates, then
restart the panel. It gets a certificate from Tailscale and also serves itself over HTTPS on the tailnet, at
`https://your-pc.your-tailnet.ts.net:8443` (Settings, Connection, App). Open that in Chrome on your phone and choose
**Install app**: the panel gets its own icon, opens full screen, and long-pressing the icon goes straight to a side.
`--https-port` changes the port, `--https-port 0` turns it off.

In the app, Settings, Alerts turns on notifications for that phone. They go through the phone browser's own push
service, encrypted for that phone alone, so the PC needs the internet to send them. `PUSH_CONTACT` in `.env` sets the
contact the push services are given (`mailto:` or a web address). On an iPhone they work once the panel is on the
home screen.

To use the same app at home with Tailscale off, give the PC a fixed address on your router and add a local DNS entry
from the tailnet name to that address. A certificate puts the PC's tailnet name in public certificate logs; Tailscale
says so when you turn HTTPS on.

Each side also runs on its own from the command line: `python -m pipelines.shorts.main --help`,
`python -m pipelines.video.main --help` and `python -m pipelines.image.main --help`.

## Layout

```
core/         shared by the pipelines: Gemini calls, API usage and quota, voice, saved workflows,
              and what every run's checkpoint (saved_run.py) and ETA (staged_eta.py) share
core/models/  everything known about each model, one family to a file: how a workflow of it is recognised,
              its limits, its guide, its LoRAs. others.py lists the families known only by name
pipelines/    shorts/, video/ and image/, each with its own command line, runs and ETA
panel/        the web app: server.py (the page, its queues' instances, startup), jobs.py (Job and JobQueue),
              comfyui.py (starting, freeing and following ComfyUI), page_status.py (the status and its
              stream), trash.py (the bin), one module per side,
              routes/ (a Blueprint per kind of request: queue, presets, settings, workflows, files,
              system), and the frontend in static/ (scripts, and css/ by area) and templates/
workflows/    the built-in workflows
docs/         each pipeline in detail
tests/        unittest suites with a fake ComfyUI and Gemini, page_check.cjs for the page's scripts
logs/         usage, errors, topics and timings; the panel's own log a file a day, kept a week
trash/        the bin: what was deleted, kept 3 days
models/       models the panel runs itself on the CPU (python scripts/get_models.py), and local LLMs
              unless LLM_MODELS_DIR in .env puts them elsewhere
runs/         saved progress, by pipeline
output/       shorts/ready, shorts/uploaded, shorts/bad, video and image
```

## Tests

The tests use a fake ComfyUI and Gemini on localhost, real ffmpeg, and a throwaway folder, so nothing costs anything.

```
python -m unittest discover -s tests -t .
```

Or run them from VS Code's Testing view, or with the **all-tests**, **relevant-panel-tests** and
**prompt-feature-tests** tasks. Browser checks need `requirements-dev.txt`, `python -m playwright install chromium`
and `GEN_CENTER_BROWSER_TESTS=1`.

## History

This joins two earlier projects, kept as archives: [auto-yt-shorts](https://github.com/jwlei/auto-yt-shorts) and
auto-comfyui.
