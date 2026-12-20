# VideoFactory

**Frugal, multi-backend AI video production. Cloud-first, local-fallback, credit-safe.**

**No reference images, no editing timeline, no GPU required.** Just describe your story in plain text (or ask your AI agent via MCP) and get a finished 1080p MP4 with consistent characters and native 48 kHz speech/SFX.

[![CI](https://github.com/koala-penguin/VideoFactory/actions/workflows/ci.yml/badge.svg)](https://github.com/koala-penguin/VideoFactory/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://github.com/koala-penguin/VideoFactory/blob/main/LICENSE)
![Status: Alpha v0.1.0](https://img.shields.io/badge/status-alpha%20v0.1.0-orange)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![Telemetry: Zero](https://img.shields.io/badge/telemetry-zero-brightgreen)

- **Crash mid-render?** Resume cleanly without double-charging credits.
- **Hit a quota or policy block?** Automatically falls back across cloud providers and down to local ComfyUI.
- **Zero reference images to prepare.** Just describe your characters in text — VideoFactory automatically generates internal consistency sheets behind the scenes so faces and outfits stay locked across every cut.

**One pipeline, three interfaces:** `vf` CLI · `vf mcp` (MCP server) · `vf studio` (local FastAPI UI).

---

## Visual Showcase

![Three Kingdoms Lianhuanji 1080p Film Showcase](https://github.com/koala-penguin/VideoFactory/raw/main/docs/media/lianhuanji_showcase.jpg)

> **Three Kingdoms: The Chain Stratagem (*Lianhuanji*)** · **Text prompt only (0 uploaded images)** · 11 cuts · **`88.49s`** · **`1920×1080` H.264 30fps** · **`48 kHz` native Mandarin dialogue/SFX + subtitles** · **`264` Flow credits total** · **[▶ Download full 1080p demo MP4](https://github.com/koala-penguin/VideoFactory/releases/download/v0.1.0/lianhuanji_demo_1080p_kr_sub.mp4)**

<details>
<summary>More Showcase: Eclipse Zero (Sci-Fi Single-Hero Teaser · 24.15s)</summary>

![Eclipse Zero 1080p Sci-Fi Teaser Showcase](https://github.com/koala-penguin/VideoFactory/raw/main/docs/media/eclipse_zero_showcase.jpg)

> **Text prompt only (0 uploaded images)** · 3 cuts · **`24.15s`** · **`1920×1080` H.264 30fps** · **`48 kHz` native English dialogue/SFX** · **`72` Flow credits total** · **[▶ Download 1080p demo MP4](https://github.com/koala-penguin/VideoFactory/releases/download/v0.1.0/eclipse_zero_demo_1080p.mp4)** · **[All `v0.1.0` Release assets](https://github.com/koala-penguin/VideoFactory/releases/tag/v0.1.0)**

</details>

### How Easy Is It?

- **Just ask your AI agent (MCP):** Connect `vf mcp` to Claude, Codex, Cursor, or Antigravity and say *"Make a 3-cut cinematic video about a courier in neon rain"* — it writes the text manifest and renders the finished MP4 automatically.
- **Or run one command:** `vf run examples/character_video_template.yaml` — plain text in, finished 1080p MP4 out. VideoFactory automatically handles internal character sheets (`0` video credits), multi-cut rendering, provider fallback, and 48 kHz FFmpeg assembly.

<details>
<summary>Peek under the hood: the 20-line text-only YAML (no images to upload)</summary>

```yaml
name: character_video_template
routing_mode: cloud_first

steps:
  - name: hero_profile_sheet        # Auto-generated from text by VideoFactory (0 video credits)
    type: character.profile
    backend: auto
    prompt: "Original fictional character: young warrior maiden in emerald silk gown"
    params: { aspect: "16:9" }

  - name: hero_action_clip          # Animates character automatically with native voice/SFX
    type: video.generate
    has_character: true
    inputs: { refs: [step:hero_profile_sheet] }
    prompt: >
      Smooth 3/4 orbit as silk sleeves ripple in twilight.
      Audio: Calm voice says: "Every detail moves in unbroken grace."
    params: { aspect: "16:9", max_credits: 25 }

  - name: final_mp4                 # Automatic 1080p 48 kHz FFmpeg assembly
    type: video.assemble
    inputs: { clips: [step:hero_action_clip] }
    params: { width: 1920, height: 1080, fps: 30 }
```

</details>

---

## How It Works

```mermaid
flowchart LR
    Y["YAML Manifest"] --> P["Planner & SHA256 Cache"]
    P --> R{"Cloud-First Router"}
    R -->|"1st"| C1["Flow / Web Quotas"]
    R -->|"Fallback on Quota/Policy"| C2["Gemini Web / ChatGPT CHAT"]
    R -->|"Final Fallback / Surgical"| C3["Local ComfyUI"]
    C1 & C2 & C3 --> L["SQLite WAL Ledger"]
    L --> F["FFmpeg 48 kHz Assembly"]
    F --> M["final.mp4"]
```

VideoFactory caches every completed asset by input hash (`CACHED` on re-runs), logs intent before submitting metered work, and separates technical internals into [docs/ARCHITECTURE.md](https://github.com/koala-penguin/VideoFactory/blob/main/docs/ARCHITECTURE.md).

---

## Quick Install

**Prerequisites:** Python **3.11+**, **FFmpeg / FFprobe** on `PATH`, **Google Chrome** *(for web-quota sessions)*, optional local **ComfyUI** (`http://127.0.0.1:8188`).

### macOS / Linux (`bash`)

```bash
git clone https://github.com/koala-penguin/VideoFactory.git
cd VideoFactory
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
cp .env.example .env
```

### Windows (`PowerShell`)

```powershell
git clone https://github.com/koala-penguin/VideoFactory.git
cd VideoFactory
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
Copy-Item .env.example .env
```

<details>
<summary>Optional: Isolated provider tools &amp; MCP client config</summary>

| Provider | Extra Setup | Session Sign-in |
|---|---|---|
| **Google Flow** | `pip install "gflow-cli>=0.114.0"` *(or separate venv via `VF_GFLOW_EXE`)* | `vf login flow` |
| **NotebookLM** | `python -m venv .venv-nlm` + `pip install notebooklm-mcp-cli` *(auto-detected)* | `vf login notebooklm` |
| **Gemini Web / ChatGPT Web** | Built-in Playwright CDP (no extra package) | `vf login gemini` / `vf login chatgpt` |
| **ComfyUI** | Start local ComfyUI on `:8188` | Auto-detected by `vf doctor` |

MCP client snippet (`Claude Code`, `OpenAI Codex`, `Cursor`, `Antigravity` — see [docs/MULTI_AGENT_AND_COMFYUI.md](https://github.com/koala-penguin/VideoFactory/blob/main/docs/MULTI_AGENT_AND_COMFYUI.md) for full setup and all 10 MCP tools including `vf_flow_image`):

```json
{
  "mcpServers": {
    "videofactory": { "command": "vf", "args": ["mcp"] }
  }
}
```

</details>

---

## 2-Minute Quickstart

### Offline Dry-Run (Zero Accounts Needed)

Check your local environment and preview exact routing + estimated credits with **no logins**:

```bash
vf doctor                                               # add --json for scripts and CI
vf plan examples/character_video_template.yaml
vf plan --json examples/character_video_template.yaml   # machine-readable plan for scripts and CI
vf validate examples/*.yaml                             # check manifests in CI, writes nothing
vf models --type video.generate                         # routing order for one step type
```

Every command is listed in the [CLI reference](https://github.com/koala-penguin/VideoFactory/blob/main/docs/CLI.md). For autocompletion while you write a manifest, point your editor at [`docs/manifest.schema.json`](https://github.com/koala-penguin/VideoFactory/blob/main/docs/manifest.schema.json) (or run `vf schema` to include your plugins), e.g. with `# yaml-language-server: $schema=<path>` as the first line.

Example `vf plan` output:

```text
               Plan: character_video_template (routing_mode=cloud_first)
┌────────────┬──────────┬─────────┬───────────────┬──────────────────────────────┬────────┐
│ Step       │ ID       │ Backend │ Model         │ Fallbacks                    │ Status │
├────────────┼──────────┼─────────┼───────────────┼──────────────────────────────┼────────┤
│ hero_pro…  │ 7f0b717… │ flow    │ flow:nano-pro │ flow:nano2, chatgpt_web:ima… │ RUN    │
│ hero_act…  │ 232d638… │ flow    │ flow:omni-1.2 │ flow:veo-lite, gemini_web:v… │ PROVI… │
│ final_mp4  │ e997a0e… │ local   │ local:ffmpeg… │ -                            │ PROVI… │
└────────────┴──────────┴─────────┴───────────────┴──────────────────────────────┴────────┘
```

### Render a Real MP4 Offline (Zero Logins, Zero Credits)

Prove the whole pipeline works before connecting any account. [`examples/hello_offline.yaml`](https://github.com/koala-penguin/VideoFactory/blob/main/examples/hello_offline.yaml) renders an 8-second 720p MP4 with 48 kHz stereo audio using only FFmpeg and Pillow: a text-free gradient title card, SMPTE color bars and a moving test pattern, each with a sine tone, stitched by the same `video.assemble` step that finishes real films.

```bash
vf --workspace ./local/hello plan examples/hello_offline.yaml
vf --workspace ./local/hello run examples/hello_offline.yaml   # ~5s; re-runs are instant cache hits
```

Installed from a wheel (no repo checkout), `vf --workspace ./local/hello demo` renders the same MP4, and `vf demo --save-manifest hello.yaml` gives you the manifest to edit.

It exercises the planner, the SQLite ledger, the SHA-256 asset cache and FFmpeg assembly, and never opens a browser, calls a cloud provider or needs a GPU. The built-in `image.synthetic` (`local:pillow-synth`) and `video.synthetic` (`local:ffmpeg-synth`) steps also make handy placeholders while you block out a real project.

### Add Subtitles in Any Language (Offline)

```bash
vf subtitle build film.txt --lang ko --format ass          # script (or a .csv sheet) -> timed film.ko.ass
vf subtitle check film.ko.ass                              # overlaps, reading speed, line width
vf subtitle burn final.mp4 film.ko.ass --out final.ko.mp4 --font "Malgun Gothic"
vf subtitle mux final.mp4 film.ko.srt film.en.srt          # or selectable tracks, no re-encode
```

Width-aware wrapping and reading-speed timing for Korean, Japanese, Chinese and Latin scripts, `@title` location titles, SRT/ASS/WebVTT conversion, FFmpeg hard-burn that keeps the native audio, dual-language and soft-track output, a spreadsheet round trip for translators (`vf subtitle sheet`), and `check`/`fix` for delivery and CI. Try it offline with `vf --workspace ./local/subs run examples/hello_subtitles.yaml`. See [docs/SUBTITLES.md](https://github.com/koala-penguin/VideoFactory/blob/main/docs/SUBTITLES.md) and the step-by-step [delivery checklist](https://github.com/koala-penguin/VideoFactory/blob/main/docs/SUBTITLE_DELIVERY.md).

### Render a Video (Requires 1+ Configured Backend)

```bash
vf login flow                                  # Sign in once via isolated Chrome profile
vf flow-image --prompt "..." --character-profile --json  # 0-credit 4-panel sheet via Flow
vf run examples/character_video_template.yaml  # Cached & crash-resumable execution
vf studio                                      # Local web dashboard (http://127.0.0.1:8765)
```

---

## Providers, Connection Method & Account Risk

Transparency matters when automating consumer AI tools:

| Provider | Capabilities | Mechanism | Quota / Cost Model | Account / ToS Risk | Status |
|---|---|---|---|---|---|
| **Google Flow** | Images, `character.profile`, video + 48 kHz audio | Isolated `gflow` CLI | Subscription credits (`0` for images) | Consumer session automation; stay within your own quota | ✅ Implemented |
| **Gemini Web** | Images, Veo video, music | Isolated Chrome CDP (`gemini.google.com`) | Web daily quota | Consumer UI automation; daily rate limits apply | ✅ Implemented |
| **ChatGPT Web** | Images, `character.profile` | Playwright + `ChatGPTGuard` | Personal ChatGPT quota | Consumer UI automation; `ChatGPTGuard` blocks Work/Enterprise, `/codex`, and API billing | ✅ Implemented |
| **NotebookLM** | Research scripts, Audio/Video Overviews, slides | Isolated `nlm` CLI | Consumer NotebookLM quota | Standard CLI wrapper against your account | ✅ Implemented |
| **ComfyUI** | Local image, video + audio, upscaling, masking, TTS fallback | Local HTTP API (`:8188`) | Free local GPU | Zero cloud account risk | ✅ Implemented |
| **Kling / Hailuo / Wan / Pika / Luma / Runway** | Additional free-tier & API video backends | Official APIs / Web | Per-provider free tier or credits | Official API preferred; user-session web opt-in | 🗺️ Roadmap |

> **Why `ChatGPTGuard` exists:** It protects users from accidentally running automation against Work/Enterprise workspaces or billing endpoints by hard-blocking non-personal URLs, Service Workers, and OpenAI SDK calls.

---

## Local ComfyUI Hardware Guide

**No GPU is required** to use VideoFactory in default `routing_mode: cloud_first` — FFmpeg handles final assembly on any CPU. If you want local ComfyUI fallback (`local_first` or offline generation):

| Task | Example Models | Recommended VRAM |
|---|---|---|
| Image upscale & masking | `4x-UltraSharp`, `Qwen-Image` | `8 GB+` |
| Image generation (`fp8`) | `Flux2-Klein-9B`, `HiDream-O1` | `12 GB+` |
| Joint audio-video | `LTX-2.5`, `MiniMax-H3` | `12–24 GB+` |
| Music & neural voice fallback | `ACE-Step 1.5`, `Stable Audio 3`, `VibeVoice` | `8–12 GB+` |

### ComfyUI Custom Node & Ready-to-Drop GUI Workflows

VideoFactory includes a zero-dependency ComfyUI custom node ([`comfyui_nodes/comfyui-videofactory-flow/`](https://github.com/koala-penguin/VideoFactory/tree/main/comfyui_nodes/comfyui-videofactory-flow)) and **5 non-API ComfyUI GUI workflows** under [`workflows/`](https://github.com/koala-penguin/VideoFactory/tree/main/workflows) that automatically chain **0-credit Google Flow character sheets + keyframes** into local **MiniMax-H3** (FL2VA 8-Step / 4-Step Turbo, Ref2VA 8-Step, Singularity v1.3 Ref2VA) and **LTX-2.5 22B Distilled 2-Stage** video+audio generation—complete with embedded copy-paste cinema prompt guides. See [docs/MULTI_AGENT_AND_COMFYUI.md](https://github.com/koala-penguin/VideoFactory/blob/main/docs/MULTI_AGENT_AND_COMFYUI.md).

---

## Add a Provider in ~15 Minutes & Community Roadmap

Contributions are super welcome! Implementing a new free-tier API, open-weight wrapper, or web provider takes one class and two config entries (see [CONTRIBUTING.md](https://github.com/koala-penguin/VideoFactory/blob/main/CONTRIBUTING.md) and [`help wanted` issues](https://github.com/koala-penguin/VideoFactory/labels/help%20wanted)):

```python
# src/videofactory/providers/my_provider.py
from pathlib import Path
from videofactory.providers.base import AccountStatus, JobStatus, RemoteRef, StepSpec

class MyVideoProvider:
    name = "my_provider"

    def preflight(self) -> AccountStatus: ...
    def submit(self, step: StepSpec) -> RemoteRef: ...
    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None: ...
    def poll(self, ref: RemoteRef) -> JobStatus: ...
    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]: ...
```

Then register models in [`src/videofactory/config/models.yaml`](https://github.com/koala-penguin/VideoFactory/blob/main/src/videofactory/config/models.yaml), add mock + fallback tests under `tests/`, and run `pytest -v` (zero live accounts required).

Or ship it as a separate package: a `videofactory.providers` entry point plus a `vf_models` declaration adds the backend and its models without touching this repo. See [docs/PLUGINS.md](https://github.com/koala-penguin/VideoFactory/blob/main/docs/PLUGINS.md) and the runnable [`examples/plugins/vf-example-plugin/`](https://github.com/koala-penguin/VideoFactory/tree/main/examples/plugins/vf-example-plugin).

### Open-Source Roadmap

- [ ] **Official Free-Tier & Web Video Providers `help wanted`**: Kling AI, Hailuo / MiniMax, Pika, Runway, Luma Dream Machine, PixVerse, Vidu, Wan 2.2 / 2.6, HunyuanVideo / SkyReels, Fal/Replicate open-weight adapters
- [x] **No-Login Offline Demo (`examples/hello_offline.yaml`)**: Shipped end-to-end FFmpeg + synthetic media run (`image.synthetic` / `video.synthetic` local steps) with zero browser logins, covered by CI
- [x] **ComfyUI Open-Weight Workflow Pack (MiniMax-H3 & LTX-2.5)**: Shipped 5 non-API GUI workflows under [`workflows/`](https://github.com/koala-penguin/VideoFactory/tree/main/workflows) + `comfyui-videofactory-flow` custom node *(Wan 2.2 / HunyuanVideo & auto VRAM tiering still `help wanted`)*
- [x] **Multi-Language Subtitle Engine (`vf subtitle`)**: Shipped `vf subtitle build` / `convert` / `burn` with CJK-aware `.srt`/`.ass` timing, `@title` location titles, and FFmpeg/libass hard-burn; see [docs/SUBTITLES.md](https://github.com/koala-penguin/VideoFactory/blob/main/docs/SUBTITLES.md)
- [ ] **Provider Plugin SDK `help wanted`**: Entry-point plugin discovery (`videofactory.providers`), `vf_models` routing, `vf plugins new` and [docs/PLUGINS.md](https://github.com/koala-penguin/VideoFactory/blob/main/docs/PLUGINS.md) are in; PyPI distribution (`pipx install videofactory`) waits on the first release (see [docs/RELEASING.md](https://github.com/koala-penguin/VideoFactory/blob/main/docs/RELEASING.md))

---

## Security, Privacy & License

- **Local-only sensitive paths** (all excluded by [`.gitignore`](https://github.com/koala-penguin/VideoFactory/blob/main/.gitignore)): `/profiles/`, `/state.sqlite*`, `/.env`, `/.locks/`, `/projects/`, `/outputs/`, `/assets/`, `/local/`, `/tmp/`.
- **Zero telemetry**: Enforces telemetry opt-out across all bundled tools (`GFLOW_CLI_TELEMETRY=0`, `DO_NOT_TRACK=1`, `FASTMCP_TELEMETRY_MODE=off`). Report security issues privately via the GitHub Security tab ([SECURITY.md](https://github.com/koala-penguin/VideoFactory/blob/main/SECURITY.md)).
- **Non-affiliation disclaimer**: VideoFactory is an independent open-source project and is not affiliated with, endorsed by, or sponsored by Google, OpenAI, ComfyUI, or any third-party media platform listed above. Users remain responsible for complying with each provider's Terms of Service.

Released under the **[MIT License](https://github.com/koala-penguin/VideoFactory/blob/main/LICENSE)** · See [CHANGELOG.md](https://github.com/koala-penguin/VideoFactory/blob/main/CHANGELOG.md), [docs/ARCHITECTURE.md](https://github.com/koala-penguin/VideoFactory/blob/main/docs/ARCHITECTURE.md), and [docs/MULTI_AGENT_AND_COMFYUI.md](https://github.com/koala-penguin/VideoFactory/blob/main/docs/MULTI_AGENT_AND_COMFYUI.md) · Contributions governed by [CONTRIBUTING.md](https://github.com/koala-penguin/VideoFactory/blob/main/CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](https://github.com/koala-penguin/VideoFactory/blob/main/CODE_OF_CONDUCT.md).
