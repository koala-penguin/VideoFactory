# Subtitle Delivery Checklist

A start-to-finish path for shipping a film with Korean and English subtitles, using only
`vf subtitle` commands, FFmpeg and a spreadsheet. Every step runs offline. The reference for each
command is in [SUBTITLES.md](SUBTITLES.md) and [CLI.md](CLI.md).

## 1. Write and time the original

```bash
vf subtitle build film.txt --lang ko            # -> film.ko.srt, timed by reading speed
vf subtitle check film.ko.srt                   # overlaps, speed, width, lines, flash cues
vf subtitle fix film.ko.srt --in-place          # trims overlaps, holds flash cues; keeps film.ko.srt.bak
```

Fix what `fix` reports as `still:` by hand (usually a line that is too long), then run `check`
again until it prints `OK`.

## 2. Translate in a spreadsheet

```bash
vf subtitle sheet film.ko.srt --translate       # -> film.ko.csv with an empty translation column
```

Send `film.ko.csv` to the translator. It opens in Excel, Numbers or Google Sheets; they fill the
`translation` column and leave `start`, `hold` and `kind` alone. When it comes back:

```bash
vf subtitle check film.ko.csv --column translation      # which lines read too fast in English?
vf subtitle build film.ko.csv --column translation --lang en --out film.en.srt
```

An empty translation cell stops the build and names its row. To review two finished languages side
by side, `vf subtitle sheet film.ko.srt --with film.en.srt` puts them in one sheet.

## 3. Check against the picture

```bash
vf subtitle check film.ko.srt film.en.srt --video final.mp4   # also flags cues past the video's end
vf subtitle preview final.mp4 film.ko.srt --at 12.5           # one burned-in frame to eyeball
vf subtitle stats film.ko.srt film.en.srt                     # counts, on-screen time, fastest cues
```

## 4. Deliver

Pick what the platform wants:

```bash
vf subtitle burn final.mp4 film.ko.srt --out final.ko.mp4 --font "Noto Sans CJK KR"   # open captions
vf subtitle merge film.ko.srt film.en.srt                     # one dual-language file (English on top)
vf subtitle mux final.mp4 film.ko.srt film.en.srt             # selectable tracks, no re-encode
vf subtitle convert film.en.srt --to vtt                      # WebVTT for web players
```

In a manifest, the `video.subtitle` step does the same with `params.mode: burn` or `soft`, can read
the translator's sheet directly (`inputs.subtitles: film.ko.csv`, `params.sheet_column_top: translation`)
and can run the fixes and checks before FFmpeg (`params.fix: true`, `params.lint: true`). See
`examples/hello_soft_subtitles.yaml`.

## 5. Keep it checked

Add the workflow from SUBTITLES.md (section 3) so every pull request that touches subtitles runs
`vf subtitle check subs --format github`, which marks each problem on the changed file and line.
