# `vf` command reference

Generated from the commands' own help by `python -m videofactory.cli_reference > docs/CLI.md`;
`tests/test_cli_reference.py` fails when this page is out of date. Run any command with `--help`
for the same text.

## `vf`

VideoFactory: frugal multi-backend AI video production suite.

```text
vf [OPTIONS] COMMAND [ARGS]...
```

| Option | Description |
| --- | --- |
| `--version` | Show the version and exit. |
| `--workspace PATH` | VideoFactory workspace root (defaults to VF_WORKSPACE or current directory). |
| `--help` | Show this message and exit. |

## `vf assemble`

Normalize and assemble clips + audio into one MP4 using FFmpeg.

```text
vf assemble [OPTIONS] CLIPS...
```

| Option | Description |
| --- | --- |
| `CLIPS...` |  |
| `--out PATH` | [required] |
| `--voiceover PATH` |  |
| `--music PATH` |  |
| `--music-volume FLOAT` |  |
| `--help` | Show this message and exit. |

## `vf breaker`

Manage safety circuit breakers.

```text
vf breaker [OPTIONS] COMMAND [ARGS]...
```

| Option | Description |
| --- | --- |
| `--help` | Show this message and exit. |

## `vf breaker reset`

Manually re-enable a tripped circuit breaker.

```text
vf breaker reset [OPTIONS] BACKEND
```

| Option | Description |
| --- | --- |
| `BACKEND` |  |
| `--help` | Show this message and exit. |

## `vf comfy`

Inspect local ComfyUI capabilities.

```text
vf comfy [OPTIONS] COMMAND [ARGS]...
```

| Option | Description |
| --- | --- |
| `--help` | Show this message and exit. |

## `vf comfy models`

List live ComfyUI GPU stats and installed models.

```text
vf comfy models [OPTIONS]
```

| Option | Description |
| --- | --- |
| `--folder TEXT` | Specific model folder (e.g., diffusion_models, loras). |
| `--help` | Show this message and exit. |

## `vf comfy-image`

Generate a 0-credit local image or character sheet via ComfyUI (Qwen-Image 2.1 Turbo).

```text
vf comfy-image [OPTIONS]
```

| Option | Description |
| --- | --- |
| `--prompt TEXT` | Image generation prompt.  [required] |
| `--model TEXT` | ComfyUI image model (default: comfyui:qwen-image-2.1). |
| `--aspect TEXT` | Aspect ratio (16:9, 9:16, 1:1, 4:3, 3:4). |
| `--ref TEXT` | Reference image path (repeatable, max 16). |
| `--out-file TEXT` | Optional destination path to copy the generated image. |
| `--character-profile` | Generate a 4-panel character turnaround reference sheet. |
| `--allow-fallback` | Allow fallback to other backends if ComfyUI fails. |
| `--width INTEGER` | Optional output width override in pixels. |
| `--height INTEGER` | Optional output height override in pixels. |
| `--seed INTEGER` | Noise/cache seed (0 uses built-in default 424242). |
| `--json` | Emit machine-readable JSON to stdout. |
| `--help` | Show this message and exit. |

## `vf demo`

Render the no-login offline demo MP4 (FFmpeg + Pillow only); works from any install.

```text
vf demo [OPTIONS]
```

| Option | Description |
| --- | --- |
| `--plan-only` | Print the plan without rendering. |
| `--save-manifest FILE` | Also save the demo manifest to this file, to edit and run with `vf run`. |
| `--help` | Show this message and exit. |

## `vf doctor`

Inspect browsers, ComfyUI, isolated venvs, provider auth, and circuit breakers.

```text
vf doctor [OPTIONS]
```

| Option | Description |
| --- | --- |
| `--json` | Print the report as JSON (for scripts and CI). |
| `--help` | Show this message and exit. |

## `vf flow-image`

Generate a 0-credit image or character sheet via Google Flow.

```text
vf flow-image [OPTIONS]
```

