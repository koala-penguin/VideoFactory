# Changelog

All notable changes to **VideoFactory** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Background runs over MCP (`vf_run_start`, `vf_run_status`)**: long renders no longer hit MCP timeouts. `vf_run_start` validates the manifest, launches the run as its own process and returns a `run_id`; `vf_run_status` shows finished and total steps, the current step, the error and output files (new `runs` table in `state.sqlite`). The run goes on when the MCP client closes, a second start of the same project is refused by the run lock, and a killed run is reported as `FAILED`. A run with a step that can spend credits, also through a fallback model, starts only with `allow_credits=True`, asked for on every run. The MCP tool table now lists all 14 tools. `vf_run` is unchanged. 21 tests.
- **`vf validate` names unknown params of built-in local steps**: a `video.subtitle`, `video.assemble`, `video.synthetic` or `image.synthetic` step with a param it never reads (`rewarp: true`, `colour: red`) is reported with the closest known name, instead of being ignored at run time; provider steps pass params through and aren't checked. Tests run each local step with a recording params dict, so the known-param lists can't fall behind the code. 8 tests.
- **`vf validate` checks `video.subtitle` param values**: wrong types and shapes (`fix: maybe`, `mode: hard`, `crf: '18'`, `font_size: 0`, a soft step without `lang` or with an unknown language) are listed for every step at once, before anything runs. The step and `vf validate` share one check (new `subtitle_param_problems` in `subtitle_params.py`), so their messages match, and the step now stops on them before reading any subtitle file. 16 tests.
- **`vf subtitle diff OLD NEW`**: shows which cues an editor's or translator's pass changed (text, timing, both, added or removed), lining cues up by their text so an inserted or deleted cue doesn't make the rest look changed; formats can differ (`.srt` against `.ass`, or a dialogue sheet), `--tolerance` sets how far a time may move and still count as the same, `--json` prints the changes, and it exits 1 when anything changed. New `diff_cues`. 6 tests.
- **`video.subtitle` `params.rewrap`**: `rewrap: true` (default 42 columns / 2 lines) or `{max_width, max_lines}` re-breaks lines that are too wide in each language with `rewrap_cues`, as `vf subtitle convert --rewrap` does, before `params.fix` and `params.lint` run, helping avoid width failures in a lint-checked step (cues too long to fit, dialogue cues and spaced-tag cues stay unchanged, as in `convert --rewrap`). Bad values fail before FFmpeg as `PRE_SUBMIT`. 7 tests.
- **Re-wrap subtitle lines (`vf subtitle convert --rewrap`)**: cues wider than `--max-width` (default 42 columns, CJK characters count 2) or longer than `--max-lines` (default 2) get their lines joined and re-broken at the most balanced point (new `rewrap_cues`), so files that `vf subtitle check` flags for width can be fixed without retyping; Japanese and Chinese lines join without a space, Korean keeps its spaces, and italics spanning lines survive. Cues that already fit keep their own line breaks, and dialogue cues, cues with spaced tags (`<font color=...>`) and cues too long to fit are left alone, the last named on stderr. Works on folders too. 10 tests.
- **`vf subtitle convert` uses the project's subtitle limits**: `--rewrap` takes `max-width` and `max-lines`, and `--lint` checks every limit, from `[tool.videofactory.subtitle-check]` in the nearest `pyproject.toml` (or `--config FILE`); `--max-width`, `--max-lines` and `--max-cps` on the command line still win, `0` in the table (check turned off) leaves `--rewrap` at its default, `max-width = 1` is rejected with `--rewrap`, CLI argument checks run before reading the config, and `--config` without `--rewrap` or `--lint` is refused. 7 tests.
- **Project-wide subtitle limits**: `vf subtitle check` reads `[tool.videofactory.subtitle-check]` from the nearest `pyproject.toml` (or `--config FILE`), so CI and every machine use the same `max-cps`, `max-width`, `max-lines`, `min-duration`, `min-gap` and `fps`; options on the command line still win, and unknown keys or bad values (including NaN, infinity and an `fps` above 240, as for `--fps`) are named. `docs/CLI.md` shows such examples in help text as code blocks. 1 test.
- **Closed captions to subtitles (`vf subtitle convert --strip-sdh`)**: removes sound descriptions in brackets (`[door slams]`, `(LAUGHS)`, `（笑）`), speaker labels in capitals at the start of a line (`JOHN:`) and music-only lines, keeping spoken text, lyrics and dialogue dashes; cues left with no words are dropped (new `strip_sdh`). Labels are matched only in capitals, so `Dr. Kim:` or `10:30` stay. Italic sound notes (`<i>[sighs]</i>`) leave no empty tags or blank cues behind, and a label alone on its line (`JOHN:`) goes too (review fix). 18 tests.
- **Frame-boundary check (`vf subtitle check --fps 24`)**: flags any start or end more than a millisecond off a frame at the given rate (also `fps` in `params.lint`), the check that pairs with `convert --snap-fps`; verified on 16,000 snapped cues across 23.976 to 60 fps. Off by default. 1 test.
- **Frame-accurate timing (`vf subtitle convert --snap-fps`)**: moves every start and end to the nearest frame at 24, 25, 23.976 or any rate up to 240 (new `snap_cues`), keeping at least one frame per cue, for delivery specs that want subtitle changes on frame boundaries. Run `check` after, since two cues inside one frame can end up touching. 1 test.
- **Minimum gap between cues**: `vf subtitle check --min-gap 0.083` (and `min_gap` in `params.lint`) flags cues that start too soon after the previous one ends, as delivery specs ask for (often 2 frames); `vf subtitle fix --min-gap` and `params.fix: {min_gap: ...}` trim them. Off by default, so existing checks are unchanged. Reading speed is compared after rounding, so a 0.05 s single-letter cue no longer reads as 20.0000001 columns/s. 2 tests.
- **`vf subtitle convert --plain`**: drops `<i>`/`<font>` tags, `{\...}` overrides and title/top positions (new `plain_cues`) for platforms that show tags as text or reject positioned SRT. 1 test.
- **`vf subtitle check --video FOLDER`**: matches each subtitle file to the video whose name it starts with (`ep1.ko.srt` -> `ep1.mp4`, never `ep10.mp4`), measures each video once, and reports files with no matching video. 1 test.
- **Folder `sync` and `retime`**: `vf subtitle sync FOLDER --at ... --out-dir DIR` and `retime FOLDER --out-dir DIR` apply the same fix to every subtitle file under a folder (e.g. all languages of one film), keeping names and subfolders; legacy `.ssa` files are written back as `.ass` here and in `fix --out-dir`. 1 test.
- **Subtitle delivery checklist (`docs/SUBTITLE_DELIVERY.md`)**: one start-to-finish path (time, check/fix, translate in a spreadsheet, check against the picture, burn/merge/mux/WebVTT, CI), linked from the README; `tests/test_subtitle_delivery.py` walks through it with the real CLI so the page keeps working. 2 tests.
- **`vf subtitle fix` on folders**: `fix FOLDER --in-place` fixes every `.srt`/`.vtt` under a folder (each with its own `.bak`, `.ass` skipped), and `fix FOLDER --out-dir DIR` writes fixed copies keeping names and subfolders; changes are prefixed with the file they belong to. 1 test.
- **Folder conversion and translation checks**: `vf subtitle convert FOLDER --to vtt [--out-dir DIR]` converts every subtitle file under a folder (keeping subfolders, skipping files already in that format), and `--to` also names the format for a single file; `vf subtitle check SHEET --column translation` checks whether a translation reads in the original timing. 2 tests.
- **`vf subtitle stats` for folders, README refresh**: `stats` takes folders like `check` and adds a total line (a `total` entry in JSON) for more than one file; the README's subtitle section now shows `check`, `mux`, sheets and the offline example. 1 test.
- **`vf subtitle fix --in-place` and folder checks**: `fix --in-place` overwrites an `.srt`/`.vtt` and keeps `<file>.bak` (writes nothing when no cue changes; `.ass` is refused so its own styles survive); `vf subtitle check FOLDER` checks every `.srt`/`.ass`/`.vtt` under it; `docs/SUBTITLES.md` has a ready-to-copy GitHub Actions workflow that annotates pull requests. 2 tests.
- **`video.subtitle` `params.fix` and line-precise annotations**: `fix: true` (or `{gap, min_duration, max_cps}`) runs `fix_cues` on each language before lint and burn; `vf subtitle check --format github|json` now names the cue's line (timing line in .srt/.vtt, `Dialogue:` line in .ass), only when the file's cue lines match the parsed cues one to one. 5 tests.
- **`vf subtitle fix` and machine-readable checks**: `fix_cues` / `vf subtitle fix` trims cues that run into the next one and holds flash or too-fast cues longer where there's room, never moving a start time, and prints each change plus whatever `check` would still report. `vf subtitle check --format json` prints one report (file, cue, start, message) and `--format github` prints GitHub Actions error annotations. 4 tests.
- **Translation columns in dialogue sheets**: `vf subtitle sheet --translate` adds an empty `translation` column and `--with FILE` fills it from a second language (the cue that overlaps each row longest) for side-by-side review; `vf subtitle build --column translation` and the step's `params.sheet_column` / `sheet_column_top` build from any column, so one sheet can feed both languages of a dual or soft-track step. Every `vf subtitle` command now reads `.csv`/`.tsv` sheets (`read_subtitles`), so `vf subtitle check film.csv` lints a sheet before building; `mux` keeps a sheet's location titles as ASS in MKV. 6 tests.
- **Translator round trip (`vf subtitle sheet`)**: exports an `.srt`/`.ass`/`.vtt` as a CSV/TSV dialogue sheet (`start`, `hold`, `kind`, `text`; UTF-8 with BOM for Excel) that `vf subtitle build` turns back into the same cues, so a translator can work in a spreadsheet and keep the timing. Text that a spreadsheet would run as a formula gets a leading `'`, which the sheet reader removes. 3 tests.
- **Dual-language lint names the language**: with `inputs.subtitles_top`/`params.script_top`, `params.lint` checks each language on its own and labels problems with `params.lang`/`lang_top` (or bottom/top), so cue numbers match that language's script. 2 tests.
- **Dialogue sheets and literal `#`/`@` lines**: `vf subtitle build` and the `video.subtitle` step (`inputs.subtitles`) read a `.csv`/`.tsv` sheet with a `text` column and optional `start`, `hold` and `kind` (`line`/`title`) columns, ignoring the rest (e.g. `speaker`, `notes`), so writers can keep dialogue in a spreadsheet; errors name the sheet row. Scripts can show a line that starts with `#` or `@` by writing `\#` / `\@`. A missing subtitle file in a step now fails before FFmpeg as `PRE_SUBMIT`. 15 tests.
- **Soft dual-language example (`examples/hello_soft_subtitles.yaml`)**: Korean and English subtitles as selectable MKV tracks, FFmpeg only (no libass); validated in CI with the other examples and run end to end in tests.
- **No-Login Offline Demo (`examples/hello_offline.yaml`)**:
  - Renders an 8-second 1280x720 MP4 with 48 kHz stereo audio end to end using only FFmpeg and Pillow: no browser logins, no cloud credits, no GPU and no network. Run it with `vf --workspace ./local/hello run examples/hello_offline.yaml`.
  - New built-in local step types `image.synthetic` (`local:pillow-synth`, text-free gradient cards) and `video.synthetic` (`local:ffmpeg-synth`, allowlisted lavfi test patterns with an optional sine tone), registered in both `cloud_first_routing` and `local_first_routing`. All parameters are validated before they reach FFmpeg and fail as `PRE_SUBMIT` with `charged="no"`.
  - Tests in `tests/test_hello_offline_demo.py` run the demo through the orchestrator (with a provider factory that fails if any provider is touched), confirm the second run is a cache hit, and run it through the `vf run` CLI.
