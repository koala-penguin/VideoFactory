# Multi-Language Subtitles (`vf subtitle`)

VideoFactory's subtitle engine turns a plain-text script into timed `.srt` or `.ass` subtitles, converts and retimes existing files, and burns subtitles into a finished video with FFmpeg. It runs fully offline: no accounts, no credits, no GPU.

## 1. Write a script

One subtitle per line, in any language (UTF-8). Lines that start with `#` are comments.

```text
# film.txt
@title Seoul, 2049
안녕하세요, 여러분.
오늘은 서울의 밤하늘을 함께 보러 갑니다.

@at 0:12.5
@title(4) 부산, 1999
여기서부터는 두 번째 장면이에요.
```

| Directive | Meaning |
| --- | --- |
| `@at 12.5` / `@at 1:02.5` / `@at 0:01:02.5` | Start the next subtitle at this time, e.g. at a scene cut. It can't go back before the previous subtitle ends. |
| `@title Seoul, 2049` | A location title, top-left, from the current time for `--title-duration` seconds (default 3). It overlays the dialogue and doesn't move the timing. |
| `@title(4) Seoul` | The same, shown for 4 seconds. |
| `@pause 1.5` | Leave 1.5 seconds with no subtitle before the next line. |
| `@hold 4` | Show the next line for exactly 4 seconds instead of its reading time, e.g. for a line spoken slowly. |

A line that should begin with `#` or `@` as text gets a backslash in front: `\#1 in the charts`, `\@home`.

### Or keep the dialogue in a spreadsheet

`vf subtitle build` also reads a `.csv` or `.tsv` dialogue sheet (save it from Excel, Numbers or
Google Sheets). The header row needs a `text` column; `start`, `hold` and `kind` are optional, and
any other column, such as `speaker` or `notes`, is ignored:

| speaker | text | start | hold | kind |
| --- | --- | --- | --- | --- |
| | Seoul, 2049 | | 4 | title |
| Mina | 비가 그친 뒤에도 도시는 잠들지 않았다. | | | |
| Jun | 오늘 밤, 모든 것이 바뀐다. | 3.2 | 2.5 | |

`start` jumps to that time (like `@at`), `hold` keeps the line on screen that long (like `@hold`;
for a title, its duration) and `kind: title` makes a location title. Errors name the sheet row,
e.g. `Row 4: @at 1 is before the previous subtitle ends (6.000s)`. A `video.subtitle` step takes
a sheet as `inputs.subtitles` too.

To go the other way, `vf subtitle sheet film.ko.srt` writes `film.ko.csv` (columns `start`, `hold`,
`kind`, `text`) from any `.srt`, `.ass` or `.vtt`. Hand it to a translator, then run
`vf subtitle build film.en.csv` to get the translated subtitles with the same timing. Text that a
spreadsheet would treat as a formula (starting with `=`, `+`, `-` or `@`) gets a leading `'`,
which `build` removes. Export a dual-language file one language at a time.

For translation, `vf subtitle sheet film.ko.srt --translate` adds an empty `translation` column;
the translator fills it in and `vf subtitle build film.ko.csv --column translation --lang en`
makes the English file with the same timing (an empty cell is reported by row). Run
`vf subtitle check film.ko.csv --column translation` first to see which translated lines read
too fast for the original timing. To review two
languages side by side, `vf subtitle sheet film.ko.srt --with film.en.srt` fills the column from
the English file. In a manifest, one sheet can feed both languages:
`inputs: {subtitles: pair.csv, subtitles_top: pair.csv}` with `params: {sheet_column_top: translation}`.

Every other `vf subtitle` command (`check`, `stats`, `convert`, `merge`, `burn`, `mux`, ...) also
reads a sheet, timed at the default reading speed, so `vf subtitle check film.csv` lints a sheet
before you build it.

## 2. Build subtitles

```bash
vf subtitle build film.txt --lang ko                    # -> film.ko.srt next to the script
vf subtitle build film.txt --lang ko --format ass       # -> film.ko.ass (keeps location-title styling)
vf subtitle build film.txt --out subs/film.en.srt --cps 17 --max-width 42 --max-lines 2
```