| Option | Description |
| --- | --- |
| `--prompt TEXT` | Image generation prompt.  [required] |
| `--model TEXT` | Flow image model (flow:nano3, flow:nano2, flow:nano2-lite, flow:nano-pro). |
| `--aspect TEXT` | Aspect ratio (16:9, 9:16, 1:1, 4:3, 3:4). |
| `--ref TEXT` | Reference image path (repeatable). |
| `--out-file TEXT` | Optional destination path to copy the generated image. |
| `--character-profile` | Generate a 4-panel character turnaround reference sheet. |
| `--allow-fallback` | Allow fallback to other image backends if Flow fails. |
| `--allow-model-fallback` | On Flow per-model daily quota, auto-switch to another active 0-credit Flow image pool (e.g. flow:nano3 <-> flow:nano2). |
| `--seed INTEGER` | Cache variation seed (0 shares default SHA-256 cache). |
| `--project TEXT` | Existing Flow project ID to reuse (avoids creating a new scratch project; defaults to VF_FLOW_PROJECT). |
| `--account TEXT` | Flow account profile name. |
| `--json` | Emit machine-readable JSON to stdout. |
| `--help` | Show this message and exit. |

## `vf login`

Open interactive headed browser login for one isolated service profile.

```text
vf login [OPTIONS] {flow|chatgpt|gemini|notebooklm|muse}
```

| Option | Description |
| --- | --- |
| `{flow\|chatgpt\|gemini\|notebooklm\|muse}` |  |
| `--account TEXT` | Account profile label. |
| `--help` | Show this message and exit. |

## `vf mcp`

Run the unified VideoFactory stdio MCP server.

```text
vf mcp [OPTIONS]
```

| Option | Description |
| --- | --- |
| `--help` | Show this message and exit. |

## `vf models`

List models (built-in and from plugins), or the routing order for one step type.

```text
vf models [OPTIONS]
```

| Option | Description |
| --- | --- |
| `--type TEXT` | Only models for this step type, in routing order. |
| `--mode [cloud_first\|local_first]` | Routing mode for --type ordering (default: the registry default). |
| `--json` | Print as JSON. |
| `--help` | Show this message and exit. |

## `vf muse-image`

Generate a 0-credit image or character sheet via Meta Muse Web (muse.ai).

```text
vf muse-image [OPTIONS]
```

| Option | Description |
| --- | --- |
| `--prompt TEXT` | Image generation prompt.  [required] |
| `--aspect TEXT` | Aspect ratio (16:9, 9:16, 1:1, 4:3, 3:4). |
| `--ref TEXT` | Reference image path (repeatable, max 10). |
| `--out-file TEXT` | Optional destination path to copy the generated image. |
| `--character-profile` | Generate a 4-panel character turnaround reference sheet. |
| `--allow-fallback` | Allow fallback to other image backends if Muse fails. |
| `--seed INTEGER` | Cache variation seed (0 shares default SHA-256 cache). |
| `--account TEXT` | Muse Web account profile name. |
| `--json` | Emit machine-readable JSON to stdout. |
| `--help` | Show this message and exit. |

## `vf plan`

Validate project.yaml, check retiring models, and print the frugal execution plan.

```text
vf plan [OPTIONS] MANIFEST_PATH
```

| Option | Description |
| --- | --- |
| `MANIFEST_PATH` |  |
| `--json` | Print the plan as JSON (for scripts and CI). |
| `--help` | Show this message and exit. |

## `vf plugins`

List third-party provider plugins (entry-point group `videofactory.providers`).

```text
vf plugins [OPTIONS] [COMMAND] [ARGS]...
```

| Option | Description |
| --- | --- |
| `--help` | Show this message and exit. |

## `vf plugins new`

Create a starter plugin package for backend NAME (e.g. `my_api`), with offline tests.

```text
vf plugins new [OPTIONS] NAME
```

| Option | Description |
| --- | --- |
| `NAME` |  |
| `--dir DIRECTORY` | Folder to create the plugin package in.  [default: .] |
| `--help` | Show this message and exit. |

## `vf reset-step`

Reset a FAILED / NEEDS_HUMAN / BLOCKED step back to PENDING for re-execution.

```text
vf reset-step [OPTIONS] STEP_ID
```