- **Standalone 0-Credit Google Flow Image Tool (`vf_flow_image` MCP & `vf flow-image` CLI)**:
  - Shared `run_flow_image()` helper in `src/videofactory/flow_image.py` supporting `flow:nano-pro`, `flow:nano2`, and `flow:nano2-lite` (t2i and multi-reference i2i), `character_profile=True` 4-panel turnaround framing, `seed` cache control (`seed=0` shares the default SHA-256 cache), optional `out_file` copy, and strict `allow_fallback=False` / `max_credits=0.0` defaults so Gemini app quota and paid Flow video credits are never touched.
  - Unit tests in `tests/test_mcp_flow_image.py` and `tests/test_comfy_flow_node.py`.
- **Zero-Dependency ComfyUI Custom Node (`comfyui_nodes/comfyui-videofactory-flow`)**:
  - Exposes `VideoFactory Flow Image (0 Credits)` (`VideoFactoryFlowImage`) inside ComfyUI GUI without installing extra packages into ComfyUI's Python environment. Invokes VideoFactory's isolated `.venv` CLI (`vf flow-image`) with telemetry disabled, deterministically hashes connected ComfyUI `IMAGE` reference tensors, and reuses VideoFactory's SHA-256 asset cache.
- **Non-API ComfyUI GUI Workflow Pack (`workflows/`)**:
  - 5 ready-to-drop ComfyUI GUI workflows chaining **Stage 1 (Flow 0-credit 4-panel Character Sheet)** -> **Stage 2 (Flow 0-credit Opening Keyframe / Scene Ref)** -> **Stage 3 (Local ComfyUI Video + Native Stereo Audio)**, each with an embedded copy-paste cinema prompt & film-tone guide (`MarkdownNote`):
    - `VideoFactory_Flow_RefSheet_to_MiniMax_H3_8Step.json` (MiniMax-H3 FL2VA 8-Step Turbo)
    - `VideoFactory_Flow_RefSheet_to_MiniMax_H3_FL2VA_4Step.json` (MiniMax-H3 FL2VA 4-Step Turbo v1.3)
    - `VideoFactory_Flow_RefSheet_to_MiniMax_H3_Ref2VA_8Step.json` (MiniMax-H3 Tiny 17B Ref2VA 8-Step Turbo)
    - `VideoFactory_Flow_RefSheet_to_MiniMax_H3_Singularity_Ref2VA.json` (MiniMax-H3 Singularity v1.3 Ref2VA)
    - `VideoFactory_Flow_RefSheet_to_LTX25_I2V_2Stage.json` (LTX-2.5 22B Distilled 2-Stage x2 Spatial Latent Upscale + Native Audio)
