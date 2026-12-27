---
name: videofactory-production
description: >-
  End-to-end runbook for producing Cloud-First AI videos in VideoFactory,
  including Character Profile-Sheet-First authoring, safe execution/reconciliation,
  and browser/CLI troubleshooting. Use when planning, creating, debugging, or
  running a VideoFactory video project.
---

# VideoFactory Production Runbook

## Standard Workflow

1. **Preflight Health Check**:
   - Run `vf doctor` to verify `comfyui`, `flow`, `chatgpt_web`, `gemini_web`, and `notebooklm` readiness plus circuit-breaker states.
2. **Author `project.yaml`**:
   - Use `routing_mode: cloud_first` (set per-backend `daily_budgets`).
   - For any **moving human or animal character**, start from [examples/character_video_template.yaml](../../../examples/character_video_template.yaml) and follow VideoFactory's built-in default reference-sheet skill [../character-reference-sheet/SKILL.md](../character-reference-sheet/SKILL.md):
     - Add a `type: character.profile` step first (`aspect: "16:9"`, clean 4-panel turnaround prompt).
     - Set `has_character: true` on `video.generate` / `video.hero` steps and pass the profile sheet via `inputs.refs` (or a derived keyframe via `inputs.image`).
     - Explicitly state on both the character sheet and every `has_character: true` video step that the character/reference is **completely fictional** (`Original fictional AI-generated character, not depicting any real person, celebrity, or public figure` — auto-injected by `manifest.py`/`orchestrator.py`).
   - **NEVER use `edge-tts`** (`vf tts` or `gflow audio narrate --provider edge`): generate voice, dialogue, and soundscape natively inside video AI prompts (see § Native Video AI Audio & Voice Prompting below).
   - Omit `duration` on `flow` video steps unless required by a model whose UI cohort explicitly exposes it.
   - **Character Video Prompting Guardrails**:
     - For two-character conversations/salutes, add an explicit `STRICT EYELINE & BLOCKING` lock stating exact left/right facing directions (`A on left faces strictly RIGHT toward B; B on right faces strictly LEFT toward A — NEVER turn torso, head, or gaze toward the camera`).
     - Never use mount-implied verbs (e.g., `"spurring past"`, `"galloping off"`) for characters standing on foot — Veo/Omni can morph horse limbs onto them.
     - For precision physical action (e.g., archery, blade exchange), split into tight 3/4 medium-close single-beat shots instead of cramming two beats into one wide shot.
   - On `flow:omni-1.2`, prefer `inputs.refs` (`gflow video r2v`, including profile sheets + keyframe) over `inputs.image` (`gflow video i2v`), which has timed out at 600s without returning a signed URL.
3. **Preview Plan (0 spend)**:
   - Run `vf plan <project.yaml>`.
4. **Execute & Verify**:
   - **Inspect 0-credit images first**: run profile sheets and keyframes before metered video steps and visually verify text-free layout, identity consistency, and eyelines before spending video credits.
   - Run `vf run <project.yaml>`. Over MCP, use `vf_run_start` and follow it with `vf_run_status`; if it refuses because steps can spend credits, ask the user before passing `allow_credits=True`.
   - **Mandatory Clip & Subtitle QA**: for every newly generated video clip, run `ffprobe`, `ffmpeg -af volumedetect -f null -`, and visually inspect a **12-frame contact sheet** (`0.3s` to `duration - 0.2s` with timestamps) for eyeline, anatomy/morphing, and continuity. After burning subtitles, visually inspect representative subtitled frames.
   - **Preserve Versioned Archives**: when extending a film, write/copy to a new versioned file (e.g., `*_40cuts.mp4`) and leave all earlier `*_Ncuts.mp4` archives untouched.
   - Inspect `vf status --project <name>` and check remaining Flow credits via `gflow credits list`.

## Native Video AI Audio & Voice Prompting (No Edge TTS)

