# VideoFactory Architecture

This document covers VideoFactory's internal execution guarantees, caching model, concurrency locks, and safety enforcement.

## 1. Execution State Machine & Crash Reconciliation

VideoFactory stores all run metadata in a local SQLite database (`state.sqlite`) configured with Write-Ahead Logging (`PRAGMA journal_mode=WAL`, `PRAGMA synchronous=FULL`) so crashes never corrupt state or orphan metered jobs.

```text
PENDING ─▶ SUBMIT_INTENT ─▶ SUBMITTED ─▶ RUNNING ─▶ DOWNLOADING ─▶ VERIFYING ─▶ DONE
   ▲            │                                                              │
   │            └─(network/timeout with charged="maybe")──▶ UNKNOWN_SUBMIT ────┘ (reconcile on resume)
   │
   └─(preflight/quota/policy failure with charged="no")──▶ RETRYABLE / QUOTA_BLOCKED / POLICY_BLOCKED (falls back)
```

- **Write-ahead `SUBMIT_INTENT`**: Recorded to disk *before* any external HTTP, browser, or CLI call leaves the machine.
- **Exact distinction between `"no"` and `"maybe"`**:
  - `charged="no"`: Local validation, expired login before submission, or pre-submit quota checks. The orchestrator refunds any reserved budget ledger entry and automatically falls back to the next provider in the chain.
  - `charged="maybe"`: Timeouts or ambiguous failures *after* transmission. Transitioned to `UNKNOWN_SUBMIT` and handed to `provider.reconcile(step, prev_ref)` on re-run instead of blindly resubmitting.

## 2. Deterministic Content-Addressed Caching

Every step computes a canonical `step_id` from normalized step fields (`name`, `type`, `prompt` after guardrail transforms, resolved input asset SHA256 hashes, parameters, and backend routing identity). When a re-run encounters a matching `DONE` step whose output files still exist on disk, VideoFactory marks the step `CACHED` and skips re-execution—even if downstream cuts change.

Assets ingested into `assets/sha256/<prefix>/<hash>.<ext>` are written atomically (`tempfile` + `os.replace`) and verified via Pillow (`image`), `%PDF` headers (`pdf`), or `ffprobe` (`video`/`audio`).

## 3. Single-Lane Concurrency & Budget Ledger

- **Lane Locks & `ProfileLock`**: Each browser-backed provider (`flow`, `chatgpt_web`, `gemini_web`) and local GPU queue (`comfyui`) is serialized via thread and filesystem locks (`FileLock` under `.locks/` / `profiles/`) so parallel runs never corrupt Chrome user-data directories.
- **Daily Budgets**: `daily_budgets` in a project manifest tracks per-backend UTC day attempts and metered credit reservations atomically in `budget_ledger`, rolling back reservations automatically on `charged="no"` failures.
- **Circuit Breakers**: Persistent `circuit_breakers` rows in `state.sqlite` halt unsafe sessions (such as `ChatGPTGuard` policy violations) until manually cleared via `vf breaker reset <backend>`.

## 4. `ChatGPTGuard` Isolation Architecture

`src/videofactory/browser_guard.py` enforces strict consumer CHAT-only isolation on `chatgpt_web`:

- Blocks all Service Workers (`service_workers="block"`) and filters every HTTP and WebSocket request (`context.route` + `context.route_web_socket`) by exact parsed hostname.
- Hard-blocks `/codex`, `/wham`, `/work`, `/g/` custom GPTs, `platform.openai.com`, redirect tampering, URL-encoded spoof attempts, and Work/Enterprise DOM badges.
- Zero OpenAI SDK imports are permitted (`test_chatgpt_provider_has_no_openai_sdk_imports_or_forbidden_tokens` enforces this in CI).
- Pins personal account UUIDs per isolated Chrome profile directory.

## 5. Native-Audio First Assembly Pipeline