- **Multi-Agent Support & Documentation**:
  - Added `CLAUDE.md` (`@AGENTS.md` bridge) for Claude Code workspace rule inheritance.
  - Added portable open-source setup guide [docs/MULTI_AGENT_AND_COMFYUI.md](docs/MULTI_AGENT_AND_COMFYUI.md) covering Antigravity, Claude Code, OpenAI Codex, all 10 MCP tools, and ComfyUI custom node + workflow installation.
- **Multi-Language Subtitle Engine, core library (`src/videofactory/subtitles.py`)** *(roadmap: `vf subtitle`, part 1)*:
  - `Cue` model with validated timing, SRT and ASS read/write (`parse_srt`/`to_srt`, `parse_ass`/`to_ass`, `read_subtitles`/`write_subtitles` by file suffix), tolerant of BOMs, CRLF, missing SRT indexes and `.` millisecond separators.
  - Width-aware wrapping that counts wide CJK characters as two columns, balances two-line subtitles, keeps Hangul words whole, breaks Chinese/Japanese between characters and never starts a line with closing punctuation.
  - `auto_time()` reading-speed timing (columns per second, min/max duration, gaps) that splits long lines into several cues, plus `shift_cues()` and `validate_cues()` (overlaps, reading speed).
  - Location titles (`location_title()`) render top-left in their own ASS `Title` style; ASS sizes and margins scale with the video height, and user text cannot inject ASS override tags.
  - 28 offline tests in `tests/test_subtitles.py`.