Each line is wrapped and shown for its reading time:

- **Width-aware wrapping:** Korean, Japanese and Chinese characters count as two columns (`--max-width`, default 42). Two-line subtitles are balanced, Hangul words stay whole, Chinese and Japanese break between characters, and a line never starts with closing punctuation such as `。` or `,`.
- **Reading speed:** `--cps` is columns per second (default 17), so wide CJK text automatically gets more time. Durations are clamped by `--min-duration` / `--max-duration` (1 to 7 seconds), with `--gap` (0.12 s) between subtitles. Text longer than `--max-lines` lines is split across several subtitles.

> SRT has no styling, so location titles in an `.srt` file are plain subtitles. Use `--format ass` to keep them top-left.

## 3. Convert and retime

```bash
vf subtitle convert film.ko.srt                          # -> film.ko.ass
vf subtitle convert film.ko.ass --out film.ko.srt --shift -1.5   # 1.5 s earlier
vf subtitle convert film.ko.srt --max-cps 17             # warn about subtitles that read too fast
vf subtitle convert subs --to vtt --out-dir web           # a whole folder, keeping subfolders
vf subtitle convert film.ko.srt --plain --out film.ko.plain.srt   # no <i> tags or {\an7} positions
vf subtitle convert film.en.sdh.srt --strip-sdh --out film.en.srt  # drop [sounds], (LAUGHS), JOHN: labels
vf subtitle convert film.ko.srt --snap-fps 24 --out film.ko.24.srt  # every change on a frame boundary
vf subtitle convert film.en.srt --rewrap --out film.en.srt     # re-break lines wider than 42 columns
```

`--rewrap` (with `--max-width`, default 42, and `--max-lines`, default 2) re-breaks only the cues
that are too wide or have too many lines, into a balanced split; cues that already fit keep their
line breaks. Dialogue cues (one `-` line per speaker), cues with spaced tags such as
`<font color=...>` and cues too long for the line limit are left as they are, and each of the
last is named so you can shorten or split it.