| Option | Description |
| --- | --- |
| `STEP_ID` |  |
| `--reset-attempts` | Also reset paid_attempts counter to 0. |
| `--help` | Show this message and exit. |

## `vf run`

Execute project.yaml with write-ahead credit safety.

```text
vf run [OPTIONS] MANIFEST_PATH
```

| Option | Description |
| --- | --- |
| `MANIFEST_PATH` |  |
| `--help` | Show this message and exit. |

## `vf schema`

Print the manifest JSON Schema (step types, models and backends, plugins included).

Point your editor at it for autocompletion, e.g. add
`# yaml-language-server: $schema=manifest.schema.json` to the top of project.yaml.

```text
vf schema [OPTIONS]
```

| Option | Description |
| --- | --- |
| `--out FILE` | Write to this file instead of printing. |
| `--help` | Show this message and exit. |

## `vf status`

Show persisted pipeline steps, budget ledger, and circuit breakers.

```text
vf status [OPTIONS]
```

| Option | Description |
| --- | --- |
| `--project TEXT` | Filter by project name. |
| `--help` | Show this message and exit. |

## `vf studio`

Launch the VideoFactory local FastAPI dashboard.

```text
vf studio [OPTIONS]
```

| Option | Description |
| --- | --- |
| `--host TEXT` |  |
| `--port INTEGER` |  |
| `--help` | Show this message and exit. |

## `vf subtitle`

Multi-language subtitles: build, check and fix, translate via sheets, convert, burn and mux.

Files may be .srt, .ass, .vtt or a .csv/.tsv dialogue sheet. See docs/SUBTITLES.md and
docs/SUBTITLE_DELIVERY.md.

```text
vf subtitle [OPTIONS] COMMAND [ARGS]...
```

| Option | Description |
| --- | --- |
| `--help` | Show this message and exit. |

## `vf subtitle build`

Time a plain-text SCRIPT by reading speed.

One subtitle per line; '#' starts a comment; '@at 12.5' jumps to a time (e.g. a scene cut);
'@title Seoul, 2049' or '@title(4) Seoul' adds a top-left location title; '@pause 1.5' leaves
a silent gap; '@hold 4' shows the next line for exactly 4 seconds. Start a line with '\#' or
'\@' to show a literal '#' or '@'.

A .csv or .tsv SCRIPT is read as a dialogue sheet: a header row with a 'text' column and
optional 'start', 'hold' and 'kind' (line or title) columns; other columns are ignored.

```text
vf subtitle build [OPTIONS] SCRIPT
```

| Option | Description |
| --- | --- |
| `SCRIPT` |  |
| `--out FILE` | Output file (.srt, .ass or .vtt). Defaults to SCRIPT's name with the language and format suffix. |
| `--format [srt\|ass\|vtt]` | Output format (default: from --out, else srt). |
| `--lang TEXT` | Language tag for the default file name, e.g. ko -> film.ko.srt. |
| `--start FLOAT RANGE` | First cue start (seconds).  [default: 0.0; x>=0] |
| `--cps FLOAT RANGE` | Reading speed in columns/second (a wide CJK character counts as 2).  [default: 17.0; x>0] |
| `--min-duration FLOAT` | [default: 1.0] |
| `--max-duration FLOAT` | [default: 7.0] |
| `--gap FLOAT RANGE` | [default: 0.12; x>=0] |
| `--title-duration FLOAT RANGE` | Seconds an @title location title stays on screen.  [default: 3.0; x>0] |
| `--max-width INTEGER RANGE` | Columns per line.  [default: 42; x>=2] |
| `--max-lines INTEGER RANGE` | Lines per cue.  [default: 2; x>=1] |
| `--lint` | Run the `vf subtitle check` limits on the result and write nothing if any fail. |
| `--column TEXT` | For a .csv/.tsv sheet: the column that holds the subtitle text, e.g. translation.  [default: text] |
| `--width INTEGER RANGE` | ASS PlayResX.  [default: 1920; x>=16] |
| `--height INTEGER RANGE` | ASS PlayResY.  [default: 1080; x>=16] |
| `--font TEXT` | ASS font (pick a CJK font for Korean/Japanese/Chinese).  [default: Arial] |
| `--help` | Show this message and exit. |