`src/videofactory/providers/local_media.py` normalizes each generated video clip via FFmpeg (`1920x1080` or target resolution, constant frame rate, `yuv420p`, `48000 Hz` stereo AAC) while preserving native AI-synthesized speech, lip-sync, and SFX (`flow:omni-1.2`, `flow:veo-lite`, `gemini_web:video`, `comfyui:ltx-2.5`, `comfyui:minimax-h3`). If a clip lacks an audio stream, a silent `anullsrc` track is muxed before concatenation so audio alignment stays drift-free.

The legacy `edge-tts` path is permanently disabled at model registry, CLI, MCP, and test-suite levels.

## 6. Multi-Agent MCP & ComfyUI GUI Bridge

- **Shared Standalone Flow Image Helper (`src/videofactory/flow_image.py`)**: Both the `vf_flow_image` MCP tool and the `vf flow-image` CLI command delegate to `run_flow_image()`, enforcing 0-credit Flow image models only (`flow:nano-pro`, `flow:nano2`, `flow:nano2-lite`), `max_credits=0.0`, optional multi-reference i2i, `character_profile=True` 4-panel turnaround framing, `seed`-keyed SHA-256 caching (`seed=0` shares the default cache), and `allow_fallback=False` by default so Gemini app quota is untouched.
- **Zero-Dependency ComfyUI Custom Node (`comfyui_nodes/comfyui-videofactory-flow/`)**: Runs inside ComfyUI's Python environment using only stdlib + ComfyUI's bundled `torch`/`numpy`/`PIL`, invoking VideoFactory's isolated `.venv` CLI (`vf flow-image --json`) via subprocess with telemetry opt-out flags. Connected `IMAGE` tensors are deterministically hashed to `outputs/comfy_refs/` so downstream ComfyUI runs reuse VideoFactory's `assets/sha256/` cache.
- **Gemini Web Same-Session Recovery**: `src/videofactory/providers/gemini_web.py` detects transient `"try again"` responses and retries within the existing chat session before resetting or falling back, preserving 24-hour rolling web quotas.
- **Multi-Agent Sharing**: Antigravity, Claude Code (`CLAUDE.md` -> `@AGENTS.md`), and OpenAI Codex share one `VF_WORKSPACE` (`state.sqlite` WAL + `assets/sha256/` + `profiles/`). See [docs/MULTI_AGENT_AND_COMFYUI.md](MULTI_AGENT_AND_COMFYUI.md).

- **Background Runs (`src/videofactory/background.py`)**: `vf_run_start` records a row in the `runs` table of `state.sqlite` and launches `python -m videofactory.background`, which runs the same `Orchestrator.run()` as `vf run` and writes its progress through the `on_progress` callback. The process leaves the MCP server's process group (POSIX) or job object (Windows, through WMI), because MCP clients kill those on close. It holds its own lock file while it lives, so `vf_run_status` recognizes a killed run without trusting pids. The credit check (`credit_steps`) runs before the launch and again inside the process.

## 7. Offline Subtitle Engine

Three modules, layered so the pure part never touches FFmpeg:

- **`src/videofactory/subtitles.py`** (pure Python): the `Cue` model (`Default`, `Title` and `Top` styles), readers and writers for SRT, ASS and WebVTT, dialogue sheets (`parse_sheet` / `cues_to_sheet`), width-aware wrapping that counts CJK characters as two columns, reading-speed timing (`auto_time`, `parse_script`, `retime_cues`), and the delivery checks (`lint_cues`, `fix_cues`).
- **`src/videofactory/subtitle_burn.py`** (FFmpeg): burn-in through libass, preview frames, soft-track mux and extraction, and `ffprobe` helpers. Every cue file is rewritten through `subtitles.py` before FFmpeg sees it, so FFmpeg only ever reads clean UTF-8 generated by VideoFactory.
- **`src/videofactory/subtitle_cli.py`**: the `vf subtitle` commands, thin wrappers that add folders, output naming, `--format json|github` reports and backups for `fix --in-place`.

The `video.subtitle` manifest step (`Orchestrator._run_subtitle_step`) uses the same functions, runs on the built-in `local` backend in every routing mode, validates every parameter before FFmpeg starts (failing as `PRE_SUBMIT`, `charged="no"`), and returns the video plus a sidecar `.srt`, so it is cached like any other step.
