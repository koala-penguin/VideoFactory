# VideoFactory Workspace Rules

## 1. Character Profile-Sheet-First Rule (Humans & Animals)
- Whenever generating a video (`video.generate` or `video.hero`) depicting a **moving character (human or animal)**, ALWAYS generate a **character profile turnaround sheet** (`type: character.profile`) BEFORE generating motion clips.
- Standard layout (16:9 horizontal, pure white `#FFFFFF` studio background):
  1. Left panel: high-detail front close-up portrait (face, eyes, hair/fur, accessories)
  2. Center-left panel: full-body front view (neutral upright pose)
  3. Center-right panel: full-body 90-degree side profile view
  4. Right panel: full-body back view
- Mark character motion steps with `has_character: true` and pass the profile sheet via `inputs.refs: [step:<profile_step>]` (or via an upstream keyframe referencing it) so identity, proportions, and attire stay consistent across camera angles.
- **Built-in Default Reference-Sheet Skill**: Use `.agents/skills/character-reference-sheet/SKILL.md` (and `.agents/skills/character-reference-sheet/references/layout-and-motion.md`) as VideoFactory's built-in default workflow for generating entirely text-free multi-angle character reference sheets (supporting both compact 4-panel studio turnarounds and rich portrait + expression + full-body turnaround sheets on `chatgpt_web` / `flow:nano-pro`).
- **Explicit Fictional Character Declaration**: All generated characters and turnaround sheets are 100% fictional original creations. Explicitly state in both `character.profile` prompts and `has_character: true` video prompts (`r2v`/`i2v`/`t2v`) that the subject is an `"Original fictional AI-generated character (completely fictional, not depicting any real person, celebrity, or public figure)"` (`build_character_profile_prompt` and `build_character_video_prompt` inject this automatically). If a cloud likeness pixel filter (`PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED`) still blocks a photorealistic close-up despite explicit fictional framing, consult the user before altering art style or routing to local ComfyUI (`LTX-2.5` / `MiniMax-H3`).
- See [PRODUCTION_RULES.md](PRODUCTION_RULES.md), [examples/character_video_template.yaml](examples/character_video_template.yaml), and [docs/MULTI_AGENT_AND_COMFYUI.md](docs/MULTI_AGENT_AND_COMFYUI.md) (for standalone `vf_flow_image` / `vf flow-image` 0-credit sheets and the 5 ComfyUI GUI workflows under `workflows/`).

## 2. No Edge-TTS / Native Video AI Audio-First Rule
- **NEVER use `edge-tts`** (`edge_tts` Python package, `vf tts`, `gflow audio narrate --provider edge` or default provider, `gflow_narrate` with `edge`). `edge-tts` is permanently banned in VideoFactory.
- **Native Video AI Audio-First**: Always generate speech, dialogue, narration, lip-sync, and synchronized SFX natively inside video AI models:
  - **Cloud**: Google Flow (`flow:omni-1.2`, `flow:veo-lite`) & Gemini Web (`gemini_web:video`) using explicit dialogue/voice directions (`<Speaker> (<tone, language>) says: "..."` + `Audio:` soundscape) and Flow Character preset Gemini voices (`gflow character voices`, `gflow character create --voice <Name>`). Preserve the 48 kHz native clip audio in `assemble_video`.
  - **Local ComfyUI**: `comfyui:ltx-2.5` (joint audio-video via `ltx-2.5-audio-vae`) and `comfyui:minimax-h3` (`ref2va`/`fl2va` using `(S1) speaks: "..."`, `overall_soundscape:`, `non_diegetic_music:`).
  - **Standalone Voice Fallback**: Only when an external voiceover track is explicitly required, use local ComfyUI neural voice models (`VibeVoice-ComfyUI`, `SoulX-Podcast-1.7B`, `tts_audio_suite` Qwen-TTS/OmniVoice) — never `edge-tts`.

## 3. Cloud-First Routing & ComfyUI Gap-Filler Policy
- Default `routing_mode` is `cloud_first`: try Google Flow (`flow`) first, then automatically fall back across cloud web providers (`chatgpt_web`, `gemini_web`, `notebooklm`) before falling back to local `comfyui`.
- Keep ComfyUI as local backup/gap-filler and primary for surgical tasks (`image.upscale`, `image.mask`, `video.interpolate`).
- Retiring Flow models (`omni-flash`, `veo-fast`, `veo-quality`) remain blocked by default.

## 4. Environment, Privacy & Safety Guardrails
- **Strict Venv Isolation**: NEVER install packages into global/system Python. Always use project-isolated venvs (`.venv`, `.venv-nlm`, `.venv-gemini-pro`). Pass `--retries 0` on `pip` if a local index configuration includes unreachable registries.
- **Telemetry Off**: Keep telemetry and background update checks disabled across `gflow`, `notebooklm-mcp-cli`/`fastmcp`, `gemini-pro-mcp`, and `videofactory` (`GFLOW_CLI_TELEMETRY=0`, `GFLOW_CLI_UPDATE_CHECK=0`, `DO_NOT_TRACK=1`, `FASTMCP_TELEMETRY_MODE=off`, `FASTMCP_CHECK_FOR_UPDATES=off`).
- **ChatGPT CHAT-Only**: `chatgpt_web` must stay strictly on personal `https://chatgpt.com/` CHAT mode (`ChatGPTGuard`); NEVER use Work/Enterprise workspaces, `/codex`, `/wham`, or paid OpenAI API SDK calls.
- **PowerShell 5.1**: On Windows PowerShell 5.1, chain dependent commands with `; if ($LASTEXITCODE -eq 0) { ... }` instead of `&&`.