## `vf subtitle burn`

Hard-burn SUBS (.srt, .ass or .vtt) into VIDEO with FFmpeg/libass, copying the audio as is.

```text
vf subtitle burn [OPTIONS] VIDEO SUBS
```

| Option | Description |
| --- | --- |
| `VIDEO` |  |
| `SUBS` |  |
| `--out FILE` | Output video (e.g. film.ko.mp4).  [required] |
| `--font TEXT` | Installed font; for Korean/Japanese/Chinese use a CJK font such as "Malgun Gothic" or "Noto Sans CJK KR".  [default: Arial] |
| `--font-size INTEGER RANGE` | Dialogue font size (default: 5% of video height).  [x>=6] |
| `--crf INTEGER RANGE` | x264 quality (lower = better).  [default: 18; 0<=x<=51] |
| `--preset [ultrafast\|superfast\|veryfast\|faster\|fast\|medium\|slow\|slower\|veryslow]` | [default: medium] |
| `--help` | Show this message and exit. |

## `vf subtitle check`

Lint subtitle FILES: overlaps, reading speed, line width, line count and flash cues.

FILES may be .srt, .ass, .vtt or a .csv/.tsv dialogue sheet (timed at the default reading
speed, as `vf subtitle build` would).

Exits with status 1 when any file has a problem, so it can guard a CI job. With --video, cues
that start or end after the video's end are flagged too. `--format github` prints each problem
as an error annotation, shown on the pull request's changed files. A folder stands for every
.srt, .ass and .vtt file under it.

A project can keep its limits in pyproject.toml, so CI and everyone's machine check the same
way; options given on the command line still win:

```text
[tool.videofactory.subtitle-check]
max-cps = 17
min-gap = 0.083
fps = 24
```

```text
vf subtitle check [OPTIONS] FILES...
```

| Option | Description |
| --- | --- |
| `FILES...` |  |
| `--max-cps FLOAT RANGE` | Reading speed limit in columns/s (CJK characters count 2); 0 turns it off.  [default: 20.0; x>=0] |
| `--max-width INTEGER RANGE` | Widest allowed line in columns; 0 turns it off.  [default: 42; x>=0] |
| `--max-lines INTEGER RANGE` | Most lines per cue; 0 turns it off.  [default: 2; x>=0] |
| `--min-duration FLOAT RANGE` | Shortest time on screen in seconds; 0 turns it off.  [default: 0.7; x>=0] |
| `--min-gap FLOAT RANGE` | Shortest gap between two cues in seconds, e.g. 0.083 (2 frames at 24 fps); 0 turns it off.  [default: 0; x>=0] |
| `--fps FLOAT RANGE` | Flag starts and ends that aren't on a frame at this rate (fix with convert --snap-fps); 0 turns it off.  [default: 0; 0<=x<=240] |
| `--video PATH` | Also flag cues that run past the end of this video. A folder matches each file to the video with the same name start (film.ko.srt -> film.mp4). |
| `--format [text\|json\|github]` | json: one report for all FILES; github: workflow-command annotations for GitHub Actions.  [default: text] |
| `--column TEXT` | For .csv/.tsv sheets: the column to check, e.g. translation (does it read in the same time?).  [default: text] |
| `--config FILE` | pyproject.toml whose [tool.videofactory.subtitle-check] table sets the limits (default: the nearest pyproject.toml from the current folder up). |
| `--help` | Show this message and exit. |

## `vf subtitle convert`

Convert SOURCE between .srt, .ass and .vtt, optionally shifting all cues in time.

SOURCE may be a folder: every .srt/.ass/.vtt under it that isn't already in the --to format is
converted, next to the original or under --out-dir with the same subfolders.

--rewrap and --lint use [tool.videofactory.subtitle-check] limits in pyproject.toml as
`vf subtitle check` does; options given on the command line still win.

```text
vf subtitle convert [OPTIONS] SOURCE
```

