"""`vf subtitle` command group: build subtitles from a script, convert between SRT and ASS, burn into video."""

from __future__ import annotations

import math
from pathlib import Path

import click

from .subtitle_burn import X264_PRESETS, BurnError, burn_subtitles
from .subtitles import (
    DEFAULT_CPS,
    DEFAULT_MAX_LINES,
    DEFAULT_MAX_WIDTH,
    LINT_DEFAULTS,
    Cue,
    SubtitleError,
    lint_cues,
    parse_script,
    read_subtitles,
    shift_cues,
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
    if out is not None and out.suffix.lower() in (".srt", ".ass"):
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
    """Multi-language subtitles: build .srt/.ass from a script, convert and retime."""


@subtitle.command("build")
@click.argument("script", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--out", "out_file", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Output file (.srt or .ass). Defaults to SCRIPT's name with the language and format suffix.")
@click.option("--format", "fmt", type=click.Choice(["srt", "ass"]), default=None, help="Output format (default: from --out, else srt).")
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
    width: int,
    height: int,
    font: str,
) -> None:
    """Time a plain-text SCRIPT by reading speed.

    One subtitle per line; '#' starts a comment; '@at 12.5' jumps to a time (e.g. a scene cut);
    '@title Seoul, 2049' or '@title(4) Seoul' adds a top-left location title; '@pause 1.5' leaves
    a silent gap; '@hold 4' shows the next line for exactly 4 seconds.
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
    try:
        cues = parse_script(
            text, start=start, title_duration=title_duration, cps=cps, min_duration=min_duration,
            max_duration=max_duration, gap=gap, max_width=max_width, max_lines=max_lines,
        )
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


@subtitle.command("convert")
@click.argument("source", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--out", "out_file", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Output file (.srt or .ass). Defaults to SOURCE with the other format's suffix.")
@click.option("--shift", default=0.0, show_default=True, type=float, help="Move every cue by this many seconds (negative = earlier).")
@click.option("--max-cps", default=None, type=click.FloatRange(min=0, min_open=True), help="Warn about cues read faster than this.")
@click.option("--lint", is_flag=True,
              help="Run the `vf subtitle check` limits on the result and write nothing if any fail.")
@_with_ass_options
def subtitle_convert(
    source: Path,
    out_file: Path | None,
    shift: float,
    max_cps: float | None,
    lint: bool,
    width: int,
    height: int,
    font: str,
) -> None:
    """Convert SOURCE between .srt and .ass, optionally shifting all cues in time."""
    if not math.isfinite(shift):
        raise click.BadParameter("must be a finite number of seconds", param_hint="--shift")
    try:
        cues = read_subtitles(source)
    except (SubtitleError, UnicodeDecodeError) as exc:
        raise click.ClickException(f"{source}: {exc}") from exc
    if out_file is None:
        other = "ass" if source.suffix.lower() == ".srt" else "srt"
        out_file = source.with_suffix(f".{other}")
    fmt = out_file.suffix.lower()[1:]
    if fmt not in ("srt", "ass"):
        raise click.BadParameter("output must end in .srt or .ass", param_hint="--out")
    if out_file.resolve() == source.resolve() and shift == 0:
        raise click.BadParameter("output is the same file as the input", param_hint="--out")
    if shift:
        cues = shift_cues(cues, shift)
    if lint:
        problems = lint_cues(cues)
        for problem in problems:
            click.echo(f"{source}: {problem}", err=True)
        if problems:
            raise click.ClickException(f"{len(problems)} lint problem(s); nothing written")
    _write(cues, out_file, fmt, width, height, font, max_cps=max_cps)


@subtitle.command("check")
@click.argument("files", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--max-cps", default=LINT_DEFAULTS["max_cps"], show_default=True, type=click.FloatRange(min=0),
              help="Reading speed limit in columns/s (CJK characters count 2); 0 turns it off.")
@click.option("--max-width", default=int(LINT_DEFAULTS["max_width"]), show_default=True, type=click.IntRange(min=0),
              help="Widest allowed line in columns; 0 turns it off.")
@click.option("--max-lines", default=int(LINT_DEFAULTS["max_lines"]), show_default=True, type=click.IntRange(min=0),
              help="Most lines per cue; 0 turns it off.")
@click.option("--min-duration", default=LINT_DEFAULTS["min_duration"], show_default=True, type=click.FloatRange(min=0),
              help="Shortest time on screen in seconds; 0 turns it off.")
def subtitle_check(
    files: tuple[Path, ...], max_cps: float, max_width: int, max_lines: int, min_duration: float
) -> None:
    """Lint .srt/.ass FILES: overlaps, reading speed, line width, line count and flash cues.

    Exits with status 1 when any file has a problem, so it can guard a CI job.
    """
    failed = 0
    for path in files:
        try:
            cues = read_subtitles(path)
        except (SubtitleError, UnicodeDecodeError) as exc:
            click.echo(f"{path}: error: {exc}", err=True)
            failed += 1
            continue
        try:
            problems = lint_cues(
                cues, max_cps=max_cps, max_width=max_width, max_lines=max_lines, min_duration=min_duration
            )
        except SubtitleError as exc:
            raise click.ClickException(str(exc)) from exc
        if not cues:
            problems.append("no cues")
        for problem in problems:
            click.echo(f"{path}: {problem}")
        if problems:
            failed += 1
        else:
            click.echo(f"{path}: OK ({len(cues)} cues)")
    if failed:
        raise SystemExit(1)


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
    """Hard-burn SUBS (.srt or .ass) into VIDEO with FFmpeg/libass, copying the audio as is."""
    try:
        out = burn_subtitles(video, subs, out_file, font=font, font_size=font_size, crf=crf, preset=preset)
    except (BurnError, FileNotFoundError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Burned subtitles: {out}")
