"""`vf subtitle` command group: build, check, fix, translate, convert, retime, burn and mux subtitles."""

from __future__ import annotations

import json
import math
import re
import shutil
import tomllib
from pathlib import Path
from typing import Any

import click

from .subtitle_burn import (
    X264_PRESETS,
    BurnError,
    burn_subtitles,
    extract_subtitles,
    mux_subtitles,
    preview_frame,
    subtitle_tracks,
    video_duration,
)
from .subtitles import (
    DEFAULT_CPS,
    DEFAULT_MAX_LINES,
    DEFAULT_MAX_WIDTH,
    LINT_DEFAULTS,
    Cue,
    SHEET_SUFFIXES,
    SUBTITLE_SUFFIXES,
    SubtitleError,
    cues_to_sheet,
    diff_cues,
    fix_cues,
    lint_cues,
    merge_dual,
    parse_script,
    parse_sheet,
    parse_time,
    format_srt_time,
    plain_cues,
    read_subtitles,
    retime_cues,
    rewrap_cues,
    shift_cues,
    snap_cues,
    stretch_cues,
    strip_sdh,
    subtitle_stats,
    text_width,
    validate_cues,
    write_subtitles,
)

_LANG_OK = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")


def default_output_path(source: Path, fmt: str, lang: str | None) -> Path:
    """``film.txt`` + ``ko`` + ``srt`` -> ``film.ko.srt`` next to the source."""
    if lang is not None and (not lang or not set(lang) <= _LANG_OK):
        raise click.BadParameter("use a language tag such as en, ko, ja or zh-Hant", param_hint="--lang")
    suffix = f".{lang}.{fmt}" if lang else f".{fmt}"
    return source.with_name(source.stem + suffix)


def read_script_lines(path: Path) -> list[str]:
    """Script lines for auto-timing: one subtitle per non-blank line; ``#`` starts a comment line."""
    text = path.read_text(encoding="utf-8-sig")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def _ass_options(fmt: str, width: int, height: int, font: str) -> dict[str, object]:
    return {"width": width, "height": height, "font": font} if fmt == "ass" else {}


def _write(cues: list[Cue], out: Path, fmt: str, width: int, height: int, font: str, max_cps: float | None) -> None:
    for warning in validate_cues(cues, max_cps=max_cps):
        click.echo(f"warning: {warning}", err=True)
    try:
        write_subtitles(cues, out, **_ass_options(fmt, width, height, font))
    except SubtitleError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Wrote {len(cues)} cues: {out}")


def _format_of(out: Path | None, fmt: str | None, default: str) -> str:
    if fmt:
        return fmt
    if out is not None and out.suffix.lower() in SUBTITLE_SUFFIXES:
        return out.suffix.lower()[1:]
    return default


_common_ass = [
    click.option("--width", default=1920, show_default=True, type=click.IntRange(min=16), help="ASS PlayResX."),
    click.option("--height", default=1080, show_default=True, type=click.IntRange(min=16), help="ASS PlayResY."),
    click.option("--font", default="Arial", show_default=True, help="ASS font (pick a CJK font for Korean/Japanese/Chinese)."),
]


def _with_ass_options(func):  # type: ignore[no-untyped-def]
    for option in reversed(_common_ass):
        func = option(func)
    return func


@click.group("subtitle")
def subtitle() -> None:
    """Multi-language subtitles: build, check and fix, translate via sheets, convert, burn and mux.

    Files may be .srt, .ass, .vtt or a .csv/.tsv dialogue sheet. See docs/SUBTITLES.md and
    docs/SUBTITLE_DELIVERY.md.
    """


@subtitle.command("build")
@click.argument("script", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--out", "out_file", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Output file (.srt, .ass or .vtt). Defaults to SCRIPT's name with the language and format suffix.")
@click.option("--format", "fmt", type=click.Choice(["srt", "ass", "vtt"]), default=None, help="Output format (default: from --out, else srt).")
@click.option("--lang", default=None, help="Language tag for the default file name, e.g. ko -> film.ko.srt.")
@click.option("--start", default=0.0, show_default=True, type=click.FloatRange(min=0), help="First cue start (seconds).")
@click.option("--cps", default=DEFAULT_CPS, show_default=True, type=click.FloatRange(min=0, min_open=True),
              help="Reading speed in columns/second (a wide CJK character counts as 2).")
@click.option("--min-duration", default=1.0, show_default=True, type=float)
@click.option("--max-duration", default=7.0, show_default=True, type=float)
@click.option("--gap", default=0.12, show_default=True, type=click.FloatRange(min=0))
@click.option("--title-duration", default=3.0, show_default=True, type=click.FloatRange(min=0, min_open=True),
              help="Seconds an @title location title stays on screen.")
@click.option("--max-width", default=DEFAULT_MAX_WIDTH, show_default=True, type=click.IntRange(min=2), help="Columns per line.")
@click.option("--max-lines", default=DEFAULT_MAX_LINES, show_default=True, type=click.IntRange(min=1), help="Lines per cue.")
@click.option("--lint", is_flag=True,
              help="Run the `vf subtitle check` limits on the result and write nothing if any fail.")
@click.option("--column", default="text", show_default=True,
              help="For a .csv/.tsv sheet: the column that holds the subtitle text, e.g. translation.")
@_with_ass_options
def subtitle_build(
    script: Path,
    out_file: Path | None,
    fmt: str | None,
    lang: str | None,
    start: float,
    cps: float,
    min_duration: float,
    max_duration: float,
    gap: float,
    title_duration: float,
    max_width: int,
    max_lines: int,
    lint: bool,
    column: str,
    width: int,
    height: int,
    font: str,
) -> None:
    """Time a plain-text SCRIPT by reading speed.

    One subtitle per line; '#' starts a comment; '@at 12.5' jumps to a time (e.g. a scene cut);
    '@title Seoul, 2049' or '@title(4) Seoul' adds a top-left location title; '@pause 1.5' leaves
    a silent gap; '@hold 4' shows the next line for exactly 4 seconds. Start a line with '\\#' or
    '\\@' to show a literal '#' or '@'.

    A .csv or .tsv SCRIPT is read as a dialogue sheet: a header row with a 'text' column and
    optional 'start', 'hold' and 'kind' (line or title) columns; other columns are ignored.
    """
    fmt = _format_of(out_file, fmt, "srt")
    out = out_file or default_output_path(script, fmt, lang)
    if out.suffix.lower() != f".{fmt}":
        raise click.BadParameter(f"output {out.name} does not end in .{fmt}", param_hint="--out")
    if out.resolve() == script.resolve():
        raise click.BadParameter("output would overwrite the script; pass a different --out", param_hint="--out")
    try:
        text = script.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise click.ClickException(f"{script}: not UTF-8 text ({exc.reason})") from exc
    options: dict[str, float] = {
        "start": start, "title_duration": title_duration, "cps": cps, "min_duration": min_duration,
        "max_duration": max_duration, "gap": gap, "max_width": max_width, "max_lines": max_lines,
    }
    delimiter = SHEET_SUFFIXES.get(script.suffix.lower())
    try:
        if delimiter is None and column != "text":
            raise click.BadParameter("only a .csv or .tsv sheet has columns", param_hint="--column")
        cues = parse_script(text, **options) if delimiter is None else parse_sheet(text, delimiter, column, **options)
    except SubtitleError as exc:
        raise click.ClickException(f"{script}: {exc}") from exc
    if not cues:
        raise click.ClickException(f"No subtitle lines in {script}")
    if lint:
        problems = lint_cues(cues, max_width=max_width, max_lines=max_lines)
        for problem in problems:
            click.echo(f"{script}: {problem}", err=True)
        if problems:
            raise click.ClickException(f"{len(problems)} lint problem(s); nothing written")
    _write(cues, out, fmt, width, height, font, max_cps=None)


