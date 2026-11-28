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