| Option | Description |
| --- | --- |
| `SOURCE` |  |
| `--out FILE` | Output file (.srt, .ass or .vtt). Defaults to SOURCE with the other format's suffix. |
| `--to [srt\|ass\|vtt]` | Output format by name; needed when SOURCE is a folder. |
| `--out-dir DIRECTORY` | For a folder SOURCE: where to write (default: next to each file, keeping subfolders). |
| `--shift FLOAT` | Move every cue by this many seconds (negative = earlier).  [default: 0.0] |
| `--max-cps FLOAT RANGE` | Warn about cues read faster than this.  [x>0] |
| `--lint` | Run the `vf subtitle check` limits on the result and write nothing if any fail. |
| `--plain` | Drop styling: <i>/<font> tags and title/top positions (for platforms that reject them). |
| `--strip-sdh` | Remove hearing-impaired notes: [sounds], (LAUGHS), speaker labels like JOHN: and music-only lines. |
| `--snap-fps FLOAT RANGE` | Move every start and end to the nearest frame at this rate, e.g. 24, 25 or 23.976.  [1<=x<=240] |
| `--rewrap` | Re-break the lines of cues wider than --max-width or longer than --max-lines; cues that fit stay as they are. |
| `--max-width INTEGER RANGE` | With --rewrap or --lint: widest line in columns (CJK characters count 2).  [default: 42; x>=2] |
| `--max-lines INTEGER RANGE` | With --rewrap or --lint: most lines per cue.  [default: 2; x>=1] |
| `--config FILE` | With --rewrap or --lint: pyproject.toml whose [tool.videofactory.subtitle-check] table sets the limits (default: the nearest pyproject.toml from the current folder up). |
| `--width INTEGER RANGE` | ASS PlayResX.  [default: 1920; x>=16] |
| `--height INTEGER RANGE` | ASS PlayResY.  [default: 1080; x>=16] |
| `--font TEXT` | ASS font (pick a CJK font for Korean/Japanese/Chinese).  [default: Arial] |
| `--help` | Show this message and exit. |

## `vf subtitle diff`

Show which cues changed from OLD to NEW: text, timing, added or removed.

For reviewing an editor's or translator's pass. Cues are lined up by their text, so an inserted
or deleted cue doesn't make every later cue look changed. Formats can differ (an .srt against
the .ass it became, or a dialogue sheet). Exits with status 1 when anything changed, like diff.

```text
~ 12 at 00:01:02,500: text "Hello" -> "Hello there"
~ 13 at 00:01:05,000: start +0.250s, end +0.250s
+ 14 at 00:01:09,000: "New line"
- 15 at 00:01:10,000: "Old line" (number in OLD)
```

```text
vf subtitle diff [OPTIONS] OLD NEW
```

| Option | Description |
| --- | --- |
| `OLD` |  |
| `NEW` |  |
| `--tolerance FLOAT RANGE` | Seconds a start or end may move and still count as the same time.  [default: 0.001; x>=0] |
| `--json` | Print the changes as JSON. |
| `--help` | Show this message and exit. |

## `vf subtitle extract`

Pull a subtitle track out of VIDEO (MKV/MP4) into a subtitle file.

```text
vf subtitle extract [OPTIONS] VIDEO
```

| Option | Description |
| --- | --- |
| `VIDEO` |  |
| `--track INTEGER RANGE` | Subtitle track number (0 = first).  [default: 0; x>=0] |
| `--out FILE` | Subtitle file to write (.srt, .ass or .vtt). Default: VIDEO's name with the track language and .srt. |
| `--list` | Only list the subtitle tracks. |
| `--help` | Show this message and exit. |

## `vf subtitle fix`

Fix overlapping, flashing and too-fast cues in SOURCE without moving any start time.

A cue that runs into the next one is trimmed to end --gap seconds before it; a cue that is too
short or too fast to read is held longer where the next cue leaves room. Prints each change,
then whatever `vf subtitle check` would still report. SOURCE may be a folder, with --in-place
(its .srt and .vtt files) or --out-dir.

```text
vf subtitle fix [OPTIONS] SOURCE
```

