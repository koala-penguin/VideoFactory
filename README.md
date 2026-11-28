# VideoFactory

**Frugal, multi-backend AI video production. Cloud-first, local-fallback, credit-safe.**

VideoFactory turns a declarative YAML pipeline into a finished 1080p video with consistent characters, native 48 kHz dialogue/SFX, music, and post-production assembly. It routes every step to the best free or web-quota provider first and falls back automatically to local ComfyUI, while tracking every submission in a crash-safe SQLite ledger so a timeout or crash never double-charges you.

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![Version](https://img.shields.io/badge/version-v0.1.0-orange)
![Telemetry: Zero](https://img.shields.io/badge/telemetry-zero-brightgreen)

**One pipeline, three interfaces:** the `vf` CLI, a unified MCP server (`vf mcp`), and a local FastAPI dashboard (`vf studio`).

---

## Quick Install

**Prerequisites**

- **Python 3.11+**
- **FFmpeg / FFprobe** on `PATH`
- **Google Chrome** (for browser-based web-quota logins)
- *Optional:* local **ComfyUI** running at `http://127.0.0.1:8188`

### macOS / Linux (bash)

```bash
git clone https://github.com/koala-penguin/VideoFactory.git
cd VideoFactory
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
cp .env.example .env
vf doctor
```

### Windows (PowerShell)

```powershell
git clone https://github.com/koala-penguin/VideoFactory.git
cd VideoFactory
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
Copy-Item .env.example .env
vf doctor
```

### Optional Provider Setup

VideoFactory uses isolated per-tool virtual environments or built-in Playwright sessions so third-party packages never pollute your core environment:

| Provider | Setup | Sign-in Command |
|---|---|---|
| **Google Flow** *(images, video + native audio)* | `pip install gflow-cli` *(or in its own venv via `VF_GFLOW_EXE`)* | `vf login flow` |
| **NotebookLM** *(scripts, Audio/Video Overviews, slides)* | `python -m venv .venv-nlm && .venv-nlm/bin/pip install notebooklm-mcp-cli` *(or `.venv-nlm\Scripts\pip.exe` on Windows; auto-detected)* | `vf login notebooklm` |
| **Gemini Web** *(images, Veo daily quota, music)* | Built-in Playwright CDP (no extra package) | `vf login gemini` |
| **ChatGPT Web** *(images, personal CHAT-only account)* | Built-in Playwright + `ChatGPTGuard` (no extra package) | `vf login chatgpt` |
| **ComfyUI** *(local GPU backup & surgical ops)* | Start ComfyUI on `http://127.0.0.1:8188` | Auto-detected by `vf doctor` |

**MCP Clients** (Claude Desktop, Cursor, Antigravity, etc.):

```json
{
  "mcpServers": {
    "videofactory": { "command": "vf", "args": ["mcp"] }
  }
}
```

---

## Quickstart (30 Seconds)

```bash
vf doctor                                         # Check FFmpeg, Chrome, sessions, and ComfyUI
vf plan examples/character_video_template.yaml    # Dry-run: routing chain, cache hits, credit estimate
vf run  examples/character_video_template.yaml    # Execute with WAL checkpointing & auto-fallback
vf studio                                         # Local UI at http://127.0.0.1:8765 (prints X-VF-Token)
```

Useful operational commands:

- `vf status --project <name>` — inspect per-step states, cached asset hashes, and daily budget usage
- `vf reset-step <step_id>` — manually re-queue a failed or blocked step
- `vf comfy models` — list installed local ComfyUI checkpoints, LoRAs, and workflows
- `vf mcp` — start the stdio MCP server

---

## Architecture & Routing

### Cloud-First Routing (with Automatic Fallback)

Default routing (`routing_mode: cloud_first`; toggleable to `local_first`) prioritizes free/web-quota cloud providers and falls through cleanly on quota exhaustion, policy blocks, or circuit-breaker trips while keeping surgical operations local:

| Task / Capability | Default Routing Chain (left → right) |
|---|---|
| **Images & character sheets** | `flow:nano2` / `flow:nano-pro` *(0 video credits)* → `chatgpt_web:image` *(CHAT-only)* → `gemini_web:image` → ComfyUI (`Flux2-Klein`, `Qwen-Image`, `HiDream`) |
| **Video + native 48 kHz audio** | `flow:omni-1.2` *(≤15s, ≤7 ref images, native dialogue/SFX)* → `flow:veo-lite` → `gemini_web:video` *(Veo daily web quota)* → ComfyUI (`LTX-2.5`, `MiniMax-H3`) |
| **Music** | `gemini_web:music` → ComfyUI (`ACE-Step 1.5`, `Stable Audio 3`) |
| **Research & docs** | `notebooklm` (`nlm`) for scripts, Audio/Video Overviews, slide decks, and infographics |
| **Surgical local ops** | ComfyUI (`4x-UltraSharp` upscale, `Qwen-Image` mask/edit, `LTX-2.5` interpolation, `VibeVoice` / `SoulX-Podcast` voice fallback) + `ffmpeg`/`ffprobe` 48 kHz assembly |

**No `edge-tts`.** Speech, dialogue, lip-sync, and synchronized SFX belong natively inside video AI prompts, with local neural voices as standalone fallback only.

### Production Guardrails

| Guardrail | Behavior |
|---|---|
| **Character Profile-Sheet-First** | `type: character.profile` + built-in `.agents/skills/character-reference-sheet/` skill generate text-free multi-angle character sheets before any character motion cut for consistent identity. |
| **Credit-Safe Execution** | SQLite WAL (`state.sqlite`) + content-addressed `step_id` caching + write-ahead `SUBMIT_INTENT` & `UNKNOWN_SUBMIT` reconciliation ensure crashes never double-charge metered backends. |
| **Budgets & Circuit Breakers** | Per-backend daily attempt/credit limits (`daily_budgets`) and persistent circuit breakers (`vf breaker reset <backend>`). |
| **`ChatGPTGuard`** | Enforces personal `https://chatgpt.com/` CHAT mode only; blocks Work/Enterprise workspaces, `/codex`, `/wham`, and paid OpenAI API SDK calls. |
| **Zero Telemetry** | Enforces `GFLOW_CLI_TELEMETRY=0`, `GFLOW_CLI_UPDATE_CHECK=0`, `DO_NOT_TRACK=1`, and `FASTMCP_TELEMETRY_MODE=off`. |
| **Local Studio Auth** | `vf studio` binds strictly to `127.0.0.1` and protects mutating API routes with a per-run `X-VF-Token`. |

---

## Open-Source Community Roadmap

Community PRs are warmly welcome! Items tagged **`help wanted`** are great entry points — see [CONTRIBUTING.md](CONTRIBUTING.md).

### 1. Free & Web-Quota Video Generation Platforms `help wanted`

Every backend plugs cleanly into the `Provider` protocol (`src/videofactory/providers/base.py`) and routing table (`src/videofactory/config/models.yaml`):

- [ ] **Kling AI Web** *(free daily credits & image-to-video motion control)*
- [ ] **Hailuo / MiniMax Web** *(free web tier + native audio support)*
- [ ] **Pika** *(web free credits & Pikaffects)*
- [ ] **Runway** *(free tier / Gen-4 Turbo)*
- [ ] **Luma Dream Machine** *(free monthly tier & keyframe interpolation)*
- [ ] **PixVerse & Vidu** *(fast character-consistent web quotas)*
- [ ] **Wan 2.2 / Wan 2.6 Web & Qwen Video** *(Alibaba Tongyi Wanxiang web quota)*
- [ ] **HunyuanVideo / SkyReels** *(open-weight web demo & API wrappers)*
- [ ] **Seedance / Jimeng** *(ByteDance web quota video)*
- [ ] **Grok Imagine / Meta AI** *(free consumer web video quotas)*

### 2. Open-Weight Local ComfyUI Workflows `help wanted`

- [ ] Ready-to-drop workflow JSON templates for **Wan 2.2**, **HunyuanVideo**, **LTX-2.5**, and **MiniMax-H3**
- [ ] Auto-VRAM tiering to select quantization, resolution, and offload strategy automatically (`8 GB` / `12 GB` / `16 GB` / `24 GB+`)

### 3. Post-Production & Multi-Language Subtitles

- [ ] Built-in `vf subtitle` CLI/step type for multi-language `.srt` / `.ass` subtitle styling, location cards, and FFmpeg hard-burn `help wanted`
- [ ] Beat-synced cut transitions driven by music tempo / energy
- [ ] Scene keyframe contact-sheet & storyboard preview generator (`vf preview`)

### 4. Plugin Architecture & Developer Experience

- [ ] Entry-point provider plugin SDK (`videofactory.providers` discovery) so external packages can register custom video backends without core edits `help wanted`
- [ ] Cross-platform Playwright login helpers & headless verification harness
- [ ] Interactive Studio UI timeline editor, cost tracker, and live clip player (`vf studio`)

---

## Security & Privacy

VideoFactory keeps all sessions, credentials, and personal media strictly local. The following paths are **gitignored and must never be committed**:

| Path | Contents |
|---|---|
| `profiles/` | Browser cookies & isolated Playwright session folders |
| `state.sqlite*` | Local SQLite WAL execution state, remote job IDs, and budgets |
| `.env`, `.env.*` | Local environment overrides and optional keys *(only `.env.example` is tracked)* |
| `.locks/`, `tmp/` | Runtime lane locks and temporary scratch files |
| `projects/`, `outputs/`, `assets/` | Your personal film projects, character portraits, rendered clips, and SHA256 asset store |

- Zero telemetry or background update checks are permitted in core dependencies.
- Web-quota automations execute strictly within your own logged-in browser session and remain subject to each platform's Terms of Service.
- **Disclaimer:** VideoFactory is an independent open-source project and is not affiliated with, endorsed by, or sponsored by Google, OpenAI, ComfyUI, or any third-party media platform listed in the roadmap.

---

## Contributing & License

Contributions of new free/web-quota providers, ComfyUI workflows, tests, and documentation are welcome — start with [CONTRIBUTING.md](CONTRIBUTING.md).

Released under the **[MIT License](LICENSE)**.
