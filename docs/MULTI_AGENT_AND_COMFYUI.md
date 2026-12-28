# Multi-Agent Setup & ComfyUI GUI Bridge Guide

This guide explains how to share a single VideoFactory workspace (`state.sqlite`, `assets/sha256/`, and isolated browser `profiles/`) safely across **Antigravity**, **Claude Code**, and **OpenAI Codex**, and how to use VideoFactory's **0-credit Google Flow image & character-sheet generator** directly inside **ComfyUI** GUI workflows.

> Replace `<VF_WORKSPACE>`, `<HOME>`, and `<COMFYUI_DIR>` with the paths on your machine.

---

## 1. Shared Workspace Architecture

Every agent connects to the same VideoFactory installation via `VF_WORKSPACE=<VF_WORKSPACE>`:

```text
<VF_WORKSPACE>/
├── state.sqlite          # SQLite WAL ledger shared by all agents
├── assets/sha256/        # Content-addressed cache (zero duplicate credits)
├── profiles/             # Isolated Chrome profiles (never run two web jobs concurrently)
├── .venv/                # Isolated Python environment (vf CLI + MCP server)
├── .agents/skills/       # Built-in skills (videofactory-production, character-reference-sheet)
├── AGENTS.md             # Workspace production rules (Antigravity & Codex auto-load)
└── CLAUDE.md             # Bridge file (@AGENTS.md) for Claude Code
```

### Environment Variables (Telemetry Off)

Set these in every MCP server configuration and terminal session:

| Variable | Value | Purpose |
|---|---|---|
| `VF_WORKSPACE` | `<VF_WORKSPACE>` | Shared VideoFactory workspace root |
| `GFLOW_CLI_TELEMETRY` | `0` | Disable `gflow-cli` telemetry |
| `GFLOW_CLI_UPDATE_CHECK` | `0` | Disable background update checks |
| `DO_NOT_TRACK` | `1` | Standard telemetry opt-out |
| `FASTMCP_TELEMETRY_MODE` | `off` | Disable FastMCP telemetry |
| `FASTMCP_CHECK_FOR_UPDATES` | `off` | Disable FastMCP update checks |

---

## 2. Connecting AI Agents (`vf mcp`)

### 2.1 Antigravity
Register `videofactory` globally in `<HOME>/.gemini/config/mcp_config.json`:

```json
{
  "mcpServers": {
    "videofactory": {
      "command": "<VF_WORKSPACE>/.venv/Scripts/vf.exe",
      "args": ["mcp"],
      "env": {
        "VF_WORKSPACE": "<VF_WORKSPACE>",
        "GFLOW_CLI_TELEMETRY": "0",
        "GFLOW_CLI_UPDATE_CHECK": "0",
        "DO_NOT_TRACK": "1",
        "FASTMCP_TELEMETRY_MODE": "off",
        "FASTMCP_CHECK_FOR_UPDATES": "off"
      },
      "timeoutSeconds": 300
    }
  }
}
```
*(On macOS/Linux, use `<VF_WORKSPACE>/.venv/bin/vf`.)*

To use VideoFactory skills from other folders, copy `.agents/skills/videofactory-production` and `.agents/skills/character-reference-sheet` into `<HOME>/.gemini/config/skills/`.

### 2.2 Claude Code
Register `videofactory` at user scope and copy the two skills into `<HOME>/.claude/skills/`:

```bash
claude mcp add --scope user videofactory \
  -e VF_WORKSPACE="<VF_WORKSPACE>" \
  -e GFLOW_CLI_TELEMETRY=0 \
  -e GFLOW_CLI_UPDATE_CHECK=0 \
  -e DO_NOT_TRACK=1 \
  -e FASTMCP_TELEMETRY_MODE=off \
  -e FASTMCP_CHECK_FOR_UPDATES=off \
  -- "<VF_WORKSPACE>/.venv/bin/vf" mcp
```
*(On Windows PowerShell 5.1, use backtick `` ` `` line continuations and `<VF_WORKSPACE>\.venv\Scripts\vf.exe`.)*

`CLAUDE.md` in the repository root contains `@AGENTS.md`, so opening Claude Code inside `<VF_WORKSPACE>` automatically loads all production rules.

### 2.3 OpenAI Codex
Add to `<HOME>/.codex/config.toml` and copy `.agents/skills/*` into `<HOME>/.codex/skills/`:

```toml
[mcp_servers.videofactory]
command = '<VF_WORKSPACE>/.venv/Scripts/vf.exe'
args = ["mcp"]
tool_timeout_sec = 600

[mcp_servers.videofactory.env]
VF_WORKSPACE = '<VF_WORKSPACE>'
GFLOW_CLI_TELEMETRY = "0"
GFLOW_CLI_UPDATE_CHECK = "0"
DO_NOT_TRACK = "1"
FASTMCP_TELEMETRY_MODE = "off"
FASTMCP_CHECK_FOR_UPDATES = "off"
```

Verify with `codex mcp list` (`videofactory` should show `enabled`). Codex automatically reads `AGENTS.md` when launched inside `<VF_WORKSPACE>`.

---

## 3. MCP Tool Reference (`videofactory`)

| Tool | Purpose | Notes |
|---|---|---|
| `vf_doctor` | Environment, login & dependency diagnostics | Fast, 0 credits |
| `vf_comfy_status` | Local ComfyUI availability & VRAM stats | Fast, 0 credits |
| `vf_plan` | Preview routing, cache hits, and estimated credits | Fast, 0 credits |
| `vf_run` | Execute a `project.yaml` manifest | Answers when the whole run is over; for 5–15 min runs use `vf_run_start` to avoid MCP timeouts |
| `vf_run_start` | Start a `project.yaml` manifest in the background and get its `run_id` right away | Keeps running when the MCP client closes; needs `allow_credits=True` when a step can spend credits |
| `vf_run_status` | Progress of a background run: finished/total steps, current step, error, output files | Fast, 0 credits; without `run_id`, lists the 10 newest runs |
| `vf_status` | Inspect step states, budgets, and circuit breakers | Fast, 0 credits |
| `vf_flow_image` | Generate a standalone **0-credit Google Flow image or 4-panel character sheet** (`character_profile=True`, multi-ref i2i, `seed` cache control) | Separate pool from Gemini app quota; `allow_fallback=False` by default |
| `vf_muse_image` | Generate an image or 4-panel character sheet via Meta Muse Web (`muse.ai`) | 0 credits; `allow_fallback=False` by default |
| `vf_comfy_image` | Generate an image or 4-panel character sheet on local ComfyUI (Qwen-Image 2.1 Turbo) | 0 credits, uses the local GPU heavily |
| `vf_chatgpt_image` | Generate an image via ChatGPT Web (CHAT-only `ChatGPTGuard`) | 0 API billing |
| `vf_gemini_web` | Generate image, Veo video, or music via `gemini.google.com` | Shares Gemini Web daily quota |
| `vf_assemble` | Normalize & stitch clips + audio into 1080p 48 kHz MP4 | Local FFmpeg |
| `vf_circuit_breaker_status` | View persistent safety circuit breakers | Reset via `vf breaker reset <backend>` |

### Background Runs
`vf_run_start` checks the manifest, launches the run as its own process and returns a `run_id`; `vf_run_status` follows it (`STARTING`, `RUNNING`, `DONE` or `FAILED`).

- **Credits need a yes every time**: if a step that isn't cached could use a `metered` model, including as a fallback, the start is refused and names the step and its models. The agent asks you, then starts again with `allow_credits=True`. The permission covers that run only, and `daily_budgets` limits still apply on top.
- **One run per project**: starting a project that is already running (in the background or in a terminal) is refused.
- **After a crash or restart**: the run shows as `FAILED`. Start the manifest again to resume; finished steps are cached.
- Each run's log is `outputs/runs/<run_id>.log`. There is no cancel yet.

### Concurrency & Recovery Rules
- **Browser Profile Locks**: Do not run web-backed steps (`flow`, `gemini_web`, `chatgpt_web`) from two agents at the exact same time; Chrome profiles only allow one active process per profile.
- **`UNKNOWN_SUBMIT` Recovery**: Never blindly run `vf reset-step` on an `UNKNOWN_SUBMIT` video step. Re-run `vf run <manifest>` first so VideoFactory reconciles completed remote assets without double-charging credits.

---

## 4. ComfyUI Custom Node & Non-API GUI Workflow Pack

VideoFactory ships a zero-dependency ComfyUI custom node and 5 ready-to-drop GUI workflows that automatically chain **Flow 0-credit character sheets** into local **MiniMax-H3** and **LTX-2.5** video+audio generation.

### 4.1 Installation
1. Copy the custom node folder into ComfyUI:
   - Source: `comfyui_nodes/comfyui-videofactory-flow/`
   - Destination: `<COMFYUI_DIR>/custom_nodes/comfyui-videofactory-flow/`
2. Copy the 5 GUI workflows into ComfyUI:
   - Source: `workflows/*.json`
   - Destination: `<COMFYUI_DIR>/user/default/workflows/`
3. Set the `VF_WORKSPACE=<VF_WORKSPACE>` environment variable before starting ComfyUI (or enter `<VF_WORKSPACE>` directly in the `workspace_root` widget of the `VideoFactory Flow Image (0 Credits)` node).
4. Restart ComfyUI once to load `VideoFactoryFlowImage`. No extra Python packages need to be installed into ComfyUI's venv.

### 4.2 Included GUI Workflows

Each workflow contains a **Guide `MarkdownNote`** and a **`Prompt Examples & Signature Film Tone Guide`** note with copy-paste indoor/outdoor cinematic prompts:

| Workflow File | Local Video Model | Steps / Resolution | Pipeline |
|---|---|---|---|
| `VideoFactory_Flow_RefSheet_to_MiniMax_H3_8Step.json` | MiniMax-H3 Tiny 17B FL2VA + 8-Step Turbo LoRA v1.2 | `8 steps`, `1280×704`, `192f` (~8s @ 24fps) | Flow Ref Sheet -> Flow Keyframe -> MiniMax-H3 FL2VA + Stereo Audio |
| `VideoFactory_Flow_RefSheet_to_MiniMax_H3_FL2VA_4Step.json` | MiniMax-H3 Tiny 17B FL2VA + 4-Step Turbo LoRA v1.3 | `4 steps`, `1280×704`, `192f` (~8s @ 24fps) | ~2× faster FL2VA + Stereo Audio |
| `VideoFactory_Flow_RefSheet_to_MiniMax_H3_Ref2VA_8Step.json` | MiniMax-H3 Tiny 17B Ref2VA + 8-Step Turbo LoRA v1.1 | `8 steps`, `1280×704`, `192f` (~8s @ 24fps) | Multi-ref: `<Picture 1>` Sheet + `<Picture 2>` Scene -> Ref2VA + Audio |
| `VideoFactory_Flow_RefSheet_to_MiniMax_H3_Singularity_Ref2VA.json` | MiniMax-H3 Singularity v1.3 Ref2VA + Acc-8Step LoRA | `8 steps` (or bypass LoRA for `20 steps`) | Multi-ref Singularity v1.3 Ref2VA + Audio |
| `VideoFactory_Flow_RefSheet_to_LTX25_I2V_2Stage.json` | LTX-2.5 22B Distilled INT8 + x2 Spatial Latent Upscaler | Pass 1 `640×352` (`8 steps`) -> Pass 2 `1280×704` (`3 steps`), `193f` | Flow Ref Sheet -> Flow Keyframe -> LTX-2.5 2-Stage I2V + Native Audio |

### 4.3 Cache & Multi-Cut Tips
- Keep Stage 1's `seed = 0` (`fixed`) when generating Cut 02, Cut 03, etc. for the same character: VideoFactory hits `assets/sha256/` immediately without calling Flow again.
- Increment `seed` (`1`, `2`, ...) on Stage 1 or Stage 2 whenever you want a fresh Flow variation with the same prompt.