| Option | Description |
| --- | --- |
| `SOURCE` |  |
| `--out FILE` | Output file (default: SOURCE with .fixed before the extension). |
| `--in-place` | Overwrite an .srt or .vtt SOURCE, keeping the original as SOURCE.bak (nothing is written if no cue changes). |
| `--out-dir DIRECTORY` | For a folder SOURCE: write fixed copies here, keeping names and subfolders. |
| `--gap FLOAT RANGE` | Seconds left between a trimmed cue and the next one.  [default: 0.12; x>=0] |
| `--min-duration FLOAT RANGE` | Hold cues at least this long where there's room; 0 turns it off.  [default: 0.7; x>=0] |
| `--max-cps FLOAT RANGE` | Hold fast cues long enough to read at this speed where there's room; 0 turns it off.  [default: 20.0; x>=0] |
| `--min-gap FLOAT RANGE` | Trim cues that end less than this before the next one starts, e.g. 0.083; 0 turns it off.  [default: 0.0; x>=0] |
| `--width INTEGER RANGE` | ASS PlayResX.  [default: 1920; x>=16] |
| `--height INTEGER RANGE` | ASS PlayResY.  [default: 1080; x>=16] |
| `--font TEXT` | ASS font (pick a CJK font for Korean/Japanese/Chinese).  [default: Arial] |
| `--help` | Show this message and exit. |

## `vf subtitle merge`

Make one dual-language file: PRIMARY at the bottom, SECONDARY at the top.

Location titles come from PRIMARY only. In .srt output the second language is marked with
the {\an8} tag, which VLC, mpv and libass show top-centre.

```text
vf subtitle merge [OPTIONS] PRIMARY SECONDARY
```

| Option | Description |
| --- | --- |
| `PRIMARY` |  |
| `SECONDARY` |  |
| `--out FILE` | Output file (.srt, .ass or .vtt). Defaults to PRIMARY with .dual before the suffix. |
| `--width INTEGER RANGE` | ASS PlayResX.  [default: 1920; x>=16] |
| `--height INTEGER RANGE` | ASS PlayResY.  [default: 1080; x>=16] |
| `--font TEXT` | ASS font (pick a CJK font for Korean/Japanese/Chinese).  [default: Arial] |
| `--help` | Show this message and exit. |

## `vf subtitle mux`

Add SUBS as selectable subtitle tracks (soft subtitles) without re-encoding VIDEO.

The first file becomes the default track. MP4 text tracks can't show two subtitles at once,
so location titles that overlap dialogue are cut short there; use .mkv to keep them.

```text
vf subtitle mux [OPTIONS] VIDEO SUBS...
```

| Option | Description |
| --- | --- |
| `VIDEO` |  |
| `SUBS...` |  |
| `--lang TEXT` | Language of each SUBS file in order (ko, en, jpn...). Default: from names like film.ko.srt. |
| `--out FILE` | Output video (.mkv keeps styling; .mp4/.mov store plain text). Default: VIDEO's name with .subs.mkv. |
| `--help` | Show this message and exit. |

## `vf subtitle preview`

Render one frame with SUBS burned in, to check font, size and position before a full burn.

```text
vf subtitle preview [OPTIONS] VIDEO SUBS
```

| Option | Description |
| --- | --- |
| `VIDEO` |  |
| `SUBS` |  |
| `--at TEXT` | Time of the frame (12.5, 1:02.5). Default: the middle of the first subtitle. |
| `--out FILE` | PNG to write. Defaults to VIDEO's name with .preview.png. |
| `--font TEXT` | Installed font, as for `vf subtitle burn`.  [default: Arial] |
| `--font-size INTEGER RANGE` | Dialogue font size (default: 5% of video height).  [x>=6] |
| `--help` | Show this message and exit. |

## `vf subtitle retime`

Keep each subtitle's start and reset its end by reading speed, e.g. after translating.

SOURCE may be a folder (with --out-dir).

```text
vf subtitle retime [OPTIONS] SOURCE
```