ASS output takes `--width`/`--height` (the script's resolution, default 1920x1080) and `--font`. Font size and margins scale with the height.

Check finished files before delivery or in CI. `vf subtitle check` lists overlapping cues, cues
read faster than 20 columns per second, lines wider than 42 columns (Korean, Japanese and Chinese
characters count as 2), cues with more than 2 lines, and cues shown for under 0.7 s. It exits with
status 1 when any file has a problem; pass `0` to any limit to turn that check off. Add
`--video film.mp4` to also flag cues that start or end after the video does; `--video videos/`
matches each subtitle file to the video whose name it starts with (`ep1.ko.srt` -> `ep1.mp4`).

```bash
vf subtitle check film.ko.srt film.en.srt
vf subtitle check film.ko.srt --max-cps 17 --min-duration 0   # stricter speed, no flash check
vf subtitle check film.ko.srt --min-gap 0.083                 # also 2 frames (24 fps) between cues
vf subtitle check film.ko.srt --fps 24                        # every start and end on a frame
```

`vf subtitle build --lint` runs the same limits on new subtitles and writes nothing if any fail.

A project can keep its limits in `pyproject.toml`, so CI and everyone's machine check the same way
(options on the command line still win; `--config FILE` reads another file):

```toml
[tool.videofactory.subtitle-check]
max-cps = 17
min-gap = 0.083
fps = 24
```

`vf subtitle convert --rewrap` reads `max-width` and `max-lines` from the same table (`0` keeps
the default, `max-width = 1` is rejected), and `--lint` checks the full table. Options given on
the command line (`--max-width`, `--max-lines`, `--max-cps`) still win.

`vf subtitle fix film.ko.srt` repairs what it can without moving any start time and writes
`film.ko.fixed.srt`: a cue that runs into the next one ends `--gap` (0.12 s) before it, and a cue
that flashes by or reads too fast is held longer where the next cue leaves room. With `--min-gap 0.083`
it also trims cues that end less than that before the next one starts. It prints each
change and anything `check` would still report, such as a line that is simply too long. For an
`.srt` or `.vtt`, `--in-place` overwrites the file and keeps the original as `film.ko.srt.bak`
(nothing is written when no cue changes). A folder works too: `vf subtitle fix subs --in-place`
fixes every `.srt`/`.vtt` under it, and `vf subtitle fix subs --out-dir fixed` writes fixed copies
of every file, keeping names and subfolders (an `.ass` copy is rewritten with VideoFactory's styles).

In CI, `--format github` turns each problem into an annotation on the pull request, and
`--format json` prints one report (file, cue number, start time, line and message) for other
tools. Annotations point at the cue's timing line in `.srt`/`.vtt` and its `Dialogue:` line in `.ass`:

```yaml
# .github/workflows/subtitles.yml
name: subtitles
on:
  pull_request:
    paths: ["subs/**"]
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install -e .   # VideoFactory itself; in another repo, install it from its Git URL
      - run: vf subtitle check subs --format github   # a folder means every .srt/.ass/.vtt under it
```

### Fix sync and re-time after translating

```bash
vf subtitle sync film.ko.srt --at 10=11.5                     # everything 1.5 s later -> film.ko.synced.srt
vf subtitle sync film.ko.srt --at 0:10=0:10.4 --at 1:40=1:44.5  # also fixes drift (e.g. 25 vs 23.976 fps)
vf subtitle retime film.ko.srt --cps 15                       # keep starts, reset ends by reading speed
vf subtitle sync subs --at 10=11.5 --out-dir synced         # every language in a folder, same fix
```

`sync` takes one or two `NOW=SHOULD` points: where a subtitle starts now and where it should
start. Pick one line near the start and one near the end. `retime` keeps every start (the sync
points) and sets each end by the new text's reading time, never running into the next subtitle;
location titles keep their timing.

### Dual-language subtitles and a quick review

```bash
vf subtitle merge film.ko.srt film.en.srt            # -> film.ko.dual.srt: Korean bottom, English top
vf subtitle stats film.ko.dual.srt                    # cues, time span, reading speed, widest line
vf subtitle diff film.ko.srt film.ko.edited.srt      # which cues an edit changed (text, timing, added, removed)
```

In `.srt` the second language starts with the `{\an8}` tag (top-centre in VLC, mpv and libass); in
`.ass` it uses a `Top` style at 85% of the dialogue size. Location titles come from the first file.

### WebVTT for web players

Every command that reads or writes subtitles also takes `.vtt` (WebVTT, for HTML5 `<track>` and
most web players): `vf subtitle build film.txt --format vtt`, `vf subtitle convert film.ko.srt --out
film.ko.vtt`. Location titles use the `line:0 position:4% align:start` cue settings and a second
language `line:0`, so web players place them like the burned video.

## 4. Burn into the video

```bash
vf subtitle burn final.mp4 film.ko.ass --out final.ko.mp4 --font "Malgun Gothic"
```

- The subtitles are re-laid-out for the video's own resolution, burned in with libx264 (`--crf 18`, `--preset medium`), and every audio stream is copied untouched, so native 48 kHz clip audio stays as it is.
- `--font` must be installed. For Korean, Japanese or Chinese pick a CJK font: "Malgun Gothic" or "Yu Gothic" on Windows, "Apple SD Gothic Neo" or "Hiragino Sans" on macOS, "Noto Sans CJK KR/JP/SC" on Linux.
- Needs an FFmpeg build with libass (the `ass` filter); `vf subtitle burn` says so clearly when it is missing. Paths with drive letters, spaces or quotes work as-is.

## 5. Burn inside a manifest (`video.subtitle`)

A `video.subtitle` step (model `local:ffmpeg-subtitle`, free, offline) burns subtitles into any
video in the pipeline, such as the output of `video.assemble`. Give it the video in
`inputs.video` and exactly one source: `inputs.subtitles` (an `.srt`/`.ass` file or a `step:`
output) or an inline `params.script` written like the script in section 1. It returns the burned
MP4 first and a sidecar `.srt` second, and re-runs are cache hits.

```yaml
  - name: subtitled
    type: video.subtitle
    backend: local
    inputs:
      video: step:final_cut
    params:
      font: "Noto Sans CJK KR"   # also font_size, crf, preset, start, cps, max_width, ...
      script: |
        @title 서울, 2049년
        비가 그친 뒤에도 도시는 잠들지 않았다.
        @at 3.2
        오늘 밤, 모든 것이 바뀐다.
```

Add `lint: true` to the step's params to stop it before FFmpeg runs when the cues overlap or
break the `vf subtitle check` limits, or give your own limits, e.g.
`lint: {max_cps: 17, min_duration: 0}` (`0` turns a limit off). With two languages each one is
checked on its own and problems start with `params.lang` / `lang_top` (or `bottom` / `top`).
Add `fix: true` (or `fix: {gap: 0.2, min_duration: 1}`) to run `vf subtitle fix` on each
language first, so small overlaps and flash cues don't stop the step.
Add `rewrap: true` (or `rewrap: {max_width: 37, max_lines: 2}`) to re-break lines that are too
wide, as `vf subtitle convert --rewrap` does, before `fix` and `lint` run; `rewrap: true` uses the
default 42 columns / 2 lines (repeat custom limits here if `lint` uses tighter ones). Cues that
already fit keep their line breaks, and cues too long to fit, dialogue cues (`- ...`) and
spaced-tag cues stay unchanged.

Try it with `vf --workspace ./local/subs run examples/hello_subtitles.yaml`. In the sidecar
`.srt` (and any `.srt` VideoFactory writes), location titles start with the `{\an7}` tag, so VLC,
mpv and most players show them top-left too, and converting back to `.ass` keeps their style.

Check the look before a long burn: `vf subtitle preview film.mp4 film.ko.dual.srt` writes
`film.preview.png`, one frame at the middle of the first subtitle (or `--at 1:02.5`), with the same
font options as `burn`.

A `video.subtitle` step can burn two languages at once: add `inputs.subtitles_top` or
`params.script_top` for the second language, shown top-centre.
With `params.mode: soft` (and `params.lang`, plus `params.lang_top` for a second language) the step adds selectable MKV tracks instead of burning.

### Soft subtitles (selectable tracks)

```bash
vf subtitle mux film.mp4 film.ko.srt film.en.vtt            # -> film.subs.mkv, languages from the names
vf subtitle mux film.mp4 a.srt b.srt --lang ko --lang en --out film.subs.mp4
vf subtitle extract film.subs.mkv --list                     # 0: kor (subrip), 1: eng (subrip)
vf subtitle extract film.subs.mkv --track 1 --out film.en.srt
```

`mux` adds tracks without re-encoding (video and audio are copied) and makes the first one the
default. MKV keeps ASS styling; MP4 text tracks are plain and can't show two subtitles at once,
so a location title that overlaps dialogue is cut short there. Containers can add a few
milliseconds of offset to extracted times.

## Python API

Everything is available from `videofactory.subtitles` (pure Python) and `videofactory.subtitle_burn` (FFmpeg):

```python
from videofactory.subtitles import parse_script, write_subtitles
from videofactory.subtitle_burn import burn_subtitles

cues = parse_script(open("film.txt", encoding="utf-8").read(), cps=17)
write_subtitles(cues, "film.ko.ass", width=1920, height=1080, font="Malgun Gothic")
burn_subtitles("final.mp4", "film.ko.ass", "final.ko.mp4", font="Malgun Gothic")
```

Other helpers: `rewrap_cues`, `strip_sdh`, `snap_cues`, `plain_cues`, `visible_text`, `parse_sheet` / `sheet_to_script` / `cues_to_sheet` (dialogue sheets), `auto_time`, `wrap_text`, `text_width`, `location_title`, `shift_cues`, `validate_cues`, `parse_srt`/`to_srt`, `parse_ass`/`to_ass`, `read_subtitles`.