- **Cloud (`flow:omni-1.2`, `flow:veo-lite`, `gemini_web:video`)**:
  - `flow:omni-1.2` and `flow:veo-lite` generate **48 kHz stereo audio natively** inside `.mp4` outputs.
  - Embed spoken dialogue / voiceover + SFX directly in the video step `prompt`:
    - `Audio: <Speaker> (<voice tone, language>) says: "<spoken line>". Synchronized SFX and ambient soundscape...`
    - For multi-speaker scenes, use `Dialogue:\n<Name1> (<tone>): "..."\n<Name2> (<tone>): "..."`.
  - For recurring Flow Characters in `gflow character` / `gflow movie`, attach one of the 30 preset Gemini voices (`gflow character voices`) via `gflow character create --voice <Name>`.
- **Local (`comfyui:ltx-2.5`, `comfyui:minimax-h3`)**:
  - `comfyui:ltx-2.5`: joint audio-video generation (`ltx-2.5-audio-vae-bf16.safetensors` + `gemma4-12b-with-proj-ltx-2.5-*`) and IA2V/V2V lip-sync workflows.
  - `comfyui:minimax-h3` (`ref2va` / `fl2va`): joint audio-video using `(S1) speaks: "..."`, `(S2) replies: "..."`, `overall_soundscape: ...`, `non_diegetic_music: ...`.
- **Standalone Voice Fallback (ONLY if an external WAV/MP3 is explicitly required)**:
  - Use local ComfyUI neural voice workflows (`VibeVoice-ComfyUI`, `SoulX-Podcast-1.7B`, `tts_audio_suite` Qwen-TTS / OmniVoice). Never call `edge-tts` or `gflow audio narrate --provider edge`.
- **FFmpeg Assembly**:
  - Omit `inputs.voiceover` in `video.assemble` when video clips carry native AI speech so `assemble_video()` normalizes and preserves the 48 kHz native clip audio directly.

## Troubleshooting & Safety Playbook

- **`PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED` on character video (`flow:omni-1.2` / `flow:veo-lite`)**:
  - Always declare on BOTH the `character.profile` prompt and every `has_character: true` video prompt that the character/reference is an `"Original fictional AI-generated character (completely fictional, not depicting any real person, celebrity, or public figure)"` (`build_character_profile_prompt` and `build_character_video_prompt` prepend this automatically).
  - If Flow's pixel classifier still blocks a hyper-photorealistic close-up portrait despite explicit fictional framing, do NOT silently alter the user's style — inform the user and offer to refine distinctive traits, switch to stylized 3D/painterly CG, or run locally via ComfyUI (`comfyui:ltx-2.5` / `comfyui:minimax-h3`).
- **`vf login flow` closes immediately while Flow UI modal blocks `+ New project` (`UiSelectorDriftError` exit 23)**:
  - `gflow auth login` auto-closes as soon as it sees existing auth. Launch Chrome directly on the isolated Flow profile to dismiss one-time welcome dialogs manually, then close Chrome completely before re-running CLI commands:
    ```powershell
    & "C:\Program Files\Google\Chrome\Application\chrome.exe" --user-data-dir="%LOCALAPPDATA%\ffroliva\gflow-cli\profile_<your-profile>" "https://flow.google.com/"
    ```
- **Step stops in `UNKNOWN_SUBMIT`**:
  - Do NOT call `vf reset-step` blindly on metered steps (`flow`, `gemini_web:video`). First inspect `gflow credits list`, `gflow data sync --names`, and `gflow data list videos --limit 5`.
  - If a Flow `media_id` exists, attempt free recovery with `gflow download <media_id> --out outputs\flow --profile <profile> --json`. If recovered, copy it to `outputs\flow\<step_id>_<step_name>.mp4` and re-run `vf run <project.yaml>` so `Orchestrator.reconcile()` finishes it at 0 extra credits. Only consider resubmitting (or switching `i2v` → `r2v`) if Flow reports no signed media URL / `charged: "no"` and credits remain unchanged.
- **Output extension variance**:
  - `gflow` may write `.jpg` instead of `.png` based on server MIME type even when `--out-file ...png` is passed; rely on `FlowProvider` smart path resolution rather than assuming exact suffix.
- **Interrupted headless logins or tripped ChatGPT breaker**:
  - Run `vf breaker list` / `vf status`, inspect `outputs/chatgpt_web/chatgpt_network_audit.log` before calling `vf breaker reset chatgpt_web`.