| Option | Description |
| --- | --- |
| `SOURCE` |  |
| `--out FILE` | Output file (.srt, .ass or .vtt). Defaults to SOURCE with .retimed before the suffix. |
| `--out-dir DIRECTORY` | For a folder SOURCE: write every subtitle file here, keeping names and subfolders. |
| `--cps FLOAT RANGE` | Reading speed in columns/second (a wide CJK character counts as 2).  [default: 17.0; x>0] |
| `--min-duration FLOAT RANGE` | [default: 1.0; x>0] |
| `--max-duration FLOAT RANGE` | [default: 7.0; x>0] |
| `--gap FLOAT RANGE` | [default: 0.12; x>=0] |
| `--width INTEGER RANGE` | ASS PlayResX.  [default: 1920; x>=16] |
| `--height INTEGER RANGE` | ASS PlayResY.  [default: 1080; x>=16] |
| `--font TEXT` | ASS font (pick a CJK font for Korean/Japanese/Chinese).  [default: Arial] |
| `--help` | Show this message and exit. |

## `vf subtitle sheet`

Export SOURCE (.srt/.ass/.vtt) as a dialogue sheet for translators or a spreadsheet.

Columns: start, hold, kind, text. Edit or translate the text column, then turn it back into
subtitles with `vf subtitle build SHEET`; times and location titles are kept, and line breaks
are re-wrapped. With --translate (or --with FILE to review two languages side by side) the
sheet gets a 'translation' column; build it with `vf subtitle build SHEET --column translation`.

```text
vf subtitle sheet [OPTIONS] SOURCE
```

| Option | Description |
| --- | --- |
| `SOURCE` |  |
| `--out FILE` | Output .csv or .tsv (default: SOURCE's name with .csv). |
| `--translate` | Add an empty 'translation' column for a translator to fill in. |
| `--with FILE` | Fill a 'translation' column from this file (the cue that overlaps each row longest). |
| `--help` | Show this message and exit. |

## `vf subtitle stats`

Show cue count, time span, on-screen time, reading speed and widest line for FILES.

A folder stands for every .srt, .ass and .vtt file under it. With more than one file, a last
line adds them up (in JSON, a "total" entry).

```text
vf subtitle stats [OPTIONS] FILES...
```

| Option | Description |
| --- | --- |
| `FILES...` |  |
| `--json` | Print the numbers as JSON. |
| `--help` | Show this message and exit. |

## `vf subtitle sync`

Fix subtitles that are early, late or drifting against the video.

SOURCE may be a folder (with --out-dir), e.g. every language of one film that is late by the
same amount.

```text
vf subtitle sync [OPTIONS] SOURCE
```

| Option | Description |
| --- | --- |
| `SOURCE` |  |
| `--at NOW=SHOULD` | A sync point: a subtitle that starts at NOW should start at SHOULD (e.g. 1:02.5=1:03.1). One point shifts everything; two (near the start and near the end) also fix drift.  [required] |
| `--out FILE` | Output file (.srt, .ass or .vtt). Defaults to SOURCE with .synced before the suffix. |
| `--out-dir DIRECTORY` | For a folder SOURCE: write every subtitle file here, keeping names and subfolders. |
| `--width INTEGER RANGE` | ASS PlayResX.  [default: 1920; x>=16] |
| `--height INTEGER RANGE` | ASS PlayResY.  [default: 1080; x>=16] |
| `--font TEXT` | ASS font (pick a CJK font for Korean/Japanese/Chinese).  [default: Arial] |
| `--help` | Show this message and exit. |

## `vf validate`

Check MANIFESTS (fields, step types, models, routing, dependencies) without running anything.

Params that a built-in local step (video.subtitle, video.assemble, video.synthetic,
image.synthetic) never reads are named too, with the closest known name, so a typo such as
`rewarp` isn't ignored at run time, and a video.subtitle step's param values (types, modes,
languages) are checked the same way the step checks them.

Reports every problem in each file and exits with status 1 if any file has one, so it can
guard a CI job. Nothing is written to the workspace.

```text
vf validate [OPTIONS] MANIFESTS...
```

| Option | Description |
| --- | --- |
| `MANIFESTS...` |  |
| `--json` | Print one JSON result per manifest (for editors and bots). |
| `--help` | Show this message and exit. |