- **`vf subtitle build` and `vf subtitle convert` CLI** *(roadmap: `vf subtitle`, part 2)*:
  - `vf subtitle build SCRIPT` times a plain-text script (one subtitle per line, `#` comments) by reading speed and writes `.srt` or `.ass`; `--lang ko` names the output `film.ko.srt`, and `--cps`, `--start`, `--gap`, `--min-duration`, `--max-duration`, `--max-width`, `--max-lines` tune timing and wrapping.
  - `vf subtitle convert SOURCE` converts between `.srt` and `.ass`, with `--shift` to retime every cue and `--max-cps` reading-speed warnings. ASS output takes `--width`, `--height` and `--font`.
  - Subtitle cues now reject non-finite times, ASS timestamps reject minutes or seconds above 59, and `shift_cues()` drops cues that round to zero length (review fixes).
  - 8 CLI tests in `tests/test_subtitle_cli.py`.
- **`vf subtitle burn` FFmpeg/libass hard-burn** *(roadmap: `vf subtitle`, part 3)*:
  - `vf subtitle burn VIDEO SUBS --out OUT` (and `burn_subtitles()` in `src/videofactory/subtitle_burn.py`) rewrites SRT or ASS subtitles as ASS sized to the video's own resolution and burns them in with libx264 (`--crf`, `--preset`), copying audio streams untouched.
  - FFmpeg runs inside a private temp folder and loads `subs.ass` by relative name, so Windows drive letters, spaces and quotes in paths never need filtergraph escaping.
  - `--font` picks an installed font (for Korean, Japanese or Chinese, a CJK font such as "Malgun Gothic" or "Noto Sans CJK KR"); `--font-size` overrides the default 5% of video height. Location titles from ASS input stay top-left.
  - `vf subtitle build` reports a non-UTF-8 script as a clean error and `vf subtitle convert` rejects a non-finite `--shift`; `vf subtitle build` refuses to write over its own script (for example a script named `film.srt`) (review fixes).
  - 4 tests in `tests/test_subtitle_burn.py` render a tiny lavfi clip and check pixels where the dialogue and title should appear (skipped when FFmpeg has no libass).
