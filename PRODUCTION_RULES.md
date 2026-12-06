# VideoFactory Production Rules

## Rule 1: Character Profile-Sheet-First (Humans & Animals)

Whenever a video (`video.generate` or `video.hero`) depicts a **moving character — human or animal**:

1. **Generate the Character Profile Sheet First (`type: character.profile`)**:
   - Render a clean 16:9 horizontal **4-panel studio turnaround sheet** on a pure white background (`#FFFFFF`) before generating motion shots:
     1. **Left**: High-detail front close-up portrait (face, eyes, hair/fur markings, accessories)
     2. **Center-Left**: Full-body front view (neutral upright pose)
     3. **Center-Right**: Full-body side profile view (90-degree silhouette & proportions)
     4. **Right**: Full-body back view (hair/fur/tail/back outfit details)
   - `character.profile` automatically structures short character descriptions into this 4-panel turnaround prompt and defaults to `16:9` (routes Cloud-First via `flow:nano-pro` -> `flow:nano2` -> `chatgpt_web:image` -> `gemini_web:image` -> ComfyUI). For standalone 0-credit generation (outside a full `project.yaml` or inside ComfyUI), use `vf_flow_image` (`character_profile=True`), `vf flow-image --character-profile`, or the `VideoFactory Flow Image (0 Credits)` ComfyUI node (`workflows/`).
   - For rich multi-angle portrait + expression + turnaround sheets (especially on `chatgpt_web`), follow VideoFactory's built-in default skill at [.agents/skills/character-reference-sheet/SKILL.md](.agents/skills/character-reference-sheet/SKILL.md) and [.agents/skills/character-reference-sheet/references/layout-and-motion.md](.agents/skills/character-reference-sheet/references/layout-and-motion.md) (strictly text-free, full head-to-boot visibility).

2. **Pass the Profile Sheet as Reference (`inputs.refs` or derived keyframe)**:
   - Either pass the turnaround sheet directly to the video step via `inputs.refs: [step:<profile_step>]` (triggers Flow `video r2v` / multi-ref upload), **or** pass it into a scene keyframe step (`image.generate` / `image.edit`) whose output feeds `inputs.image` on the video step.
   - Mark character video steps with `has_character: true`; `VideoFactory` enforces the rule at manifest validation, `vf plan`, and `vf run` time so character motion shots never run without consistent front/side/back identity grounding.

3. **Explicit Fictional Identity Declaration**:
   - Every generated character sheet and reference image is an original fictional creation. Explicitly state in both `character.profile` and `has_character: true` video prompts that the subject is an `"Original fictional AI-generated character (completely fictional, not depicting any real person, celebrity, or public figure)"` (injected automatically by `build_character_profile_prompt` and `build_character_video_prompt`).
   - If a cloud server-side pixel classifier (`PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED`) still rejects a photorealistic close-up face despite explicit fictional framing, ask the user before switching art style or routing locally to ComfyUI (`comfyui:ltx-2.5` / `comfyui:minimax-h3`).

See [character_video_template.yaml](examples/character_video_template.yaml) for a complete runnable manifest.

---

## Rule 2: Native Video AI Audio-First (`edge-tts` Permanently Banned)

**`edge-tts` is strictly forbidden** across VideoFactory (`edge_tts`, `vf tts`, and `gflow audio narrate --provider edge` / default must NEVER be used). Modern Cloud and Local Video AI models natively synthesize high-fidelity 48 kHz voice, dialogue, lip-sync, SFX, and ambience inside the generated clip itself:

1. **Cloud Video AI (`flow:omni-1.2`, `flow:veo-lite`, `gemini_web:video`)**:
   - Embed speech and sound directly in each video step's prompt:
     - **Voiceover / Single line**:
       ```text
       Audio: Calm, graceful female Korean narrator voice says: "달빛이 흐르는 고요한 누각 위, 비취빛 옷자락이 밤바람을 탑니다."
       Synchronized soft footsteps on wooden boards, fluttering silk sleeves, and gentle night breeze.
       ```
     - **Multi-speaker dialogue**:
       ```text
       Dialogue:
       Elena (warm, clear voice): "We only get one chance before the mist clears."
       Marcus (low, steady voice): "Then stay close to the lantern line."
       ```
   - For recurring Flow Character entities (`gflow character` / `gflow movie`), bind one of the **30 preset Gemini voices** (`gflow character voices`) via `gflow character create --voice <Name>` (e.g., `Aoede`, `Charon`, `Kore`, `Sulafat`).
   - Do **not** attach a separate synthetic TTS track over video clips unless the project explicitly requires external narration; `assemble_video` preserves each clip's 48 kHz stereo audio stream seamlessly.

2. **Local Video AI in ComfyUI (`comfyui:ltx-2.5`, `comfyui:minimax-h3`)**:
   - **`comfyui:ltx-2.5`**: Native joint audio-video generation (`ltx-2.5-22b-*` + `ltx-2.5-audio-vae-bf16.safetensors` + `gemma4-12b-with-proj-ltx-2.5-*`), plus IA2V / V2V lip-sync workflows under `<COMFYUI_DIR>/user/default/workflows/`.
   - **`comfyui:minimax-h3`**: Singularity `ref2va` / `fl2va` joint audio-video generation (`minimax_h3_audio_vae_fp32.safetensors`). Use stable speaker IDs `(S1) speaks: "..."`, `(S2) replies: "..."`, `overall_soundscape: ...`, and `non_diegetic_music: ...` as documented in `MiniMax_H3_Singularity_Prompt_Writing_Specification_Enhanced_EN.md`.

3. **Explicit Standalone Voice Track Fallback (When an external audio file is explicitly needed)**:
   - Route `audio.tts` ONLY to local ComfyUI neural voice models installed in ComfyUI (`comfyui:vibevoice` via `VibeVoice-ComfyUI`, `comfyui:soulx-podcast` via `SoulX-Podcast-1.7B`, or `Qwen-TTS` / `OmniVoice-TTS` via `tts_audio_suite`). Never call `gflow audio narrate` with `edge`.