def _convert_limits(
    ctx: click.Context, config_file: Path | None, rewrap: bool, lint: bool,
    max_width: int, max_lines: int, max_cps: float | None = None,
) -> tuple[int, int, dict[str, float]]:
    """The --rewrap width and line count and the --lint limits for ``convert``: the project's
    ``[tool.videofactory.subtitle-check]`` values, except where CLI options were given."""
    lint_limits: dict[str, float] = {"max_width": max_width, "max_lines": max_lines}
    cli_cps = lint and max_cps is not None and ctx.get_parameter_source("max_cps") != click.core.ParameterSource.DEFAULT
    if cli_cps and max_cps is not None:
        lint_limits["max_cps"] = max_cps
    if not (rewrap or lint):
        return max_width, max_lines, lint_limits
    source, configured = _check_config(config_file)
    applied: dict[str, float] = {}
    for key, value in configured.items():
        if key == "max_cps":
            if not lint or cli_cps:
                continue
        elif key in ("max_width", "max_lines"):
            if ctx.get_parameter_source(key) != click.core.ParameterSource.DEFAULT:
                continue
            if rewrap and key == "max_width" and value == 1:
                raise click.ClickException(
                    f"{source}: max-width must be 2 or more (or 0 to turn off) for --rewrap"
                )
            if rewrap and value >= (2 if key == "max_width" else 1):  # 0 turns a check off; rewrap keeps its default
                if key == "max_width":
                    max_width = int(value)
                else:
                    max_lines = int(value)
            elif not lint:
                continue
        elif not lint:
            continue
        applied[key] = value
        lint_limits[key] = value
    if applied:
        shown = ", ".join(f"{k.replace('_', '-')} {v:g}" for k, v in applied.items())
        click.echo(f"Limits from {source}: {shown}", err=True)
    return max_width, max_lines, lint_limits


def _rewrap_and_report(cues: list[Cue], path: Path, max_width: int, max_lines: int) -> list[Cue]:
    """Run ``rewrap_cues`` and say how many cues changed and which still don't fit."""
    new = rewrap_cues(cues, max_width=max_width, max_lines=max_lines)
    changed = sum(a.text != b.text for a, b in zip(cues, new, strict=True))
    click.echo(f"{path}: re-wrapped {changed} cue(s) to {max_lines} line(s) of {max_width} columns", err=True)
    for index, cue in enumerate(new, start=1):
        lines = cue.text.splitlines()
        if len(lines) > max_lines or any(text_width(line) > max_width for line in lines):
            click.echo(f"{path}: cue {index} ({format_srt_time(cue.start)}) still doesn't fit; shorten or split it",
                       err=True)
    return new