- **Subtitle script directives and docs** *(roadmap: `vf subtitle`, part 4, completes the item)*:
  - `parse_script()` and `vf subtitle build` understand `@at 12.5` (start the next subtitle at a scene cut) and `@title Seoul, 2049` / `@title(4) Seoul` (top-left location titles that overlay the dialogue), with `--title-duration` and line-numbered errors.
  - New guide [docs/SUBTITLES.md](docs/SUBTITLES.md), a README quickstart, and the roadmap box ticked.
  - 14 more tests in `tests/test_subtitles.py` and `tests/test_subtitle_cli.py`.
- **Provider Plugin SDK, entry-point discovery** *(roadmap: Provider Plugin SDK, part 1)*:
  - Third-party packages can register providers in the `videofactory.providers` entry-point group (`src/videofactory/plugins.py`). The entry-point name is the backend name, and its factory is called with a `ProviderContext` (workspace root, account, `outputs/<backend>` work dir, profiles dir).
  - Plugin providers are built on demand by the same provider factory as the built-ins and listed by `vf doctor`; `vf plugins` shows loaded and skipped plugins with the reason.
  - Plugins can't replace built-in backends, names must be lowercase identifiers, duplicate names are dropped, import or construction errors and providers missing a protocol method or with a mismatched `name` fail as `PRE_SUBMIT` with `charged="no"` without affecting other backends, and `VF_DISABLE_PLUGINS=1` turns discovery off.
  - 7 tests in `tests/test_plugins.py`.

- **Provider Plugin SDK, plugin models in the router** *(roadmap: Provider Plugin SDK, part 2)*:
  a plugin factory can declare `vf_models` with `models.yaml`-style entries (ids must start with
  `<backend>:`, `task_types`, `cost_tier` and `cost_class` required, unknown keys rejected). The
  orchestrator adds them to its `ModelRegistry` through the new all-or-nothing
  `ModelRegistry.register_models()`, routes them after the built-in models, and drops (and reports)
  a plugin whose model id or `cli_model` alias would take over an existing one. `vf plugins` now
  lists each plugin's models.

- **Provider Plugin SDK, guide and example plugin** *(roadmap: Provider Plugin SDK, part 3)*:
  new [docs/PLUGINS.md](docs/PLUGINS.md) (protocol, error classes and credit safety, factory,
  `vf_models`, entry points, `vf plugins`, safety) and a runnable example package
  `examples/plugins/vf-example-plugin/` (`solid_card:flat`, flat-colour PNG cards rendered
  locally with Pillow). 3 tests in `tests/test_example_plugin.py` load it from its own
  `pyproject.toml` entry point and run it end to end through the orchestrator, offline.

- **`vf demo` and packaging checks** *(prepares roadmap: PyPI / `pipx install`)*: the offline
  demo manifest now ships inside the package, so `vf demo` renders the no-login MP4 from any
  install without a repo checkout (`--plan-only`, `--save-manifest` that never overwrites, a clear
  message when FFmpeg is missing). New `tests/test_packaging.py` (7 tests) checks every data file
  under `src/videofactory` is declared as package data and the packaged manifest matches
  `examples/hello_offline.yaml`; CI now builds the wheel, installs it into a clean venv and runs
  `vf demo` there (Linux).

- **`video.subtitle` manifest step**: burns subtitles into any pipeline video (model
  `local:ffmpeg-subtitle`, routed in both cloud-first and local-first modes) from an `.srt`/`.ass`
  input or an inline `params.script` with `@at`/`@title` directives; returns the burned MP4 and a
  sidecar `.srt`, bad input fails as `PRE_SUBMIT` before FFmpeg runs, and re-runs are cache hits.
  New `examples/hello_subtitles.yaml`, `docs/SUBTITLES.md` section 5, and 11 tests in
  `tests/test_subtitle_step.py`.

- **Location titles survive in `.srt`**: SRT output now marks `Title` cues with a leading
  `{\an7}` tag (top-left in VLC, mpv, libass and most players) and `parse_srt` reads it back, so
  SRT to ASS conversion, `vf subtitle burn` from an `.srt` and the `video.subtitle` sidecar keep
  titles top-left. Other `{\anN}` tags stay plain text. 2 tests.

- **`vf subtitle check`**: lints `.srt`/`.ass` files for overlapping cues, reading speed, line
  width (CJK-aware), line count and cues shown too briefly, and exits with status 1 on any problem
  so it can guard a CI job; each limit can be changed or turned off with `0`. `validate_cues()`
  gains the matching `max_width`, `max_lines` and `min_duration` options. 2 tests.

- **`vf plugins new NAME`**: scaffolds a provider-plugin package (`vf-<name>-plugin/` with a
  `videofactory.providers` entry point, a provider skeleton that fails as `PRE_SUBMIT` and routes no
  models until filled in, a README and 3 offline tests of its own). Refuses built-in or invalid
  names and never overwrites a folder. `vf plugins` still lists plugins. 8 tests.

- **Subtitle lint guard in manifests**: a `video.subtitle` step with `params.lint: true` (or a
  mapping of limits) stops as `PRE_SUBMIT` before FFmpeg runs when its cues overlap or break the
  `vf subtitle check` limits. New `lint_cues()` and `LINT_DEFAULTS` are shared with
  `vf subtitle check`. 7 tests.

- **`vf plan --json` and `vf models`**: `vf plan --json` prints the plan (steps, models,
  fallbacks, cost class, status, dependencies) plus a summary of steps to run, cached and metered;
  the table view ends with the same summary line. `vf models` lists every model, built-in and
  from plugins, and `vf models --type <step type> [--mode ...]` shows the routing order. 4 tests.
- **PyPI release workflow (manual only)**: `.github/workflows/publish.yml` builds the sdist and
  wheel, runs `twine check --strict` and a clean-venv smoke test, and publishes to TestPyPI or PyPI
  with trusted publishing (no stored token) only when a maintainer starts it by hand; the
  one-time setup is in `docs/RELEASING.md`. `pyproject.toml` gains project URLs, keywords and
  classifiers. 3 tests.

- **`vf doctor --json` and `vf subtitle build --lint`**: `vf doctor --json` reports the version,
  workspace, browser, FFmpeg/ffprobe/libass and every provider's preflight as JSON; `vf subtitle
  build --lint` checks new subtitles against the `vf subtitle check` limits and writes nothing if
  any fail. 2 tests.
- **README links work on PyPI**: README images and file links are absolute GitHub URLs, so the
  PyPI project page shows the showcase images and working links; a test keeps it that way and
  checks every linked repository file exists. 1 test.

- **Manifest JSON Schema (`vf schema`)**: `docs/manifest.schema.json` (and `vf schema`, which
  adds installed plugins) gives editors autocompletion and catches typos in step types, models,
  aliases and backends. Tests validate every example manifest against it, reject typos, and fail
  when the committed file is stale. `jsonschema` joins the `dev` extras. 10 tests.
- **CLI reference**: `docs/CLI.md` is generated from the commands' own help
  (`python -m videofactory.cli_reference > docs/CLI.md`), and a test fails when it is stale. 2 tests.
- **`vf subtitle convert --lint`**: same guard as `build --lint`, writes nothing when the converted
  subtitles fail the `vf subtitle check` limits. 1 test.

- **`vf validate`**: checks one or more manifests (fields, step types, models, routing,
  dependencies, character-sheet rule) and lists every problem at once, without writing anything to
  the workspace; exits 1 for CI. `vf plan` / `vf run` now also show dependency and cycle errors as a
  one-line error. Example manifests start with a `yaml-language-server` line pointing editors at
  the published schema. 9 tests.

- **Docs and examples stay in step with the CLI**: a new test scans the README, CONTRIBUTING,
  `docs/` and example READMEs for `vf ...` calls and fails on an unknown command, subcommand or
  option; CI now runs `vf validate examples/*.yaml` on every OS. 11 tests.

- **Script `@pause` and `@hold`, `vf validate --json`**: subtitle scripts gain `@pause <seconds>`
  (a silent gap before the next line) and `@hold <seconds>` (show the next line for exactly that
  long), with line-numbered errors; `vf validate --json` prints one result per manifest (path, ok,
  name, step count, problems). 9 tests.

- **`vf subtitle sync` and `vf subtitle retime`**: `sync` shifts subtitles with one
  `--at NOW=SHOULD` point or fixes drift with two (a linear time map, e.g. 25 vs 23.976 fps,
  limited to x0.5 to x2); `retime` keeps every start and resets each end by reading speed after a
  translation, never overlapping the next subtitle. New `parse_time()`, `stretch_cues()` and
  `retime_cues()`. 10 tests.

- **Dual-language subtitles and `vf subtitle stats`**: `vf subtitle merge PRIMARY SECONDARY`
  makes one file with the second language top-centre (a `Top` ASS style at 85% size, or the
  `{\an8}` tag in SRT, which `parse_srt` now reads back as `Top`); `vf subtitle stats [--json]`
  shows cue count, span, on-screen time, reading speed, fastest cues and widest line. New
  `merge_dual()` and `subtitle_stats()`. 4 tests.

- **Two-language `video.subtitle` steps and `vf subtitle preview`**: a `video.subtitle` step takes
  a second language (`inputs.subtitles_top` or `params.script_top`) and burns it top-centre;
  `vf subtitle preview VIDEO SUBS [--at] [--out]` renders one PNG frame with the subtitles burned
  in (default: the middle of the first subtitle) to check font and position before a full burn.
  New `preview_frame()`. 6 tests.

- **WebVTT (`.vtt`) support**: `read_subtitles` / `write_subtitles` and every `vf subtitle`
  command read and write WebVTT (`to_vtt`, `parse_vtt`); titles and second-language lines map to
  cue settings (`line:0 position:4% align:start` / `line:0`), `&`, `<`, `>` are escaped, and NOTE,
  STYLE, REGION blocks, cue ids and inline tags are handled on input. `vf subtitle build --format
  vtt` and `video.subtitle` inputs accept it too. 3 tests.

- **Soft subtitles: `vf subtitle mux` and `vf subtitle extract`**: `mux` adds `.srt`/`.ass`/`.vtt`
  files as selectable tracks with language tags (two-letter codes mapped to ISO 639-2) without
  re-encoding, first track default, ASS kept in MKV and `mov_text` in MP4/MOV; `extract` lists
  tracks or writes one back out as `.srt`/`.ass`/`.vtt`. New `mux_subtitles()`,
  `extract_subtitles()`, `subtitle_tracks()`, `iso639_2()`. 3 tests.

- **Soft-subtitle steps and end-of-video check**: a `video.subtitle` step with `params.mode: soft`
  (`params.lang`, `params.lang_top`) adds selectable MKV tracks with ASS styling instead of
  burning; `vf subtitle check --video` flags cues that start or end after the video does. New
  `video_duration()`. 6 tests.

### Changed & Fixed
- **Japanese/Chinese line breaks next to tags and ellipses**: a closing mark behind an opening tag (`<i>！`, `<i>…` before CJK or punctuation) no longer starts a line and trailing opening tags after ellipses (`…<b>`) stay attached to the following word in `wrap_text` (used by `vf subtitle build` and `--rewrap`), and `--rewrap` joins lines at `…`/`‥`/`·`/`･` or tag-only lines (`<i>`/`</i>`) without misplacing spaces or orphaning opening tags. Found by new seeded random tests for `rewrap_cues` (text kept, fits, stable when run twice). 5 tests.
- **Clearer `video.subtitle` parameter errors and regional language tags**: timing parameters (`start`, `title_duration`, `cps`, `min_duration`, `max_duration`, `gap`, `max_width`, `max_lines`) are checked before anything runs, so `cps: true` no longer passes as 1 and `gap: "0.1"` says what's wrong instead of a raw Python error; soft tracks, `vf subtitle mux` and file-name guessing accept tags like `pt-BR`, `zh-Hant` or `zh_TW` (stored as `por`, `zho`, since the containers hold only the language). 8 tests.
- **Faster on long files**: `vf subtitle sheet --with` matched every row against every cue of the other language (about 2 s for 5,000 cues, minutes for a season); it now uses a sorted index (0.1 s for 50,000), checked against the old result on random inputs. `check --video FOLDER` walks the video folder once instead of once per subtitle file. 1 test.
- **Formatting tags no longer count as text**: SRT `<i>`/`<b>`/`<u>`/`<s>`/`<font>` tags and ASS `{\...}` overrides are ignored when measuring line width, wrapping and reading speed (`text_width`, new `visible_text`), so `<i>Hello</i>` no longer reads as 12 columns and gets flagged by `check`. 1 test.
- **Stricter times in scripts, sheets and `--at`**: times must be plain `12.5`, `1:02.5` or `0:01:02.5` under 100 hours (what SRT can hold); scientific notation (`@hold 1e9` used to make a 31-year cue), fractional minutes (`1.5:30`) and out-of-range minutes are refused with the line or row. A randomized hostile-input test confirmed every parser fails only with `SubtitleError`. 14 tests.
- **Sheet round trips are exact (found by a randomized round-trip test)**: location titles are timed to the millisecond like every other cue (a title's end could come out as 7.311999… seconds), and a text that already starts with the `'` formula guard (e.g. `'=` or `''-`) keeps it through `vf subtitle sheet` and back. 1 test.
- **ffprobe calls take absolute paths; safe `extract` file names**: `subtitle_tracks`, `video_duration`, the container start-time probe and `probe_video_size` pass ffprobe the resolved path, so a relative file name that starts with `-` is never read as an option; `vf subtitle extract` without `--out` uses the track's language in the file name only when it looks like a language tag (else `und`), instead of crashing on a tag such as `a/b` taken from the video. 2 tests.
- **`vf subtitle retime` with two cues that start together**: two dialogue cues at the same start (two speakers shown at once) made `retime_cues` produce a zero-length cue and stop with an error; a cue's end is now bounded only by the next cue that starts later. 1 test.
- **Review pass over the subtitle work**: `zip()` calls that pair tracks with languages and cues with new end times are now `strict=True`, so a length mismatch fails loudly; module and command-group docstrings describe the full `vf subtitle` toolset; `docs/ARCHITECTURE.md` gains a section on how the subtitle modules are layered.
- **Assembled cuts no longer grow extra silence after still images**: `assemble_video` gave each still image a silent track from the endless `anullsrc` and relied on `-shortest`, which can overshoot while libx264 still buffers frames (Windows CI saw the 8 s offline demo come out at 9.5 s). The normalize step now cuts silent clips with an explicit `-t` whenever the clip length is known. 1 test.
- **Fix red CI on `main` (Ubuntu only) after 5a900d5**: `test_upload_ref_files_detects_filename_remove_button` passed a Windows path, which is not a path on Linux/macOS, so the Gemini Web upload file name never matched; the test now uses a native path. `docs/CLI.md` regenerated with the indentation-free renderer.
- **Fix red CI on `main` after #9**: `docs/CLI.md` freshness test failed on Python 3.11 and 3.12 because those versions keep docstring indentation in click's help text (3.13 strips it); the generator now runs `inspect.cleandoc`, so the page is identical on every supported Python. Lint limits that are NaN or infinite are rejected with a clear error (review note on #9) instead of slipping past the check or raising `OverflowError`. 7 tests.
- **Clear manifest errors**: an unknown step type now fails with the step name and the closest known type ("Unknown step type 'video.subtitel' in step 'a'. Did you mean 'video.subtitle'?") instead of "No active model found", plugin step types count as known, and `vf plan` / `vf run` show manifest and routing mistakes as a one-line error before anything runs instead of a traceback. 4 tests.
- **Review follow-ups from the 2026-12-19 sprint PR**: `build_orchestrator` now runs plugin discovery once and hands the filtered result to the provider factory, so a plugin dropped for clashing models can't be built for any account; the `video.subtitle` step checks `font_size` and `crf` before FFmpeg runs, so a non-integer YAML value fails as `PRE_SUBMIT` instead of a raw `ValueError`. 5 tests.
- **Google Flow Image UI Compatibility**: Bumped minimum dependency floor to `gflow-cli>=0.114.0,<0.200` and `click>=8.2.0` (fixing Google Flow's Image Settings aspect-dropdown selector drift) and widened `playwright>=1.61.0,<2.0.0` in `pyproject.toml`.
- **Gemini Web Provider Resilience**: Improved `src/videofactory/providers/gemini_web.py` with same-session `"try again"` recovery and media capture hardening, plus expanded unit test coverage in `tests/test_gemini_web.py`.
- **Privacy Hygiene**: Added personal local-only documentation exclusions to `.gitignore` and removed machine-specific hardcoded paths from tracked repository workflows, custom node defaults, skills, and tests.

## [0.1.0] - 2026-11-27

### Added
- Initial open-source release of **VideoFactory** (`vf` CLI, `vf mcp` stdio MCP server, `vf studio` local FastAPI UI).
- **Cloud-First Router & Local ComfyUI Fallback**: Automatic routing across Google Flow (`flow:nano-pro`, `flow:nano2`, `flow:omni-1.2`, `flow:veo-lite`), Gemini Web (`gemini_web`), ChatGPT Web (`chatgpt_web` with `ChatGPTGuard` CHAT-only isolation), NotebookLM (`notebooklm`), and local ComfyUI (`comfyui:ltx-2.5`, `comfyui:minimax-h3`, `4x-ultrasharp`).
- **Credit-Safe Execution Engine**: SQLite WAL ledger (`state.sqlite`), write-ahead `SUBMIT_INTENT` + `UNKNOWN_SUBMIT` crash reconciliation, deterministic SHA-256 content-addressed cache (`assets/sha256/`), per-backend daily budgets, persistent circuit breakers, and single-lane `ProfileLock` concurrency guards.
- **Character Profile-Sheet-First & Native 48 kHz Audio-First**: Automatic 4-panel turnaround framing + explicit fictional-character declarations (`character.profile`), permanent `edge-tts` ban, and FFmpeg 48 kHz stereo assembly (`local_media.py`).
- **Documentation & Showcases**: Visual 1080p showcases (*Three Kingdoms: Lianhuanji* & *Eclipse Zero*), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [PRODUCTION_RULES.md](PRODUCTION_RULES.md), [AGENTS.md](AGENTS.md), and built-in skills under `.agents/skills/`.