@subtitle.command("convert")
@click.argument("source", type=click.Path(exists=True, path_type=Path))
@click.option("--out", "out_file", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Output file (.srt, .ass or .vtt). Defaults to SOURCE with the other format's suffix.")
@click.option("--to", "to_fmt", type=click.Choice(["srt", "ass", "vtt"]), default=None,
              help="Output format by name; needed when SOURCE is a folder.")
@click.option("--out-dir", type=click.Path(file_okay=False, path_type=Path), default=None,
              help="For a folder SOURCE: where to write (default: next to each file, keeping subfolders).")
@click.option("--shift", default=0.0, show_default=True, type=float, help="Move every cue by this many seconds (negative = earlier).")
@click.option("--max-cps", default=None, type=click.FloatRange(min=0, min_open=True), help="Warn about cues read faster than this.")
@click.option("--lint", is_flag=True,
              help="Run the `vf subtitle check` limits on the result and write nothing if any fail.")
@click.option("--plain", is_flag=True,
              help="Drop styling: <i>/<font> tags and title/top positions (for platforms that reject them).")
@click.option("--strip-sdh", "strip_sdh_notes", is_flag=True,
              help="Remove hearing-impaired notes: [sounds], (LAUGHS), speaker labels like JOHN: and music-only lines.")
@click.option("--snap-fps", type=click.FloatRange(min=1, max=240), default=None,
              help="Move every start and end to the nearest frame at this rate, e.g. 24, 25 or 23.976.")
@click.option("--rewrap", is_flag=True,
              help="Re-break the lines of cues wider than --max-width or longer than --max-lines; cues that fit stay as they are.")
@click.option("--max-width", default=int(LINT_DEFAULTS["max_width"]), show_default=True, type=click.IntRange(min=2),
              help="With --rewrap or --lint: widest line in columns (CJK characters count 2).")
@click.option("--max-lines", default=int(LINT_DEFAULTS["max_lines"]), show_default=True, type=click.IntRange(min=1),
              help="With --rewrap or --lint: most lines per cue.")
@click.option("--config", "config_file", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None,
              help="With --rewrap or --lint: pyproject.toml whose [tool.videofactory.subtitle-check] table sets "
                   "the limits (default: the nearest pyproject.toml from the current folder up).")
@_with_ass_options
@click.pass_context
def subtitle_convert(
    ctx: click.Context,
    source: Path,
    out_file: Path | None,
    to_fmt: str | None,
    out_dir: Path | None,
    shift: float,
    max_cps: float | None,
    lint: bool,
    plain: bool,
    strip_sdh_notes: bool,
    snap_fps: float | None,
    rewrap: bool,
    max_width: int,
    max_lines: int,
    config_file: Path | None,
    width: int,
    height: int,
    font: str,
) -> None:
    """Convert SOURCE between .srt, .ass and .vtt, optionally shifting all cues in time.

    SOURCE may be a folder: every .srt/.ass/.vtt under it that isn't already in the --to format is
    converted, next to the original or under --out-dir with the same subfolders.

    --rewrap and --lint use [tool.videofactory.subtitle-check] limits in pyproject.toml as
    `vf subtitle check` does; options given on the command line still win.
    """
    if not math.isfinite(shift):
        raise click.BadParameter("must be a finite number of seconds", param_hint="--shift")
    if config_file is not None and not (rewrap or lint):
        raise click.BadParameter("only --rewrap and --lint use the limits in it", param_hint="--config")
    if source.is_dir():
        if to_fmt is None:
            raise click.BadParameter("say which format to write, e.g. --to vtt", param_hint="--to")
        if out_file is not None:
            raise click.BadParameter("use --out-dir for a folder", param_hint="--out")
        max_width, max_lines, lint_limits = _convert_limits(
            ctx, config_file, rewrap, lint, max_width, max_lines, max_cps
        )
        done = 0
        for path in _expand_folders((source,)):
            if path.suffix.lower() == f".{to_fmt}":
                continue
            rel = path.relative_to(source).with_suffix(f".{to_fmt}")
            target = (out_dir / rel) if out_dir is not None else path.with_suffix(f".{to_fmt}")
            target.parent.mkdir(parents=True, exist_ok=True)
            cues = _read_or_fail(path)
            if shift:
                cues = shift_cues(cues, shift)
            if strip_sdh_notes:
                cues = strip_sdh(cues)
            if plain:
                cues = plain_cues(cues)
            if snap_fps:
                cues = snap_cues(cues, snap_fps)
            if rewrap:
                cues = _rewrap_and_report(cues, path, max_width, max_lines)
            if lint:
                problems = lint_cues(cues, **lint_limits)
                for problem in problems:
                    click.echo(f"{path}: {problem}", err=True)
                if problems:
                    raise click.ClickException(f"{path}: {len(problems)} lint problem(s); stopped before writing it")
            _write(cues, target, to_fmt, width, height, font, max_cps=max_cps)
            done += 1
        click.echo(f"Converted {done} file(s) to .{to_fmt}")
        return
    if out_dir is not None:
        raise click.BadParameter("--out-dir is for a folder SOURCE; use --out", param_hint="--out-dir")
    if out_file is None and to_fmt is not None:
        out_file = source.with_suffix(f".{to_fmt}")
    elif out_file is not None and to_fmt is not None and out_file.suffix.lower() != f".{to_fmt}":
        raise click.BadParameter(f"output {out_file.name} does not end in .{to_fmt}", param_hint="--out")
    try:
        cues = read_subtitles(source)
    except (SubtitleError, UnicodeDecodeError) as exc:
        raise click.ClickException(f"{source}: {exc}") from exc
    if out_file is None:
        other = "ass" if source.suffix.lower() == ".srt" else "srt"
        out_file = source.with_suffix(f".{other}")
    fmt = out_file.suffix.lower()[1:]
    if f".{fmt}" not in SUBTITLE_SUFFIXES:
        raise click.BadParameter("output must end in .srt, .ass or .vtt", param_hint="--out")
    changes = shift != 0 or plain or snap_fps or strip_sdh_notes or rewrap
    if out_file.resolve() == source.resolve() and not changes:
        raise click.BadParameter("output is the same file as the input", param_hint="--out")
    max_width, max_lines, lint_limits = _convert_limits(
        ctx, config_file, rewrap, lint, max_width, max_lines, max_cps
    )
    if shift:
        cues = shift_cues(cues, shift)
    if strip_sdh_notes:
        cues = strip_sdh(cues)
    if plain:
        cues = plain_cues(cues)
    if snap_fps:
        cues = snap_cues(cues, snap_fps)
    if rewrap:
        cues = _rewrap_and_report(cues, source, max_width, max_lines)
    if lint:
        problems = lint_cues(cues, **lint_limits)
        for problem in problems:
            click.echo(f"{source}: {problem}", err=True)
        if problems:
            raise click.ClickException(f"{len(problems)} lint problem(s); nothing written")
    _write(cues, out_file, fmt, width, height, font, max_cps=max_cps)


@subtitle.command("check")
@click.argument("files", nargs=-1, required=True, type=click.Path(exists=True, path_type=Path))
@click.option("--max-cps", default=LINT_DEFAULTS["max_cps"], show_default=True, type=click.FloatRange(min=0),
              help="Reading speed limit in columns/s (CJK characters count 2); 0 turns it off.")
@click.option("--max-width", default=int(LINT_DEFAULTS["max_width"]), show_default=True, type=click.IntRange(min=0),
              help="Widest allowed line in columns; 0 turns it off.")
@click.option("--max-lines", default=int(LINT_DEFAULTS["max_lines"]), show_default=True, type=click.IntRange(min=0),
              help="Most lines per cue; 0 turns it off.")
@click.option("--min-duration", default=LINT_DEFAULTS["min_duration"], show_default=True, type=click.FloatRange(min=0),
              help="Shortest time on screen in seconds; 0 turns it off.")
@click.option("--min-gap", default=LINT_DEFAULTS["min_gap"], show_default=True, type=click.FloatRange(min=0),
              help="Shortest gap between two cues in seconds, e.g. 0.083 (2 frames at 24 fps); 0 turns it off.")
@click.option("--fps", default=LINT_DEFAULTS["fps"], show_default=True, type=click.FloatRange(min=0, max=240),
              help="Flag starts and ends that aren't on a frame at this rate (fix with convert --snap-fps); 0 turns it off.")
@click.option("--video", type=click.Path(exists=True, path_type=Path), default=None,
              help="Also flag cues that run past the end of this video. A folder matches each file to the "
                   "video with the same name start (film.ko.srt -> film.mp4).")
@click.option("--format", "out_format", type=click.Choice(["text", "json", "github"]), default="text",
              show_default=True,
              help="json: one report for all FILES; github: workflow-command annotations for GitHub Actions.")
@click.option("--column", default="text", show_default=True,
              help="For .csv/.tsv sheets: the column to check, e.g. translation (does it read in the same time?).")
@click.option("--config", "config_file", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None,
              help="pyproject.toml whose [tool.videofactory.subtitle-check] table sets the limits "
                   "(default: the nearest pyproject.toml from the current folder up).")
@click.pass_context
def subtitle_check(
    ctx: click.Context, files: tuple[Path, ...], max_cps: float, max_width: int, max_lines: int,
    min_duration: float, min_gap: float, fps: float, video: Path | None, out_format: str, column: str,
    config_file: Path | None,
) -> None:
    """Lint subtitle FILES: overlaps, reading speed, line width, line count and flash cues.

    FILES may be .srt, .ass, .vtt or a .csv/.tsv dialogue sheet (timed at the default reading
    speed, as `vf subtitle build` would).

    Exits with status 1 when any file has a problem, so it can guard a CI job. With --video, cues
    that start or end after the video's end are flagged too. `--format github` prints each problem
    as an error annotation, shown on the pull request's changed files. A folder stands for every
    .srt, .ass and .vtt file under it.

    A project can keep its limits in pyproject.toml, so CI and everyone's machine check the same
    way; options given on the command line still win:

    \b
    [tool.videofactory.subtitle-check]
    max-cps = 17
    min-gap = 0.083
    fps = 24
    """
    limits = {"max_cps": max_cps, "max_width": max_width, "max_lines": max_lines,
              "min_duration": min_duration, "min_gap": min_gap, "fps": fps}
    source, configured = _check_config(config_file)
    applied: dict[str, float] = {}
    for key, value in configured.items():
        if ctx.get_parameter_source(key) == click.core.ParameterSource.DEFAULT:
            limits[key] = value
            applied[key] = value
    if applied and out_format == "text":
        click.echo(f"Limits from {source}: " + ", ".join(f"{k.replace('_', '-')} {v:g}" for k, v in applied.items()), err=True)
    max_cps, max_width, max_lines = limits["max_cps"], int(limits["max_width"]), int(limits["max_lines"])
    min_duration, min_gap, fps = limits["min_duration"], limits["min_gap"], limits["fps"]
    files = _expand_folders(files)
    failed = 0
    lengths: dict[Path, float] = {}
    clips = _video_files(video) if video is not None else []
    report: list[dict[str, object]] = []
    for path in files:
        try:
            delimiter = SHEET_SUFFIXES.get(path.suffix.lower())
            if delimiter is not None:
                cues = parse_sheet(path.read_text(encoding="utf-8-sig"), delimiter, column)
            else:
                cues = read_subtitles(path)
        except (SubtitleError, UnicodeDecodeError) as exc:
            _report_problems(out_format, report, path, [], [f"error: {exc}"], 0)
            failed += 1
            continue
        try:
            problems = lint_cues(
                cues, max_cps=max_cps, max_width=max_width, max_lines=max_lines, min_duration=min_duration,
                min_gap=min_gap, fps=fps,
            )
        except SubtitleError as exc:
            raise click.ClickException(str(exc)) from exc
        if not cues:
            problems.append("no cues")
        clip = _matching_video(path, video, clips) if video is not None else None
        if video is not None and clip is None:
            problems.append(f"no video in {video} matches this file's name")
        if clip is not None:
            if clip not in lengths:
                try:
                    lengths[clip] = video_duration(clip)
                except BurnError as exc:
                    raise click.ClickException(str(exc)) from exc
            length = lengths[clip]
            for index, cue in enumerate(cues, start=1):
                if cue.start >= length:
                    problems.append(f"Cue {index} starts at {cue.start:.3f}s, after the video ends ({length:.3f}s)")
                elif cue.end > length + 0.05:
                    problems.append(f"Cue {index} ends at {cue.end:.3f}s, after the video ends ({length:.3f}s)")
        _report_problems(out_format, report, path, cues, problems, len(cues))
        if problems:
            failed += 1
    if out_format == "json":
        click.echo(json.dumps({"ok": not failed, "files": report}, indent=2, ensure_ascii=False))
    if failed:
        raise SystemExit(1)


_CUE_REF = re.compile(r"^Cue (\d+)")
_CONFIG_TABLE = ("tool", "videofactory", "subtitle-check")


def _check_config(config_file: Path | None) -> tuple[Path | None, dict[str, float]]:
    """Limits from ``[tool.videofactory.subtitle-check]`` in ``config_file`` or the nearest
    pyproject.toml from the current folder up; keys use dashes (``max-cps``) like the options."""
    if config_file is None:
        here = Path.cwd().resolve()
        config_file = next((d / "pyproject.toml" for d in (here, *here.parents) if (d / "pyproject.toml").is_file()), None)
        if config_file is None:
            return None, {}
    try:
        data = tomllib.loads(config_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise click.ClickException(f"{config_file}: can't read it as TOML ({exc})") from exc
    table: Any = data
    for key in _CONFIG_TABLE:
        table = table.get(key, {}) if isinstance(table, dict) else {}
    if not isinstance(table, dict):
        raise click.ClickException(f"{config_file}: [{'.'.join(_CONFIG_TABLE)}] must be a table")
    out: dict[str, float] = {}
    for raw, value in table.items():
        key = str(raw).replace("-", "_")
        if key not in LINT_DEFAULTS:
            known = ", ".join(k.replace("_", "-") for k in LINT_DEFAULTS)
            raise click.ClickException(f"{config_file}: unknown subtitle-check setting {raw!r} (known: {known})")
        if key in out:
            raise click.ClickException(f"{config_file}: duplicate subtitle-check setting {raw!r}")
        whole = key in ("max_width", "max_lines")
        if (
            isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            or value < 0 or (whole and not isinstance(value, int))
        ):
            kind = "a whole number" if whole else "a number"
            raise click.ClickException(f"{config_file}: {raw} must be {kind} of 0 or more")
        if key == "fps" and value > 240:  # same range as --fps
            raise click.ClickException(f"{config_file}: {raw} must be 240 or less")
        out[key] = value
    return config_file, out
_CHECKED_IN_FOLDERS = (".srt", ".ass", ".ssa", ".vtt")


def _expand_folders(paths: tuple[Path, ...]) -> tuple[Path, ...]:
    """Files as given; a folder becomes its subtitle files (recursively, sorted)."""
    out: list[Path] = []
    for path in paths:
        if path.is_dir():
            found = sorted(p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in _CHECKED_IN_FOLDERS)
            if not found:
                raise click.ClickException(f"{path}: no .srt, .ass or .vtt files in this folder")
            out += found
        else:
            out.append(path)
    return tuple(out)


def cue_line_numbers(path: Path, count: int) -> list[int] | None:
    """The line where each cue starts in an .srt/.vtt (its timing line) or .ass (its Dialogue line).

    Returns None when the file's cue lines don't match the ``count`` parsed cues one to one (for
    example a sheet, or an SRT block the reader skipped), so no line is ever guessed.
    """
    ext = path.suffix.lower()
    if ext not in (".srt", ".vtt", ".ass", ".ssa"):
        return None
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    if ext in (".ass", ".ssa"):
        found = [n for n, line in enumerate(lines, start=1) if line.lstrip().lower().startswith("dialogue:")]
    else:
        found = [n for n, line in enumerate(lines, start=1) if "-->" in line]
    return found if len(found) == count else None


def _gh_escape(text: str, *, prop: bool = False) -> str:
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return text.replace(":", "%3A").replace(",", "%2C") if prop else text


def _report_problems(
    out_format: str, report: list[dict[str, object]], path: Path, cues: list[Cue], problems: list[str], count: int
) -> None:
    """Print one file's check result as text or a GitHub annotation, or add it to the JSON report."""
    items = []
    line_of = cue_line_numbers(path, len(cues)) if cues else None
    for problem in problems:
        match = _CUE_REF.match(problem)
        index = int(match.group(1)) if match else None
        known = index is not None and 0 < index <= len(cues)
        start = cues[index - 1].start if known else None
        line = line_of[index - 1] if known and line_of else None
        items.append({"cue": index, "start": start, "line": line, "message": problem})
    if out_format == "json":
        report.append({"file": str(path), "cues": count, "problems": items})
        return
    for item in items:
        if out_format == "github":
            at = f" (at {item['start']:.3f}s)" if item["start"] is not None else ""
            where = f",line={item['line']}" if item["line"] is not None else ""
            click.echo(f"::error file={_gh_escape(str(path), prop=True)}{where},title=Subtitle check::"
                       f"{_gh_escape(str(item['message']) + at)}")
        else:
            click.echo(f"{path}: {item['message']}", err=str(item["message"]).startswith("error: "))
    if not items and out_format == "text":
        click.echo(f"{path}: OK ({count} cues)")


def _derived_output(source: Path, out_file: Path | None, tag: str) -> tuple[Path, str]:
    out = out_file or source.with_name(f"{source.stem}.{tag}{source.suffix}")
    fmt = out.suffix.lower()[1:]
    if f".{fmt}" not in SUBTITLE_SUFFIXES:
        raise click.BadParameter("output must end in .srt, .ass or .vtt", param_hint="--out")
    if out.resolve() == source.resolve():
        raise click.BadParameter("output is the same file as the input", param_hint="--out")
    return out, fmt


_VIDEO_SUFFIXES = (".mp4", ".mkv", ".mov", ".m4v", ".webm", ".avi")


def _video_files(video: Path) -> list[Path]:
    """``video`` itself, or every video file under a folder (walked once per command)."""
    if not video.is_dir():
        return [video]
    return sorted(p for p in video.rglob("*") if p.is_file() and p.suffix.lower() in _VIDEO_SUFFIXES)


def _matching_video(subs: Path, video: Path, clips: list[Path]) -> Path | None:
    """``video`` itself, or for a folder the clip whose stem starts ``subs``'s name the longest
    (``film.ko.srt`` and ``film.en.vtt`` both match ``film.mp4``; ``film2.ko.srt`` does not)."""
    if not video.is_dir():
        return video
    best: Path | None = None
    for clip in clips:
        if subs.name.startswith(clip.stem + ".") and (best is None or len(clip.stem) > len(best.stem)):
            best = clip
    return best


def _as_writable(path: Path) -> Path:
    """Legacy .ssa files are written back as .ass (VideoFactory writes .srt, .ass and .vtt)."""
    return path.with_suffix(".ass") if path.suffix.lower() == ".ssa" else path


def _folder_or_file_outputs(
    source: Path, out_file: Path | None, out_dir: Path | None, tag: str
) -> list[tuple[Path, Path, str]]:
    """(input, output, format) for a file (``--out`` or SOURCE.tag.ext) or a folder (``--out-dir``)."""
    if source.is_dir():
        if out_file is not None:
            raise click.BadParameter("use --out-dir for a folder", param_hint="--out")
        if out_dir is None:
            raise click.BadParameter("a folder needs --out-dir, e.g. --out-dir synced", param_hint="--out-dir")
        if out_dir.resolve() == source.resolve():
            raise click.BadParameter("--out-dir must be another folder than SOURCE", param_hint="--out-dir")
        pairs = []
        for path in _expand_folders((source,)):
            target = _as_writable(out_dir / path.relative_to(source))
            target.parent.mkdir(parents=True, exist_ok=True)
            pairs.append((path, target, target.suffix.lower()[1:]))
        return pairs
    if out_dir is not None:
        raise click.BadParameter("--out-dir is for a folder SOURCE; use --out", param_hint="--out-dir")
    out, fmt = _derived_output(source, out_file, tag)
    return [(source, out, fmt)]


def _read_or_fail(source: Path) -> list[Cue]:
    try:
        return read_subtitles(source)
    except (SubtitleError, UnicodeDecodeError) as exc:
        raise click.ClickException(f"{source}: {exc}") from exc


@subtitle.command("fix")
@click.argument("source", type=click.Path(exists=True, path_type=Path))
@click.option("--out", "out_file", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Output file (default: SOURCE with .fixed before the extension).")
@click.option("--in-place", is_flag=True,
              help="Overwrite an .srt or .vtt SOURCE, keeping the original as SOURCE.bak (nothing is written if no cue changes).")
@click.option("--out-dir", type=click.Path(file_okay=False, path_type=Path), default=None,
              help="For a folder SOURCE: write fixed copies here, keeping names and subfolders.")
@click.option("--gap", default=0.12, show_default=True, type=click.FloatRange(min=0),
              help="Seconds left between a trimmed cue and the next one.")
@click.option("--min-duration", default=LINT_DEFAULTS["min_duration"], show_default=True, type=click.FloatRange(min=0),
              help="Hold cues at least this long where there's room; 0 turns it off.")
@click.option("--max-cps", default=LINT_DEFAULTS["max_cps"], show_default=True, type=click.FloatRange(min=0),
              help="Hold fast cues long enough to read at this speed where there's room; 0 turns it off.")
@click.option("--min-gap", default=0.0, show_default=True, type=click.FloatRange(min=0),
              help="Trim cues that end less than this before the next one starts, e.g. 0.083; 0 turns it off.")
@_with_ass_options
def subtitle_fix_cmd(
    source: Path, out_file: Path | None, in_place: bool, out_dir: Path | None, gap: float, min_duration: float,
    max_cps: float, min_gap: float, width: int, height: int, font: str,
) -> None:
    """Fix overlapping, flashing and too-fast cues in SOURCE without moving any start time.

    A cue that runs into the next one is trimmed to end --gap seconds before it; a cue that is too
    short or too fast to read is held longer where the next cue leaves room. Prints each change,
    then whatever `vf subtitle check` would still report. SOURCE may be a folder, with --in-place
    (its .srt and .vtt files) or --out-dir.
    """
    limits = {"gap": gap, "min_duration": min_duration, "max_cps": max_cps, "min_gap": min_gap}
    ass = {"width": width, "height": height, "font": font}
    if source.is_dir():
        if out_file is not None:
            raise click.BadParameter("use --out-dir or --in-place for a folder", param_hint="--out")
        if in_place == (out_dir is not None):
            raise click.BadParameter("give either --in-place or --out-dir for a folder", param_hint="--in-place")
        if out_dir is not None and out_dir.resolve() == source.resolve():
            raise click.BadParameter("--out-dir is the source folder; use --in-place", param_hint="--out-dir")
        for path in _expand_folders((source,)):
            if in_place and path.suffix.lower() not in (".srt", ".vtt"):
                click.echo(f"{path}: skipped; only .srt and .vtt files are fixed in place")
                continue
            target = path if out_dir is None else _as_writable(out_dir / path.relative_to(source))
            target.parent.mkdir(parents=True, exist_ok=True)
            _fix_file(path, target, in_place, limits, ass, label=f"{path}: ")
        return
    if out_dir is not None:
        raise click.BadParameter("--out-dir is for a folder SOURCE; use --out", param_hint="--out-dir")
    if in_place:
        if out_file is not None:
            raise click.BadParameter("use either --in-place or --out", param_hint="--in-place")
        if source.suffix.lower() not in (".srt", ".vtt"):
            # Re-writing ASS would replace its own styles and resolution; a sheet has no timing to fix.
            raise click.BadParameter("only .srt and .vtt files can be fixed in place; pass --out", param_hint="--in-place")
        out = source
    else:
        if out_file is not None and out_file.suffix.lower() in SHEET_SUFFIXES:
            raise click.BadParameter("write .srt, .ass or .vtt; use `vf subtitle sheet` for a sheet", param_hint="--out")
        if out_file is not None and out_file.resolve() == source.resolve():
            raise click.BadParameter("output is the same file as the input; use --in-place", param_hint="--out")
        default = source.with_suffix(".srt") if source.suffix.lower() in SHEET_SUFFIXES else source
        out, _fmt = _derived_output(default, out_file, "fixed")
    _fix_file(source, out, in_place, limits, ass, label="")


def _fix_file(
    source: Path, out: Path, in_place: bool, limits: dict[str, float], ass: dict[str, Any], *, label: str
) -> None:
    """Fix one file for `vf subtitle fix` and report the changes; ``label`` prefixes each line."""
    fmt = out.suffix.lower()[1:]
    min_duration, max_cps, min_gap = limits["min_duration"], limits["max_cps"], limits["min_gap"]
    try:
        original = _read_or_fail(source)
        fixed, notes = fix_cues(
            original, gap=limits["gap"], min_duration=min_duration or None, max_cps=max_cps or None,
            min_gap=min_gap or None,
        )
    except SubtitleError as exc:
        raise click.ClickException(f"{label}{exc}") from exc
    for note in notes:
        click.echo(f"{label}{note}")
    if in_place:
        if fixed == original:
            click.echo(f"Nothing to fix; left {source} as it was")
            return
        backup = source.with_name(source.name + ".bak")
        shutil.copy2(source, backup)
        click.echo(f"Kept the original as {backup}")
    try:
        write_subtitles(fixed, out, **_ass_options(fmt, ass["width"], ass["height"], ass["font"]))
    except SubtitleError as exc:
        raise click.ClickException(f"{label}{exc}") from exc
    left = lint_cues(fixed, min_duration=min_duration, max_cps=max_cps, min_gap=min_gap)
    click.echo(f"Wrote {len(fixed)} cues with {len(notes)} change(s): {out}")
    for problem in left:
        click.echo(f"{label}still: {problem}", err=True)


@subtitle.command("sync")
@click.argument("source", type=click.Path(exists=True, path_type=Path))
@click.option("--at", "points", multiple=True, required=True, metavar="NOW=SHOULD",
              help="A sync point: a subtitle that starts at NOW should start at SHOULD (e.g. 1:02.5=1:03.1). "
                   "One point shifts everything; two (near the start and near the end) also fix drift.")
@click.option("--out", "out_file", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Output file (.srt, .ass or .vtt). Defaults to SOURCE with .synced before the suffix.")
@click.option("--out-dir", type=click.Path(file_okay=False, path_type=Path), default=None,
              help="For a folder SOURCE: write every subtitle file here, keeping names and subfolders.")
@_with_ass_options
def subtitle_sync(
    source: Path, points: tuple[str, ...], out_file: Path | None, out_dir: Path | None,
    width: int, height: int, font: str,
) -> None:
    """Fix subtitles that are early, late or drifting against the video.

    SOURCE may be a folder (with --out-dir), e.g. every language of one film that is late by the
    same amount.
    """
    if len(points) > 2:
        raise click.BadParameter("give one or two sync points", param_hint="--at")
    pairs = []
    for point in points:
        now, sep, should = point.partition("=")
        if not sep:
            raise click.BadParameter(f"{point!r}: use NOW=SHOULD, e.g. 62.5=63.1", param_hint="--at")
        try:
            pairs.append((parse_time(now), parse_time(should)))
        except SubtitleError as exc:
            raise click.BadParameter(str(exc), param_hint="--at") from exc
    for path, out, fmt in _folder_or_file_outputs(source, out_file, out_dir, "synced"):
        cues = _read_or_fail(path)
        try:
            if len(pairs) == 1:
                cues = shift_cues(cues, pairs[0][1] - pairs[0][0])
            else:
                cues = stretch_cues(cues, pairs[0], pairs[1])
        except SubtitleError as exc:
            raise click.ClickException(f"{path}: {exc}") from exc
        _write(cues, out, fmt, width, height, font, max_cps=None)


@subtitle.command("retime")
@click.argument("source", type=click.Path(exists=True, path_type=Path))
@click.option("--out", "out_file", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Output file (.srt, .ass or .vtt). Defaults to SOURCE with .retimed before the suffix.")
@click.option("--out-dir", type=click.Path(file_okay=False, path_type=Path), default=None,
              help="For a folder SOURCE: write every subtitle file here, keeping names and subfolders.")
@click.option("--cps", default=DEFAULT_CPS, show_default=True, type=click.FloatRange(min=0, min_open=True),
              help="Reading speed in columns/second (a wide CJK character counts as 2).")
@click.option("--min-duration", default=1.0, show_default=True, type=click.FloatRange(min=0, min_open=True))
@click.option("--max-duration", default=7.0, show_default=True, type=click.FloatRange(min=0, min_open=True))
@click.option("--gap", default=0.12, show_default=True, type=click.FloatRange(min=0))
@_with_ass_options
def subtitle_retime(
    source: Path, out_file: Path | None, out_dir: Path | None, cps: float, min_duration: float,
    max_duration: float, gap: float, width: int, height: int, font: str,
) -> None:
    """Keep each subtitle's start and reset its end by reading speed, e.g. after translating.

    SOURCE may be a folder (with --out-dir).
    """
    for path, out, fmt in _folder_or_file_outputs(source, out_file, out_dir, "retimed"):
        cues = _read_or_fail(path)
        try:
            cues = retime_cues(cues, cps=cps, min_duration=min_duration, max_duration=max_duration, gap=gap)
        except SubtitleError as exc:
            raise click.ClickException(f"{path}: {exc}") from exc
        _write(cues, out, fmt, width, height, font, max_cps=None)


@subtitle.command("merge")
@click.argument("primary", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.argument("secondary", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--out", "out_file", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Output file (.srt, .ass or .vtt). Defaults to PRIMARY with .dual before the suffix.")
@_with_ass_options
def subtitle_merge(
    primary: Path, secondary: Path, out_file: Path | None, width: int, height: int, font: str
) -> None:
    """Make one dual-language file: PRIMARY at the bottom, SECONDARY at the top.

    Location titles come from PRIMARY only. In .srt output the second language is marked with
    the {\\an8} tag, which VLC, mpv and libass show top-centre.
    """
    out, fmt = _derived_output(primary, out_file, "dual")
    if out.resolve() == secondary.resolve():
        raise click.BadParameter("output is the same file as an input", param_hint="--out")
    cues = merge_dual(_read_or_fail(primary), _read_or_fail(secondary))
    _write(cues, out, fmt, width, height, font, max_cps=None)


@subtitle.command("sheet")
@click.argument("source", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--out", "out_file", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Output .csv or .tsv (default: SOURCE's name with .csv).")
@click.option("--translate", is_flag=True, help="Add an empty 'translation' column for a translator to fill in.")
@click.option("--with", "other", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None,
              help="Fill a 'translation' column from this file (the cue that overlaps each row longest).")
def subtitle_sheet_cmd(source: Path, out_file: Path | None, translate: bool, other: Path | None) -> None:
    """Export SOURCE (.srt/.ass/.vtt) as a dialogue sheet for translators or a spreadsheet.

    Columns: start, hold, kind, text. Edit or translate the text column, then turn it back into
    subtitles with `vf subtitle build SHEET`; times and location titles are kept, and line breaks
    are re-wrapped. With --translate (or --with FILE to review two languages side by side) the
    sheet gets a 'translation' column; build it with `vf subtitle build SHEET --column translation`.
    """
    out = out_file or source.with_suffix(".csv")
    delimiter = SHEET_SUFFIXES.get(out.suffix.lower())
    if delimiter is None:
        raise click.BadParameter("output must end in .csv or .tsv", param_hint="--out")
    if out.resolve() == source.resolve():
        raise click.BadParameter("output is the same file as the input", param_hint="--out")
    try:
        text = cues_to_sheet(
            _read_or_fail(source), delimiter, translate=translate,
            translation=_read_or_fail(other) if other is not None else None,
        )
    except SubtitleError as exc:
        raise click.ClickException(f"{source}: {exc}") from exc
    out.write_text(text, encoding="utf-8-sig" if delimiter == "," else "utf-8", newline="")
    click.echo(f"Wrote {text.count(chr(10)) - 1} rows: {out}")


@subtitle.command("stats")
@click.argument("files", nargs=-1, required=True, type=click.Path(exists=True, path_type=Path))
@click.option("--json", "as_json", is_flag=True, help="Print the numbers as JSON.")
def subtitle_stats_cmd(files: tuple[Path, ...], as_json: bool) -> None:
    """Show cue count, time span, on-screen time, reading speed and widest line for FILES.

    A folder stands for every .srt, .ass and .vtt file under it. With more than one file, a last
    line adds them up (in JSON, a "total" entry).
    """
    paths = _expand_folders(files)
    report: dict[str, dict[str, Any]] = {}
    for path in paths:
        report[str(path)] = subtitle_stats(_read_or_fail(path))
    total = _stats_total(list(report.values())) if len(paths) > 1 else None
    if as_json:
        click.echo(json.dumps({**report, **({"total": total} if total else {})}, indent=2, ensure_ascii=False))
        return
    for path, st in report.items():
        span = (
            f"{st['first_start']:.3f}s to {st['last_end']:.3f}s" if st["cues"] else "empty"
        )
        click.echo(
            f"{path}: {st['cues']} cues ({st['titles']} titles), {span}, {st['on_screen_s']}s on screen, "
            f"reading speed {st['mean_cps']} avg / {st['max_cps']} max columns/s "
            f"(fastest cues {st['fastest_cues']}), widest line {st['widest_line']} columns"
        )
    if total is not None:
        click.echo(
            f"total: {total['files']} files, {total['cues']} cues ({total['titles']} titles), "
            f"{total['on_screen_s']}s on screen, fastest {total['max_cps']} columns/s, "
            f"widest line {total['widest_line']} columns"
        )


def _stats_total(stats: list[dict[str, Any]]) -> dict[str, Any]:
    """Add up per-file :func:`subtitle_stats`: counts and on-screen time sum, extremes take the max."""

    def most(key: str) -> Any:
        values = [st[key] for st in stats if st.get(key) is not None]
        return max(values) if values else None

    return {
        "files": len(stats),
        "cues": sum(st["cues"] for st in stats),
        "titles": sum(st["titles"] for st in stats),
        "on_screen_s": round(sum(st["on_screen_s"] for st in stats), 3),
        "max_cps": most("max_cps"),
        "widest_line": most("widest_line"),
    }


@subtitle.command("diff")
@click.argument("old", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.argument("new", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--tolerance", default=0.001, show_default=True, type=click.FloatRange(min=0),
              help="Seconds a start or end may move and still count as the same time.")
@click.option("--json", "as_json", is_flag=True, help="Print the changes as JSON.")
def subtitle_diff_cmd(old: Path, new: Path, tolerance: float, as_json: bool) -> None:
    """Show which cues changed from OLD to NEW: text, timing, added or removed.

    For reviewing an editor's or translator's pass. Cues are lined up by their text, so an inserted
    or deleted cue doesn't make every later cue look changed. Formats can differ (an .srt against
    the .ass it became, or a dialogue sheet). Exits with status 1 when anything changed, like diff.

    \b
    ~ 12 at 00:01:02,500: text "Hello" -> "Hello there"
    ~ 13 at 00:01:05,000: start +0.250s, end +0.250s
    + 14 at 00:01:09,000: "New line"
    - 15 at 00:01:10,000: "Old line" (number in OLD)
    """
    changes = diff_cues(_read_or_fail(old), _read_or_fail(new), tolerance=tolerance)
    if as_json:
        click.echo(json.dumps({"old": str(old), "new": str(new), "changes": changes}, indent=2, ensure_ascii=False))
    else:
        for c in changes:
            click.echo(_diff_line(c))
        counts = {k: sum(c["change"] == k or (k == "changed" and c["change"] not in ("added", "removed"))
                         for c in changes) for k in ("changed", "added", "removed")}
        click.echo(f"{old} -> {new}: " + (", ".join(f"{v} {k}" for k, v in counts.items()) if changes else "no changes"))
    if changes:
        raise SystemExit(1)


def _diff_line(c: dict[str, Any]) -> str:
    def shown(text: str) -> str:
        return json.dumps(text.replace("\n", " / "), ensure_ascii=False)

    at = f"{c['index']} at {format_srt_time(c['start'])}"
    if c["change"] == "added":
        return f"+ {at}: {shown(c['new_text'])}"
    if c["change"] == "removed":
        return f"- {at}: {shown(c['old_text'])} (number in OLD)"
    parts = []
    if "new_text" in c:
        parts.append(f"text {shown(c['old_text'])} -> {shown(c['new_text'])}")
    if "new_start" in c:
        parts.append(f"start {c['new_start'] - c['old_start']:+.3f}s, end {c['new_end'] - c['old_end']:+.3f}s")
    return f"~ {at}: " + "; ".join(parts)


@subtitle.command("burn")
@click.argument("video", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.argument("subs", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--out", "out_file", required=True, type=click.Path(dir_okay=False, path_type=Path),
              help="Output video (e.g. film.ko.mp4).")
@click.option("--font", default="Arial", show_default=True,
              help='Installed font; for Korean/Japanese/Chinese use a CJK font such as "Malgun Gothic" or "Noto Sans CJK KR".')
@click.option("--font-size", default=None, type=click.IntRange(min=6), help="Dialogue font size (default: 5% of video height).")
@click.option("--crf", default=18, show_default=True, type=click.IntRange(0, 51), help="x264 quality (lower = better).")
@click.option("--preset", default="medium", show_default=True, type=click.Choice(list(X264_PRESETS)))
def subtitle_burn(
    video: Path, subs: Path, out_file: Path, font: str, font_size: int | None, crf: int, preset: str
) -> None:
    """Hard-burn SUBS (.srt, .ass or .vtt) into VIDEO with FFmpeg/libass, copying the audio as is."""
    try:
        out = burn_subtitles(video, subs, out_file, font=font, font_size=font_size, crf=crf, preset=preset)
    except (BurnError, FileNotFoundError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Burned subtitles: {out}")


@subtitle.command("preview")
@click.argument("video", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.argument("subs", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--at", "at_time", default=None, help="Time of the frame (12.5, 1:02.5). Default: the middle of the first subtitle.")
@click.option("--out", "out_file", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="PNG to write. Defaults to VIDEO's name with .preview.png.")
@click.option("--font", default="Arial", show_default=True, help="Installed font, as for `vf subtitle burn`.")
@click.option("--font-size", type=click.IntRange(min=6), default=None, help="Dialogue font size (default: 5% of video height).")
def subtitle_preview(
    video: Path, subs: Path, at_time: str | None, out_file: Path | None, font: str, font_size: int | None
) -> None:
    """Render one frame with SUBS burned in, to check font, size and position before a full burn."""
    if at_time is None:
        cues = [c for c in _read_or_fail(subs) if c.style != "Title"] or _read_or_fail(subs)
        if not cues:
            raise click.ClickException(f"No subtitle cues in {subs}")
        first = min(cues, key=lambda c: c.start)
        seconds = round((first.start + first.end) / 2, 3)
    else:
        try:
            seconds = parse_time(at_time)
        except SubtitleError as exc:
            raise click.BadParameter(str(exc), param_hint="--at") from exc
    out = out_file or video.with_name(f"{video.stem}.preview.png")
    try:
        preview_frame(video, subs, out, at=seconds, font=font, font_size=font_size)
    except BurnError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Wrote preview at {seconds:.3f}s: {out}")


@subtitle.command("mux")
@click.argument("video", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.argument("subs", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--lang", "langs", multiple=True, help="Language of each SUBS file in order (ko, en, jpn...). Default: from names like film.ko.srt.")
@click.option("--out", "out_file", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Output video (.mkv keeps styling; .mp4/.mov store plain text). Default: VIDEO's name with .subs.mkv.")
def subtitle_mux(video: Path, subs: tuple[Path, ...], langs: tuple[str, ...], out_file: Path | None) -> None:
    """Add SUBS as selectable subtitle tracks (soft subtitles) without re-encoding VIDEO.

    The first file becomes the default track. MP4 text tracks can't show two subtitles at once,
    so location titles that overlap dialogue are cut short there; use .mkv to keep them.
    """
    if langs and len(langs) != len(subs):
        raise click.BadParameter(f"give one --lang per subtitle file ({len(subs)})", param_hint="--lang")
    if not langs:
        guessed = []
        for sub in subs:
            parts = sub.name.split(".")
            if len(parts) < 3:
                raise click.BadParameter(f"can't tell the language of {sub.name}; pass --lang", param_hint="--lang")
            guessed.append(parts[-2])
        langs = tuple(guessed)
    out = out_file or video.with_name(f"{video.stem}.subs.mkv")
    try:
        mux_subtitles(video, list(zip(subs, langs, strict=True)), out)
    except BurnError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Added {len(subs)} subtitle track(s): {out}")


@subtitle.command("extract")
@click.argument("video", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--track", default=0, show_default=True, type=click.IntRange(min=0), help="Subtitle track number (0 = first).")
@click.option("--out", "out_file", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Subtitle file to write (.srt, .ass or .vtt). Default: VIDEO's name with the track language and .srt.")
@click.option("--list", "list_only", is_flag=True, help="Only list the subtitle tracks.")
def subtitle_extract(video: Path, track: int, out_file: Path | None, list_only: bool) -> None:
    """Pull a subtitle track out of VIDEO (MKV/MP4) into a subtitle file."""
    try:
        tracks = subtitle_tracks(video)
        if list_only:
            if not tracks:
                click.echo(f"{video}: no subtitle tracks")
            for i, t in enumerate(tracks):
                click.echo(f"{i}: {t['language']} ({t['codec']})")
            return
        if out_file is None:
            lang = tracks[track]["language"] if 0 <= track < len(tracks) else "und"
            if not re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*", lang):
                lang = "und"  # the tag comes from the file; never let it shape the output path
            out_file = video.with_name(f"{video.stem}.{lang}.srt")
        extract_subtitles(video, out_file, track=track)
    except BurnError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Wrote track {track}: {out_file}")
