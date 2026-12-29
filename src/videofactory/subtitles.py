"""Multi-language subtitle engine: cue model, SRT/ASS/WebVTT/sheet I/O, wrapping, timing and lint.

Pure Python and offline. Width-aware wrapping counts East Asian wide/fullwidth characters as two
columns so Korean, Japanese and Chinese lines wrap at the same visual width as Latin text. Chinese
and Japanese (no word spaces) may break between any two characters; Hangul words stay intact and
break at spaces, like Latin words.

Location titles are cues with ``style="Title"``: ASS renders them top-left in their own style, and
SRT (which has no styling) writes them as plain cues.
"""

from __future__ import annotations

import bisect
import csv
import difflib
import io
import math
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

DEFAULT_STYLE = "Default"
TITLE_STYLE = "Title"
TOP_STYLE = "Top"  # second language of a dual-language file, top-centre

# Reading-speed default, in half-width columns per second (a wide CJK character counts as two).
DEFAULT_CPS = 17.0
DEFAULT_MAX_WIDTH = 42
DEFAULT_MAX_LINES = 2


class SubtitleError(ValueError):
    """Raised for malformed subtitle input or invalid cue timing."""


@dataclass(frozen=True)
class Cue:
    """One subtitle event. Times are seconds from the start of the video."""

    start: float
    end: float
    text: str
    style: str = DEFAULT_STYLE

    def __post_init__(self) -> None:
        if not (math.isfinite(self.start) and math.isfinite(self.end)):
            raise SubtitleError(f"Cue times must be finite numbers (got {self.start}, {self.end})")
        if self.start < 0:
            raise SubtitleError(f"Cue start must be >= 0 (got {self.start})")
        if self.end <= self.start:
            raise SubtitleError(f"Cue end ({self.end}) must be after start ({self.start})")
        if not self.text.strip():
            raise SubtitleError("Cue text must not be empty")
        if not re.fullmatch(r"[A-Za-z0-9_\- ]+", self.style):
            raise SubtitleError(f"Invalid cue style name: {self.style!r}")

    @property
    def duration(self) -> float:
        return self.end - self.start


def location_title(text: str, start: float, duration: float = 3.0) -> Cue:
    """Build a location/caption title cue (rendered top-left in ASS), timed to the millisecond."""
    return Cue(start=round(start, 3), end=round(start + duration, 3), text=text, style=TITLE_STYLE)


# --------------------------------------------------------------------------------------------
# Width-aware wrapping
# --------------------------------------------------------------------------------------------


def _is_wide(ch: str) -> bool:
    return unicodedata.east_asian_width(ch) in ("W", "F")


def _is_hangul(ch: str) -> bool:
    cp = ord(ch)
    return (
        0xAC00 <= cp <= 0xD7A3  # syllables
        or 0x1100 <= cp <= 0x11FF  # jamo
        or 0x3130 <= cp <= 0x318F  # compatibility jamo
        or 0xA960 <= cp <= 0xA97F
        or 0xD7B0 <= cp <= 0xD7FF
    )


# Formatting that players hide: SRT's <i>/<b>/<u>/<s>/<font ...> tags and ASS override blocks {\...}.
_MARKUP = re.compile(r"</?(?:i|b|u|s|font)(?:\s[^<>]*)?>|\{\\[^{}]*\}", re.IGNORECASE)


def visible_text(text: str) -> str:
    """``text`` without formatting tags, as a viewer reads it."""
    return _MARKUP.sub("", text)



def plain_cues(cues: Iterable[Cue]) -> list[Cue]:
    """Cues without styling, for players or platforms that show tags as text or reject them:
    formatting tags are removed and every cue gets the default style (bottom-centre).

    A cue left with no visible text is dropped.
    """
    out = []
    for cue in cues:
        text = "\n".join(line.strip() for line in visible_text(cue.text).splitlines() if line.strip())
        if text:
            out.append(replace(cue, text=text, style=DEFAULT_STYLE))
    return out



# Hearing-impaired (SDH) annotations: sound descriptions in brackets, music-note-only lines and
# speaker labels in capitals ("JOHN:", "MAN ON PHONE:"); full-width brackets cover CJK files.
_SDH_BRACKETS = re.compile(r"\[[^\[\]\n]*\]|\([^()\n]*\)|［[^［］\n]*］|（[^（）\n]*）")
_SDH_OPEN_TAGS = r"(?:(?:<(?:i|b|u|s|font)(?:\s[^<>]*)?>|\{\\[^{}]*\})\s*)*"
_SDH_SPEAKER = re.compile(
    rf"^(-\s*)?({_SDH_OPEN_TAGS})[A-Z][A-Z0-9 .'&-]{{0,30}}[A-Z0-9.]:(?:\s+|(?=</(?:i|b|u|s|font)>|$))"
)
_SDH_EMPTY_TAG = re.compile(r"<(i|b|u|s|font)\b[^>]*>\s*</\1>", re.IGNORECASE)
_SDH_MUSIC_ONLY = re.compile(r"^[-\s♩♪♫♬#*]*$")
_SDH_LONE_DASH = re.compile(r"^-(?!-|\d)\s*")


def _drop_empty_tags(line: str) -> str:
    """Drop formatting tags left empty after removing SDH text (e.g. ``<i></i>``)."""
    while True:
        stripped = _SDH_EMPTY_TAG.sub("", line)
        if stripped == line:
            return line
        line = stripped


def strip_sdh(cues: Iterable[Cue]) -> list[Cue]:
    """Turn SDH / closed-caption cues into plain subtitles.

    Removes sound descriptions in brackets (``[door slams]``, ``(LAUGHS)``, ``（笑）``), speaker
    labels in capitals at the start of a line (``JOHN:``) and lines that are only music notes.
    Spoken text, lyrics and dialogue dashes stay; a cue left with no words is dropped, and a lone
    dialogue dash left when another line of a multi-line cue was removed is cleaned up.
    """
    out = []
    for cue in cues:
        raw_lines = cue.text.splitlines()
        lines = []
        for line in raw_lines:
            line = _drop_empty_tags(_SDH_BRACKETS.sub("", line))
            line = _SDH_SPEAKER.sub(
                lambda m: f"{m.group(1) or ''}{(m.group(2) or '').rstrip()}",
                line.strip(),
            )
            line = _drop_empty_tags(line)
            line = " ".join(line.split())
            if visible_text(line).strip() and not _SDH_MUSIC_ONLY.match(visible_text(line)):
                lines.append(line)
        if len(raw_lines) > 1 and len(lines) == 1:
            lines[0] = _SDH_LONE_DASH.sub("", lines[0]).strip()
        text = "\n".join(line for line in lines if line)
        if text:
            out.append(replace(cue, text=text))
    return out


def text_width(text: str) -> int:
    """Display width in half-width columns (wide/fullwidth characters count as 2; tags count 0)."""
    width = 0
    for ch in visible_text(text):
        if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
            continue
        width += 2 if _is_wide(ch) else 1
    return width


_NO_LINE_START = set("、。，．！？：；）」』】〉》ー々ぁぃぅぇぉっゃゅょァィゥェォッャュョ,.!?:;)]}…‥・］｝")
_TRAILING_OPEN_TAG = re.compile(r"(?:<(?!/)[^<>]+>|\{\\[^{}]*\})+$")


def _tokenize(text: str) -> list[tuple[str, bool]]:
    """Split into (token, space_before) pieces; CJK ideographs/kana become one token each."""
    tokens: list[tuple[str, bool]] = []
    for word_index, word in enumerate(text.split()):
        space_before = word_index > 0
        buf = ""
        for ch in word:
            if _is_wide(ch) and not _is_hangul(ch):
                if buf:
                    tokens.append((buf, space_before))
                    space_before = False
                    buf = ""
                tokens.append((ch, space_before))
                space_before = False
            else:
                buf += ch
        if buf:
            tokens.append((buf, space_before))
    # Keep closing punctuation and zero-width closing tags attached to the previous token,
    # and zero-width opening tags attached to the next token so wrapping never orphans a tag.
    merged: list[tuple[str, bool]] = []
    pending_prefix = ""
    pending_sp = False
    for tok, sp in tokens:
        if not visible_text(tok):
            closing = re.match(r"^(?:</[^>]+>)+", tok)
            if closing and merged and not sp:
                prev, prev_sp = merged[-1]
                merged[-1] = (prev + closing.group(0), prev_sp)
                tok = tok[closing.end() :]
                if not tok:
                    continue
            if not pending_prefix:
                pending_sp = sp
            pending_prefix += tok
            continue
        # Punctuation behind an opening tag ("<i>！", "<i>…") counts too, so no line starts with it.
        if (
            merged and not sp and not (pending_prefix and pending_sp)
            and all(ch in _NO_LINE_START for ch in visible_text(tok))
        ):
            prev, prev_sp = merged[-1]
            trailing = _TRAILING_OPEN_TAG.search(tok)
            if trailing:
                attach, trailing_open = tok[: trailing.start()], trailing.group(0)
                merged[-1] = (prev + pending_prefix + attach, prev_sp)
                pending_prefix = trailing_open
            else:
                merged[-1] = (prev + pending_prefix + tok, prev_sp)
                pending_prefix = ""
            pending_sp = False
        else:
            if pending_prefix:
                tok = pending_prefix + tok
                sp = pending_sp
                pending_prefix = ""
                pending_sp = False
            merged.append((tok, sp))
    if pending_prefix:
        if merged:
            prev, prev_sp = merged[-1]
            merged[-1] = (prev + pending_prefix, prev_sp)
        else:
            merged.append((pending_prefix, pending_sp))
    return merged


def _join(tokens: Sequence[tuple[str, bool]]) -> str:
    out = ""
    for i, (tok, sp) in enumerate(tokens):
        out += (" " if sp and i > 0 else "") + tok
    return out


def wrap_text(
    text: str,
    max_width: int = DEFAULT_MAX_WIDTH,
    max_lines: int = DEFAULT_MAX_LINES,
) -> list[str]:
    """Wrap one subtitle into lines no wider than ``max_width`` columns.

    Explicit newlines are kept. Text that fits on two lines is split at the most balanced point
    (bottom line at least as long as the top on ties); longer text is wrapped greedily and may
    return more than ``max_lines`` lines, which ``auto_time`` then spreads over several cues.
    """
    if max_width < 2:
        raise SubtitleError("max_width must be >= 2")
    lines: list[str] = []
    for para in text.splitlines() or [text]:
        para = " ".join(para.split())
        if not para:
            continue
        if text_width(para) <= max_width:
            lines.append(para)
            continue
        tokens = _tokenize(para)
        best: tuple[int, int, int] | None = None  # (max_width, -bottom_width, split_index)
        if max_lines >= 2:
            for k in range(1, len(tokens)):
                top_w = text_width(_join(tokens[:k]))
                bot_w = text_width(_join(tokens[k:]))
                key = (max(top_w, bot_w), -bot_w, k)
                if best is None or key < best:
                    best = key
        if best is not None and best[0] <= max_width:
            k = best[2]
            lines.extend([_join(tokens[:k]), _join(tokens[k:])])
            continue
        # Greedy fallback for text longer than two lines.
        current: list[tuple[str, bool]] = []
        for tok in tokens:
            candidate = current + [tok]
            if current and text_width(_join(candidate)) > max_width:
                lines.append(_join(current))
                current = [(tok[0], False)]
            else:
                current = candidate
        if current:
            lines.append(_join(current))
    return lines


_DIALOGUE_LINE = re.compile(r"^-(?!-|\d)")


# Narrow punctuation that Japanese and Chinese text uses without spaces (ellipses, narrow middle dots).
_CJK_NARROW_PUNCT = set("…‥·･")
_CLOSING_TAGS = re.compile(r"(?:</[^<>]+>)+")


def _cjk_side(ch: str) -> bool:
    return (_is_wide(ch) and not _is_hangul(ch)) or ch in _CJK_NARROW_PUNCT


def _rewrap_join(lines: Sequence[str]) -> str:
    """Join a cue's lines into one paragraph: no space between two CJK (non-Hangul) characters,
    or between one and an ellipsis or narrow middle dot (``雨が\n…`` -> ``雨が…``). Tag-only lines
    attach closing tags to the left and hold opening tags for the next visible line."""
    out = ""
    pending = ""
    for line in lines:
        right = visible_text(line).lstrip()[:1]
        if not right:
            m = _CLOSING_TAGS.match(line) if out and not pending else None
            cut = m.end() if m else 0
            out += line[:cut]
            pending += line[cut:].strip()
            continue
        left = visible_text(out).rstrip()[-1:]
        cjk = bool(left) and _cjk_side(left) and _cjk_side(right) and (_is_wide(left) or _is_wide(right))
        out += ("" if cjk or not left else " ") + pending + line
        pending = ""
    return out + pending


def _fits(text: str, max_width: int, max_lines: int) -> bool:
    lines = text.splitlines()
    return len(lines) <= max_lines and all(text_width(line) <= max_width for line in lines)


def rewrap_cues(
    cues: Iterable[Cue],
    max_width: int = DEFAULT_MAX_WIDTH,
    max_lines: int = DEFAULT_MAX_LINES,
) -> list[Cue]:
    """Re-break the lines of cues that are too wide or have too many lines.

    A cue whose lines already fit is left exactly as it is, so an editor's line breaks survive.
    Otherwise its lines are joined and wrapped again with :func:`wrap_text` (balanced two-line
    split, CJK-aware widths). A cue is left unchanged when the new lines still would not fit (the
    text is too long for ``max_lines`` lines: shorten or split it), when it is a dialogue cue
    (two or more lines starting with ``-``, one per speaker), or when its formatting holds spaces
    (``<font color="red">``, ``{\\pos(1, 2)}``), which wrapping could cut in half.
    """
    if max_width < 2 or max_lines < 1:
        raise SubtitleError("max_width must be >= 2 and max_lines >= 1")
    out = []
    for cue in cues:
        lines = [line.strip() for line in cue.text.splitlines() if line.strip()]
        if (
            _fits(cue.text, max_width, max_lines)
            or any(re.search(r"\s", tag) for tag in _MARKUP.findall(cue.text))
            or any(_DIALOGUE_LINE.match(visible_text(line)) for line in lines[1:])
        ):
            out.append(cue)
            continue
        text = "\n".join(wrap_text(_rewrap_join(lines), max_width=max_width, max_lines=max_lines))
        out.append(replace(cue, text=text) if _fits(text, max_width, max_lines) else cue)
    return out


# --------------------------------------------------------------------------------------------
# Auto-timing
# --------------------------------------------------------------------------------------------


def _reading_units(text: str) -> int:
    return text_width(re.sub(r"\s+", "", visible_text(text)))


def auto_time(
    lines: Iterable[str],
    *,
    start: float = 0.0,
    cps: float = DEFAULT_CPS,
    min_duration: float = 1.0,
    max_duration: float = 7.0,
    gap: float = 0.12,
    max_width: int = DEFAULT_MAX_WIDTH,
    max_lines: int = DEFAULT_MAX_LINES,
) -> list[Cue]:
    """Time script lines back to back from ``start`` by reading speed.

    Each non-blank line becomes one or more cues: it is wrapped to ``max_width`` and split into
    chunks of at most ``max_lines`` lines, and each chunk is shown for its reading time
    (``columns / cps``) clamped to ``[min_duration, max_duration]``, with ``gap`` seconds between.
    """
    if cps <= 0:
        raise SubtitleError("cps must be > 0")
    if min_duration <= 0 or max_duration < min_duration:
        raise SubtitleError("Need 0 < min_duration <= max_duration")
    if gap < 0 or start < 0:
        raise SubtitleError("start and gap must be >= 0")
    if max_lines < 1:
        raise SubtitleError("max_lines must be >= 1")

    cues: list[Cue] = []
    t = float(start)
    for raw in lines:
        if not raw.strip():
            continue
        wrapped = wrap_text(raw, max_width=max_width, max_lines=max_lines)
        for i in range(0, len(wrapped), max_lines):
            chunk = "\n".join(wrapped[i : i + max_lines])
            duration = min(max_duration, max(min_duration, _reading_units(chunk) / cps))
            end = round(t + duration, 3)
            cues.append(Cue(start=round(t, 3), end=end, text=chunk))
            t = end + gap
    return cues


_DIRECTIVE = re.compile(r"^@(?P<name>[a-z]+)(?:\((?P<arg>[^)]*)\))?(?:\s+(?P<rest>.*))?$")


_CLOCK = re.compile(r"^(?:(\d+):)?(?:(\d+):)?(\d+(?:\.\d+)?)$")
MAX_TIME = 360_000.0  # 100 hours: the most SRT (99:59:59,999) and the other formats can hold


def _parse_clock(value: str, line_no: int) -> float:
    """``12.5``, ``1:02.5`` or ``0:01:02.5`` -> seconds (plain digits only, under 100 hours)."""
    match = _CLOCK.match(value.strip())
    if not match:
        raise SubtitleError(f"Line {line_no}: invalid time {value!r} (use 12.5, 1:02.5 or 0:01:02.5)")
    first, second, last = match.groups()
    # "1:02.5" is minutes:seconds and "0:01:02.5" hours:minutes:seconds.
    hours, minutes = (first, second) if second is not None else (None, first)
    seconds = float(last)
    if (minutes is not None or hours is not None) and seconds >= 60 or hours is not None and int(minutes) >= 60:
        raise SubtitleError(f"Line {line_no}: invalid time {value!r}")
    total = (int(hours or 0) * 60 + int(minutes or 0)) * 60 + seconds
    if total >= MAX_TIME:
        raise SubtitleError(f"Line {line_no}: time {value!r} is 100 hours or more")
    return round(total, 3)


def parse_script(
    text: str,
    *,
    start: float = 0.0,
    title_duration: float = 3.0,
    **timing: float,
) -> list[Cue]:
    """Turn a subtitle script into timed cues.

    One subtitle per non-blank line, timed back to back by :func:`auto_time` (``timing`` takes its
    keyword options). Lines starting with ``#`` are comments. Two directives control time:

    - ``@at 12.5`` (or ``@at 1:02.5``) moves the next subtitle's start to that time, e.g. a scene
      cut. It may not move backwards past the previous subtitle's end.
    - ``@title Seoul, 2049`` shows a top-left location title from the current time for
      ``title_duration`` seconds; ``@title(4) Seoul`` shows it for 4 seconds. Titles overlay the
      dialogue and do not move the time cursor.
    - ``@pause 1.5`` leaves 1.5 s of silence (no subtitle) before the next line.
    - ``@hold 4`` shows the next line for exactly 4 s instead of its reading time (each cue, if
      the line is long enough to split).

    A line that should start with ``#`` or ``@`` as text is written with a backslash in front:
    ``\\#1 in the charts`` or ``\\@home``.
    """
    gap = float(timing.get("gap", 0.12))
    if title_duration <= 0 or not math.isfinite(title_duration):
        raise SubtitleError("title_duration must be a positive number")
    cues: list[Cue] = []
    cursor = float(start)
    floor = 0.0  # earliest allowed @at: end of the last dialogue cue
    pending: list[str] = []
    hold: float | None = None  # set by @hold: exact on-screen time for the next line's cues

    def add(lines: list[str], **overrides: float) -> None:
        nonlocal cursor, floor
        timed = auto_time(lines, start=cursor, **{**timing, **overrides})  # type: ignore[arg-type]
        cues.extend(timed)
        if timed:
            floor = timed[-1].end
            cursor = round(floor + gap, 3)

    def flush() -> None:
        if pending:
            add(list(pending))
            pending.clear()

    text = text.lstrip("\ufeff")
    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        escaped = len(line) > 1 and line[0] == "\\" and line[1] in "#@\\"
        if escaped:
            line = line[1:]  # "\#1 hit" and "\@home" are subtitle text, not a comment or directive
        elif not line or line.startswith("#"):
            continue
        if escaped or not line.startswith("@"):
            if hold is None:
                pending.append(line)
            else:
                flush()
                add([line], min_duration=hold, max_duration=hold)
                hold = None
            continue
        match = _DIRECTIVE.match(line)
        if not match or match.group("name") not in ("at", "title", "pause", "hold"):
            raise SubtitleError(
                f"Line {line_no}: unknown directive {line.split()[0]!r} (use @at, @pause, @hold or @title)"
            )
        flush()
        name, arg, rest = match.group("name"), match.group("arg"), (match.group("rest") or "").strip()
        if name in ("pause", "hold"):
            if arg is not None or not rest:
                raise SubtitleError(f"Line {line_no}: use '@{name} <seconds>', e.g. '@{name} 1.5'")
            seconds = _parse_clock(rest, line_no)
            if seconds <= 0:
                raise SubtitleError(f"Line {line_no}: @{name} needs a positive time")
            if name == "pause":
                cursor = round(cursor + seconds, 3)
            else:
                hold = seconds
        elif name == "at":
            if arg is not None or not rest:
                raise SubtitleError(f"Line {line_no}: use '@at <time>', e.g. '@at 12.5'")
            target = _parse_clock(rest, line_no)
            if target < floor:
                raise SubtitleError(
                    f"Line {line_no}: @at {rest} is before the previous subtitle ends ({floor:.3f}s)"
                )
            cursor = target
        else:
            if not rest:
                raise SubtitleError(f"Line {line_no}: @title needs text, e.g. '@title Seoul, 2049'")
            duration = title_duration if arg is None else _parse_clock(arg, line_no)
            if duration <= 0:
                raise SubtitleError(f"Line {line_no}: title duration must be > 0")
            cues.append(location_title(rest, cursor, duration))
    flush()
    if hold is not None:
        raise SubtitleError("@hold must be followed by a subtitle line")
    return cues



SHEET_SUFFIXES = {".csv": ",", ".tsv": "\t"}
_SHEET_KINDS = ("line", "title")
_LINE_REF = re.compile(r"^Line (\d+)")


def sheet_to_script(text: str, delimiter: str = ",", column: str = "text") -> tuple[str, dict[int, int]]:
    """Turn a dialogue sheet (CSV/TSV with a header row) into script text for :func:`parse_script`.

    Columns, matched case-insensitively: ``text`` (required), ``start`` (jump to that time, like
    ``@at``), ``hold`` (seconds on screen, like ``@hold``; for a title, its duration) and ``kind``
    (``line`` or ``title``). Other columns, such as ``speaker`` or ``notes``, are ignored, so a
    writer's sheet works as is. Blank rows are skipped. Returns the script and a map from script
    line number to sheet row number (the header is row 1), for error messages.

    ``column`` picks another column for the subtitle text, e.g. ``translation`` in a sheet from
    ``vf subtitle sheet --translate``; ``start``, ``hold`` and ``kind`` still apply.
    """
    column = column.strip().lower()
    if not column or column in ("start", "hold", "kind"):
        raise SubtitleError(f"the text column can't be {column!r}")
    rows = csv.reader(io.StringIO(text.lstrip("\ufeff"), newline=""), delimiter=delimiter)
    header = next(rows, None)
    if header is None:
        raise SubtitleError(f"the sheet is empty; it needs a header row with a {column!r} column")
    names = [h.strip().lower() for h in header]
    if column not in names:
        found = ", ".join(h for h in names if h) or "none"
        raise SubtitleError(f"the sheet needs a {column!r} column (found: {found})")
    col = {name: names.index(name) for name in ("start", "hold", "kind") if name in names}
    col["text"] = names.index(column)

    lines: list[str] = []
    row_of: dict[int, int] = {}

    def emit(line: str, row: int) -> None:
        lines.append(line)
        row_of[len(lines)] = row

    for row_no, row in enumerate(rows, start=2):
        cells = {name: (row[i].strip() if i < len(row) else "") for name, i in col.items()}
        body = " ".join(cells["text"].split())  # one subtitle per row; the line breaker re-wraps it
        if body.startswith("'") and _needs_guard(body[1:]):
            body = body[1:]  # formula guard written by cues_to_sheet (and by hand in spreadsheets)
        if not any(cell.strip() for cell in row):
            continue
        if not body:
            raise SubtitleError(f"Row {row_no}: the {column} cell is empty")
        kind = (cells.get("kind") or "line").lower()
        if kind not in _SHEET_KINDS:
            raise SubtitleError(f"Row {row_no}: kind must be 'line' or 'title', not {cells['kind']!r}")
        for key in ("start", "hold"):
            if cells.get(key):
                try:
                    seconds = parse_time(cells[key])
                except SubtitleError as exc:
                    raise SubtitleError(f"Row {row_no}: {key}: {exc}") from None
                cells[key] = f"{seconds:g}"
        if cells.get("start"):
            emit(f"@at {cells['start']}", row_no)
        if kind == "title":
            emit(f"@title({cells['hold']}) {body}" if cells.get("hold") else f"@title {body}", row_no)
            continue
        if cells.get("hold"):
            emit(f"@hold {cells['hold']}", row_no)
        emit("\\" + body if body[0] in "#@\\" else body, row_no)
    return "\n".join(lines), row_of



_FORMULA_START = tuple("=+-@\t\r")


def _sheet_seconds(value: float) -> str:
    text = f"{value:.3f}".rstrip("0").rstrip(".")
    return text or "0"


class _OverlapIndex:
    """Finds the cue that overlaps a time span the longest, in O(log n + k) per lookup."""

    def __init__(self, cues: Iterable[Cue]) -> None:
        self.cues = sorted(cues, key=lambda c: c.start)
        self.starts = [c.start for c in self.cues]
        self.longest = max((c.duration for c in self.cues), default=0.0)

    def best(self, start: float, end: float) -> Cue | None:
        best, best_overlap = None, 0.0
        # Only cues starting before ``end`` and no earlier than the longest cue before ``start`` can overlap.
        lo = bisect.bisect_left(self.starts, start - self.longest)
        hi = bisect.bisect_left(self.starts, end)
        for other in self.cues[lo:hi]:
            overlap = min(end, other.end) - max(start, other.start)
            if overlap > best_overlap:
                best, best_overlap = other, overlap
        return best


def _best_match(cue: Cue, titles: _OverlapIndex, lines: _OverlapIndex) -> str:
    """Text of the cue of the same kind (title or not) that overlaps ``cue`` the longest."""
    match = (titles if cue.style == TITLE_STYLE else lines).best(cue.start, cue.end)
    return match.text if match is not None else ""


def _needs_guard(text: str) -> bool:
    """True for text a spreadsheet would run as a formula, or that starts with such a guard ('=...)."""
    stripped = text.lstrip("'")
    return stripped.startswith(_FORMULA_START)


def _sheet_text(text: str) -> str:
    text = " ".join(text.split())
    return "'" + text if _needs_guard(text) else text


def cues_to_sheet(
    cues: Iterable[Cue],
    delimiter: str = ",",
    *,
    translate: bool = False,
    translation: Iterable[Cue] | None = None,
) -> str:
    """A dialogue sheet (``start``, ``hold``, ``kind``, ``text``) that :func:`parse_sheet` reads back.

    Every row keeps its exact start and on-screen time; line breaks inside a cue become spaces
    (the builder re-wraps them). A text that a spreadsheet would run as a formula (starting with
    ``=``, ``+``, ``-`` or ``@``) is written with a leading ``'``, which :func:`sheet_to_script`
    removes. Second-language (top) cues can't be expressed in a sheet; export each language alone.

    ``translate`` adds an empty ``translation`` column for a translator to fill in; giving
    ``translation`` cues fills it with the text of the cue that overlaps each row the longest, so
    two languages can be reviewed side by side. Build the translated subtitles with
    ``parse_sheet(..., column="translation")``.
    """
    rows = sorted(cues, key=lambda c: (c.start, c.style != TITLE_STYLE, c.end))
    if any(c.style == TOP_STYLE for c in rows):
        raise SubtitleError("the file has second-language (top) cues; export each language on its own")
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
    others = [c for c in translation or () if c.style != TOP_STYLE]
    titles = _OverlapIndex(c for c in others if c.style == TITLE_STYLE)
    lines = _OverlapIndex(c for c in others if c.style != TITLE_STYLE)
    extra = translate or translation is not None
    writer.writerow(["start", "hold", "kind", "text", *(["translation"] if extra else [])])
    for cue in rows:
        kind = "title" if cue.style == TITLE_STYLE else "line"
        row = [_sheet_seconds(cue.start), _sheet_seconds(cue.duration), kind, _sheet_text(cue.text)]
        if extra:
            row.append(_sheet_text(_best_match(cue, titles, lines)) if others else "")
        writer.writerow(row)
    return buf.getvalue()


def parse_sheet(text: str, delimiter: str = ",", column: str = "text", **options: Any) -> list[Cue]:
    """Timed cues from a dialogue sheet (see :func:`sheet_to_script`); errors name the sheet row."""
    script, row_of = sheet_to_script(text, delimiter, column)
    try:
        return parse_script(script, **options)
    except SubtitleError as exc:
        message = str(exc)
        match = _LINE_REF.match(message)
        if match and int(match.group(1)) in row_of:
            raise SubtitleError(f"Row {row_of[int(match.group(1))]}{message[match.end():]}") from None
        raise


def shift_cues(cues: Iterable[Cue], offset: float) -> list[Cue]:
    """Shift all cues by ``offset`` seconds, clipping at 0 and dropping cues that end before 0."""
    shifted: list[Cue] = []
    for cue in cues:
        start = max(0.0, round(cue.start + offset, 3))
        end = round(cue.end + offset, 3)
        if end <= start:
            continue  # ends at or before 0 once rounded to milliseconds
        shifted.append(replace(cue, start=start, end=end))
    return shifted



def snap_cues(cues: Iterable[Cue], fps: float) -> list[Cue]:
    """Move every start and end to the nearest frame boundary at ``fps`` (e.g. 24, 25, 23.976).

    Delivery specs often want subtitle changes on frame boundaries. A cue never collapses: if both
    ends land on the same frame, it keeps one frame. Times are rounded to the millisecond after.
    """
    if isinstance(fps, bool) or not math.isfinite(fps) or not 1 <= fps <= 240:
        raise SubtitleError("fps must be a number from 1 to 240, e.g. 24, 25 or 23.976")
    out = []
    for cue in cues:
        first = round(cue.start * fps)
        last = max(round(cue.end * fps), first + 1)
        out.append(replace(cue, start=round(first / fps, 3), end=round(last / fps, 3)))
    return out


def parse_time(value: str) -> float:
    """``12.5``, ``1:02.5`` or ``0:01:02.5`` -> seconds (also accepts SRT ``00:01:02,500``)."""
    text = value.strip().replace(",", ".")
    try:
        return _parse_clock(text, 0)
    except SubtitleError:
        raise SubtitleError(f"invalid time {value!r} (use 12.5, 1:02.5 or 0:01:02.5)") from None


def stretch_cues(cues: Iterable[Cue], first: tuple[float, float], second: tuple[float, float]) -> list[Cue]:
    """Re-map cue times linearly so ``first[0] -> first[1]`` and ``second[0] -> second[1]``.

    Fixes subtitles that drift against a video (a different frame rate or an edit that changed
    the pace): pick one line near the start and one near the end, and give where each subtitle
    is now and where it should be. Cues pushed before 0 are clipped or dropped like
    :func:`shift_cues`.
    """
    (a_old, a_new), (b_old, b_new) = first, second
    values = (a_old, a_new, b_old, b_new)
    if not all(math.isfinite(v) for v in values):
        raise SubtitleError("sync points must be finite times")
    if b_old == a_old:
        raise SubtitleError("the two sync points need different source times")
    scale = (b_new - a_new) / (b_old - a_old)
    if scale <= 0:
        raise SubtitleError("the sync points would reverse the subtitle order")
    if not 0.5 <= scale <= 2.0:
        raise SubtitleError(f"the sync points change the speed by x{scale:.3f}; check them (allowed x0.5 to x2)")
    out: list[Cue] = []
    for cue in cues:
        start = max(0.0, round(a_new + (cue.start - a_old) * scale, 3))
        end = round(a_new + (cue.end - a_old) * scale, 3)
        if end > start:
            out.append(replace(cue, start=start, end=end))
    return out


def retime_cues(
    cues: Iterable[Cue],
    *,
    cps: float = DEFAULT_CPS,
    min_duration: float = 1.0,
    max_duration: float = 7.0,
    gap: float = 0.12,
) -> list[Cue]:
    """Keep every cue's start (its sync point) and reset its end by reading speed.

    Useful after translating: the new text may need more or less time than the original. An end
    never runs into the next cue of the same style (it stops ``gap`` seconds before it), and
    location titles keep their timing.
    """
    for name, val in (("cps", cps), ("min_duration", min_duration), ("max_duration", max_duration)):
        if not math.isfinite(val) or val <= 0:
            raise SubtitleError(f"{name} must be a positive number")
    if not math.isfinite(gap) or gap < 0 or min_duration > max_duration:
        raise SubtitleError("gap must be 0 or more and min_duration at most max_duration")
    ordered = sorted(cues, key=lambda c: (c.start, c.end))
    out: list[Cue] = []
    for i, cue in enumerate(ordered):
        if cue.style == "Title":
            out.append(cue)
            continue
        want = min(max_duration, max(min_duration, _reading_units(cue.text) / cps))
        end = cue.start + want
        # The next cue of this style that starts later; one that starts at the same moment (two
        # speakers shown at once) can't bound this cue's end.
        nxt = next((c for c in ordered[i + 1 :] if c.style == cue.style and c.start > cue.start), None)
        if nxt is not None:
            end = min(end, nxt.start - gap)
        end = round(end, 3)
        if end <= cue.start:  # the next cue starts too soon to fit a gap: keep the original end
            end = min(cue.end, nxt.start) if nxt is not None else cue.end
        out.append(replace(cue, end=end))
    return out


def merge_dual(primary: Iterable[Cue], secondary: Iterable[Cue]) -> list[Cue]:
    """One dual-language track: ``primary`` stays at the bottom, ``secondary`` goes top-centre.

    Location titles come from ``primary`` only, so they aren't shown twice.
    """
    out = list(primary)
    out += [replace(c, style=TOP_STYLE) for c in secondary if c.style != TITLE_STYLE]
    return sorted(out, key=lambda c: (c.start, c.end, c.style))


def diff_cues(old: Sequence[Cue], new: Sequence[Cue], *, tolerance: float = 0.001) -> list[dict[str, Any]]:
    """What changed from ``old`` to ``new``, cue by cue, for reviewing an edit or a translation pass.

    Cues are lined up by their text (in time order, ignoring formatting tags and line breaks), so an
    inserted or deleted cue doesn't shift the rest. Each entry has ``change`` (``"text"``,
    ``"time"``, ``"text+time"``, ``"added"`` or ``"removed"``), ``index`` (1-based in ``new``, or in
    ``old`` for a removed cue), ``start`` and the ``old`` / ``new`` text and times as they apply.
    Where the text differs, an old cue is paired with the new cue it overlaps most in time; one
    that overlaps none is listed as removed (or added). Times within ``tolerance`` seconds count as
    the same.
    """
    if not math.isfinite(tolerance) or tolerance < 0:
        raise SubtitleError("tolerance must be a finite number of 0 or more")
    a = sorted(enumerate(old, start=1), key=lambda p: (p[1].start, p[0]))
    b = sorted(enumerate(new, start=1), key=lambda p: (p[1].start, p[0]))

    def key(cue: Cue) -> str:
        return " ".join(visible_text(cue.text).split())

    out: list[dict[str, Any]] = []

    def removed(i: int, cue: Cue) -> None:
        out.append({"change": "removed", "index": i, "start": cue.start, "old_text": cue.text,
                    "old_start": cue.start, "old_end": cue.end})

    def added(i: int, cue: Cue) -> None:
        out.append({"change": "added", "index": i, "start": cue.start, "new_text": cue.text,
                    "new_start": cue.start, "new_end": cue.end})

    def paired(oi: Cue, ni: int, nc: Cue) -> None:
        text = oi.text != nc.text
        timed = abs(oi.start - nc.start) > tolerance or abs(oi.end - nc.end) > tolerance
        if not (text or timed):
            return
        entry: dict[str, Any] = {"change": "text+time" if text and timed else "text" if text else "time",
                                 "index": ni, "start": nc.start}
        if text:
            entry.update(old_text=oi.text, new_text=nc.text)
        if timed:
            entry.update(old_start=oi.start, old_end=oi.end, new_start=nc.start, new_end=nc.end)
        out.append(entry)

    matcher = difflib.SequenceMatcher(a=[key(c) for _, c in a], b=[key(c) for _, c in b], autojunk=False)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            for (_, oc), (ni, nc) in zip(a[i1:i2], b[j1:j2]):
                paired(oc, ni, nc)
            continue
        # Changed run: pair each old cue with the new cue it overlaps most in time; a cue that
        # overlaps none on the other side was removed or added.
        news = b[j1:j2]
        used: set[int] = set()
        lone_old = []
        for oi, oc in a[i1:i2]:
            overlaps = [(min(oc.end, nc.end) - max(oc.start, nc.start), -k) for k, (_, nc) in enumerate(news) if k not in used]
            best = max(overlaps, default=(0.0, 0))
            if best[0] > 0:
                used.add(-best[1])
                paired(oc, *news[-best[1]])
            else:
                lone_old.append((oi, oc))
        lone_new = [n for k, n in enumerate(news) if k not in used]
        for oi, oc in lone_old:
            removed(oi, oc)
        for ni, nc in lone_new:
            added(ni, nc)
    out.sort(key=lambda e: (e["start"], e["change"] != "removed"))
    return out


def subtitle_stats(cues: Sequence[Cue]) -> dict[str, object]:
    """Numbers for a quick review: counts, span, on-screen time, reading speed and line width."""
    dialogue = [c for c in cues if c.style != TITLE_STYLE]
    speeds = sorted(
        ((round(_reading_units(c.text) / c.duration, 1), i) for i, c in enumerate(cues, start=1) if c.style != TITLE_STYLE),
        reverse=True,
    )
    widths = [text_width(line.strip()) for c in dialogue for line in c.text.splitlines() if line.strip()]
    return {
        "cues": len(cues),
        "titles": len(cues) - len(dialogue),
        "styles": sorted({c.style for c in cues}),
        "first_start": min((c.start for c in cues), default=None),
        "last_end": max((c.end for c in cues), default=None),
        "on_screen_s": round(sum(c.duration for c in dialogue), 3),
        "mean_cps": round(sum(s for s, _ in speeds) / len(speeds), 1) if speeds else None,
        "max_cps": speeds[0][0] if speeds else None,
        "fastest_cues": [i for _, i in speeds[:3]],
        "widest_line": max(widths, default=0),
        "max_lines": max((len([ln for ln in c.text.splitlines() if ln.strip()]) for c in dialogue), default=0),
    }


LINT_DEFAULTS: dict[str, float] = {
    "max_cps": 20.0, "max_width": 42, "max_lines": 2, "min_duration": 0.7,
    "min_gap": 0,  # off by default; delivery specs often ask for 2 frames (0.083 s at 24 fps)
    "fps": 0,  # off by default; when set, every start and end must sit on a frame boundary
}


def lint_cues(cues: Sequence[Cue], **limits: float | None) -> list[str]:
    """:func:`validate_cues` with the ``vf subtitle check`` defaults; a limit of 0 or None is off."""
    unknown = set(limits) - set(LINT_DEFAULTS)
    if unknown:
        raise SubtitleError(f"unknown lint limit(s): {', '.join(sorted(unknown))}")
    merged = {**LINT_DEFAULTS, **limits}
    for key, val in merged.items():
        if val is not None and (
            isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0
        ):
            raise SubtitleError(f"lint limit {key} must be a finite number of 0 or more")
    return validate_cues(
        cues,
        max_cps=merged["max_cps"] or None,
        max_width=int(merged["max_width"]) if merged["max_width"] else None,
        max_lines=int(merged["max_lines"]) if merged["max_lines"] else None,
        min_duration=merged["min_duration"] or None,
        min_gap=merged["min_gap"] or None,
        fps=merged["fps"] or None,
    )



def fix_cues(
    cues: Sequence[Cue],
    *,
    gap: float = 0.12,
    min_duration: float | None = LINT_DEFAULTS["min_duration"],
    max_cps: float | None = LINT_DEFAULTS["max_cps"],
    min_gap: float | None = None,
) -> tuple[list[Cue], list[str]]:
    """Fix timing problems that :func:`lint_cues` reports, without moving any start time.

    Within each style (dialogue, titles and the top language are separate): a cue that runs into
    the next one ends ``gap`` seconds before it starts; a cue shown too briefly or read too fast
    (``min_duration``, ``max_cps``) is held longer, as far as the next cue allows. With ``min_gap``,
    a cue that ends less than that before the next one starts is trimmed to leave it. Starts, text
    and order never change. Returns the fixed cues (same order as given) and one note per change,
    numbered like :func:`validate_cues` (1-based, file order).
    """
    for name, value in (("gap", gap), ("min_duration", min_duration), ("max_cps", max_cps), ("min_gap", min_gap)):
        if value is not None and (isinstance(value, bool) or not math.isfinite(value) or value < 0):
            raise SubtitleError(f"{name} must be a finite number of 0 or more")
    items = list(cues)
    ends = [c.end for c in items]
    notes: list[str] = []
    by_style: dict[str, list[int]] = {}
    for i, cue in enumerate(items):
        by_style.setdefault(cue.style, []).append(i)
    for indexes in by_style.values():
        indexes.sort(key=lambda i: (items[i].start, i))
        for pos, i in enumerate(indexes):
            cue = items[i]
            nxt = items[indexes[pos + 1]].start if pos + 1 < len(indexes) else None
            limit = None if nxt is None else round(nxt - max(gap, min_gap or 0.0), 3)
            end = ends[i]
            if limit is not None and end > nxt:
                if limit > cue.start:
                    end = limit
                    notes.append(f"Cue {i + 1}: ends at {end:.3f}s so it no longer overlaps the next cue")
                else:
                    notes.append(f"Cue {i + 1}: starts too close to the next cue to fix by trimming; left as is")
            elif limit is not None and min_gap and round(nxt - end, 3) < min_gap:
                if limit > cue.start:
                    end = limit
                    notes.append(f"Cue {i + 1}: ends at {end:.3f}s so at least {min_gap:g}s separate it from the next cue")
                else:
                    notes.append(f"Cue {i + 1}: too close to the next cue to leave a {min_gap:g}s gap; left as is")
            want = 0.0
            if min_duration:
                want = min_duration
            if max_cps:
                want = max(want, _reading_units(cue.text) / max_cps)
            if want and end - cue.start < want - 1e-9:
                room = math.ceil((cue.start + want) * 1000) / 1000
                while room - cue.start < want:  # float subtraction can land a hair short; lint must pass
                    room = round(room + 0.001, 3)
                target = room if limit is None else min(room, max(limit, end))
                if target > end:
                    notes.append(
                        f"Cue {i + 1}: held to {target - cue.start:.2f}s (was {end - cue.start:.2f}s)"
                        + ("" if target >= room else ", as long as the next cue allows")
                    )
                    end = target
            ends[i] = end
    return [replace(c, end=e) if e != c.end else c for c, e in zip(items, ends, strict=True)], notes


def validate_cues(
    cues: Sequence[Cue],
    *,
    max_cps: float | None = None,
    max_width: int | None = None,
    max_lines: int | None = None,
    min_duration: float | None = None,
    min_gap: float | None = None,
    fps: float | None = None,
) -> list[str]:
    """Return human-readable warnings, numbered by cue position (1-based, file order).

    Always: cues of the same style that overlap. Optionally: reading faster than ``max_cps``
    columns per second, a line wider than ``max_width`` columns (wide CJK characters count as 2),
    more than ``max_lines`` lines, a cue shown for less than ``min_duration`` seconds, or a cue
    that starts less than ``min_gap`` seconds after the previous one (same style) ends, or a start
    or end more than a millisecond off a frame boundary at ``fps`` (fix with :func:`snap_cues`).
    """
    warnings: list[str] = []
    ordered = sorted(enumerate(cues, start=1), key=lambda item: (item[1].start, item[0]))
    last_by_style: dict[str, tuple[int, Cue]] = {}
    for index, cue in ordered:
        prev = last_by_style.get(cue.style)
        if prev is not None and cue.start < prev[1].end:
            warnings.append(
                f"Cue {index} starts at {cue.start:.3f}s before cue {prev[0]} ends at {prev[1].end:.3f}s"
            )
        elif prev is not None and min_gap is not None and round(cue.start - prev[1].end, 3) < min_gap:
            warnings.append(
                f"Cue {index} starts {cue.start - prev[1].end:.3f}s after cue {prev[0]} ends "
                f"(minimum gap {min_gap:g}s)"
            )
        if prev is None or cue.end > prev[1].end:
            last_by_style[cue.style] = (index, cue)
        if max_cps is not None:
            speed = round(_reading_units(cue.text) / cue.duration, 6)  # 1 / 0.05 is a hair over 20 in floats
            if speed > max_cps:
                warnings.append(f"Cue {index} reads at {speed:.1f} columns/s (limit {max_cps:g})")
        lines = [line for line in cue.text.splitlines() if line.strip()]
        if max_width is not None:
            widest = max((text_width(line.strip()) for line in lines), default=0)
            if widest > max_width:
                warnings.append(f"Cue {index} has a line {widest} columns wide (limit {max_width})")
        if max_lines is not None and len(lines) > max_lines:
            warnings.append(f"Cue {index} has {len(lines)} lines (limit {max_lines})")
        if fps is not None:
            off = [
                name for name, t in (("start", cue.start), ("end", cue.end))
                if abs(t * fps - round(t * fps)) / fps > 0.0015  # times are kept to the millisecond
            ]
            if off:
                verb = "is" if len(off) == 1 else "are"
                warnings.append(f"Cue {index} {' and '.join(off)} {verb} not on a frame at {fps:g} fps")
        if min_duration is not None and cue.duration < min_duration:
            warnings.append(f"Cue {index} is shown for {cue.duration:.2f}s (minimum {min_duration:g}s)")
    return warnings


# --------------------------------------------------------------------------------------------
# SRT
# --------------------------------------------------------------------------------------------

_SRT_TIME = re.compile(r"^\s*(\d{1,3}):(\d{1,2}):(\d{1,2})(?:[,.](\d{1,3}))?\s*$")
_SRT_ARROW = re.compile(r"^\s*(\S+)\s*-->\s*(\S+)")


def format_srt_time(seconds: float) -> str:
    total_ms = int(round(max(0.0, seconds) * 1000))
    h, rem = divmod(total_ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def parse_srt_time(value: str) -> float:
    match = _SRT_TIME.match(value)
    if not match:
        raise SubtitleError(f"Invalid SRT timestamp: {value!r}")
    h, m, s, frac = match.groups()
    if int(m) > 59 or int(s) > 59:
        raise SubtitleError(f"Invalid SRT timestamp: {value!r}")
    ms = int((frac or "0").ljust(3, "0"))
    return round(int(h) * 3600 + int(m) * 60 + int(s) + ms / 1000, 3)


SRT_TITLE_TAG = "{\\an7}"  # top-left position tag understood by VLC, mpv, libass and most players
SRT_TOP_TAG = "{\\an8}"  # top-centre: the second language of a dual-language file
_SRT_STYLE_TAGS = {TITLE_STYLE: SRT_TITLE_TAG, TOP_STYLE: SRT_TOP_TAG}


def to_srt(cues: Iterable[Cue]) -> str:
    """Serialize cues as SubRip, ordered by start time and numbered from 1.

    SubRip has no styles, so cues in the ``Title`` style get a leading ``{\\an7}`` tag (top-left)
    and ``Top`` cues a ``{\\an8}`` tag (top-centre), which VLC, mpv and libass honour;
    :func:`parse_srt` reads both back.
    """
    blocks = []
    ordered = sorted(cues, key=lambda c: (c.start, c.end))
    for number, cue in enumerate(ordered, start=1):
        text = "\n".join(line for line in cue.text.splitlines() if line.strip())
        if cue.style in _SRT_STYLE_TAGS:
            text = _SRT_STYLE_TAGS[cue.style] + text
        blocks.append(f"{number}\n{format_srt_time(cue.start)} --> {format_srt_time(cue.end)}\n{text}\n")
    return "\n".join(blocks)


def parse_srt(text: str) -> list[Cue]:
    """Parse SubRip text (tolerates a BOM, CRLF, missing indexes and '.' millisecond separators)."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    cues: list[Cue] = []
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        block_line = i + 1
        if lines[i].strip().isdigit() and i + 1 < len(lines) and "-->" in lines[i + 1]:
            i += 1
        arrow = _SRT_ARROW.match(lines[i])
        if not arrow:
            raise SubtitleError(f"Line {block_line}: expected 'start --> end' timing line")
        start = parse_srt_time(arrow.group(1))
        end = parse_srt_time(arrow.group(2))
        i += 1
        body: list[str] = []
        while i < len(lines) and lines[i].strip():
            body.append(lines[i].rstrip())
            i += 1
        if not body:
            continue
        style = DEFAULT_STYLE
        for tag_style, tag in _SRT_STYLE_TAGS.items():
            if body[0].startswith(tag):
                body[0] = body[0][len(tag):].lstrip()
                style = tag_style
                break
        try:
            cues.append(Cue(start=start, end=end, text="\n".join(body), style=style))
        except SubtitleError as exc:
            raise SubtitleError(f"Line {block_line}: {exc}") from exc
    return cues


# --------------------------------------------------------------------------------------------
# ASS (Advanced SubStation Alpha) — what FFmpeg/libass burns in
# --------------------------------------------------------------------------------------------

_ASS_STYLE_FORMAT = (
    "Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
    "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"
)
_ASS_EVENT_FIELDS = ["Layer", "Start", "End", "Style", "Name", "MarginL", "MarginR", "MarginV", "Effect", "Text"]


def format_ass_time(seconds: float) -> str:
    total_cs = int(round(max(0.0, seconds) * 100))
    h, rem = divmod(total_cs, 360_000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h:d}:{m:02d}:{s:02d}.{cs:02d}"


def parse_ass_time(value: str) -> float:
    match = re.fullmatch(r"\s*(\d+):(\d{1,2}):(\d{1,2})(?:\.(\d{1,3}))?\s*", value)
    if not match:
        raise SubtitleError(f"Invalid ASS timestamp: {value!r}")
    h, m, s, frac = match.groups()
    if int(m) > 59 or int(s) > 59:
        raise SubtitleError(f"Invalid ASS timestamp: {value!r}")
    return round(int(h) * 3600 + int(m) * 60 + int(s) + int((frac or "0").ljust(3, "0")[:3]) / 1000, 3)


def _ass_escape(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    out = []
    for line in lines:
        # Neutralize override blocks and \N / \n / \h escapes coming from user text.
        line = line.replace("\\", "\\\u2060").replace("{", "\\{").replace("}", "\\}")
        out.append(line)
    return "\\N".join(out)


def _ass_unescape(text: str) -> str:
    text = re.sub(r"(?<!\\)\{[^}]*\}", "", text)  # drop override tags like {\an8}
    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", "\u00a0")
    return text.replace("\\{", "{").replace("\\}", "}").replace("\\\u2060", "\\")


def _ass_style_line(
    name: str,
    *,
    font: str,
    size: int,
    alignment: int,
    margin_l: int,
    margin_r: int,
    margin_v: int,
    outline: float,
    shadow: float,
    bold: bool = False,
) -> str:
    return (
        f"Style: {name},{font},{size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,"
        f"{-1 if bold else 0},0,0,0,100,100,0,0,1,{outline:g},{shadow:g},{alignment},"
        f"{margin_l},{margin_r},{margin_v},1"
    )


def to_ass(
    cues: Iterable[Cue],
    *,
    width: int = 1920,
    height: int = 1080,
    font: str = "Arial",
    font_size: int | None = None,
    title_font_size: int | None = None,
    title: str = "VideoFactory subtitles",
) -> str:
    """Serialize cues as ASS with a bottom-centre ``Default`` style and a top-left ``Title`` style.

    Sizes and margins scale with ``height`` so 720p and 4K renders look the same. Any other style
    name used by a cue is emitted as a copy of ``Default`` so the file always loads.
    """
    if width <= 0 or height <= 0:
        raise SubtitleError("width and height must be > 0")
    if any(c in font for c in ",\n\r"):
        raise SubtitleError("Font name must not contain commas or newlines")
    cue_list = sorted(cues, key=lambda c: (c.start, c.end))
    size = font_size or max(12, round(height * 0.05))
    tsize = title_font_size or max(10, round(height * 0.04))
    margin_v = max(10, round(height * 0.045))
    margin_h = max(10, round(width * 0.04))
    outline = max(1.0, round(height / 360, 1))
    shadow = max(0.5, round(height / 1080, 1))

    styles = [
        _ass_style_line(
            DEFAULT_STYLE, font=font, size=size, alignment=2, margin_l=margin_h, margin_r=margin_h,
            margin_v=margin_v, outline=outline, shadow=shadow,
        ),
        _ass_style_line(
            TITLE_STYLE, font=font, size=tsize, alignment=7, margin_l=margin_h, margin_r=margin_h,
            margin_v=margin_v, outline=outline, shadow=shadow, bold=True,
        ),
    ]
    if any(c.style == TOP_STYLE for c in cue_list):
        styles.append(
            _ass_style_line(
                TOP_STYLE, font=font, size=round(size * 0.85), alignment=8, margin_l=margin_h,
                margin_r=margin_h, margin_v=margin_v, outline=outline, shadow=shadow,
            )
        )
    for extra in sorted({c.style for c in cue_list} - {DEFAULT_STYLE, TITLE_STYLE, TOP_STYLE}):
        styles.append(
            _ass_style_line(
                extra, font=font, size=size, alignment=2, margin_l=margin_h, margin_r=margin_h,
                margin_v=margin_v, outline=outline, shadow=shadow,
            )
        )

    safe_title = " ".join(title.split())
    header = [
        "[Script Info]",
        f"Title: {safe_title}",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        f"Format: {_ASS_STYLE_FORMAT}",
        *styles,
        "",
        "[Events]",
        f"Format: {', '.join(_ASS_EVENT_FIELDS)}",
    ]
    events = [
        f"Dialogue: {1 if cue.style == TITLE_STYLE else 0},{format_ass_time(cue.start)},"
        f"{format_ass_time(cue.end)},{cue.style},,0,0,0,,{_ass_escape(cue.text)}"
        for cue in cue_list
    ]
    return "\n".join(header + events) + "\n"


def parse_ass(text: str) -> list[Cue]:
    """Parse the ``Dialogue`` events of an ASS/SSA file (override tags are stripped)."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    fields: list[str] | None = None
    in_events = False
    cues: list[Cue] = []
    for line_no, line in enumerate(text.split("\n"), start=1):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_events = stripped.lower() == "[events]"
            continue
        if not in_events:
            continue
        if stripped.lower().startswith("format:"):
            fields = [f.strip().lower() for f in stripped.split(":", 1)[1].split(",")]
            continue
        if not stripped.lower().startswith("dialogue:"):
            continue
        if fields is None:
            raise SubtitleError(f"Line {line_no}: Dialogue before Format line in [Events]")
        values = stripped.split(":", 1)[1].lstrip().split(",", len(fields) - 1)
        if len(values) != len(fields) or "text" not in fields:
            raise SubtitleError(f"Line {line_no}: Dialogue has {len(values)} fields, expected {len(fields)}")
        row = dict(zip(fields, values, strict=True))
        body = _ass_unescape(row["text"]).strip()
        if not body:
            continue
        style = (row.get("style") or DEFAULT_STYLE).strip() or DEFAULT_STYLE
        try:
            cues.append(
                Cue(
                    start=parse_ass_time(row.get("start", "")),
                    end=parse_ass_time(row.get("end", "")),
                    text=body,
                    style=style.lstrip("*"),
                )
            )
        except SubtitleError as exc:
            raise SubtitleError(f"Line {line_no}: {exc}") from exc
    return cues


# --------------------------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------------------------


# --------------------------------------------------------------------------------------------
# WebVTT (web players, HTML5 <track>)
# --------------------------------------------------------------------------------------------

SUBTITLE_SUFFIXES = (".srt", ".ass", ".vtt")
_VTT_TIME = re.compile(r"^(?:(\d+):)?([0-5]\d):([0-5]\d)\.(\d{3})$")
_VTT_SETTINGS = {TITLE_STYLE: " line:0 position:4% align:start", TOP_STYLE: " line:0"}


def format_vtt_time(seconds: float) -> str:
    return format_srt_time(seconds).replace(",", ".")


def parse_vtt_time(value: str) -> float:
    match = _VTT_TIME.match(value.strip())
    if not match:
        raise SubtitleError(f"Invalid WebVTT timestamp: {value!r}")
    h, m, s, ms = match.groups()
    return round(int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000, 3)


def to_vtt(cues: Iterable[Cue]) -> str:
    """Serialize cues as WebVTT; titles sit top-left and ``Top`` cues top-centre via cue settings."""
    blocks = ["WEBVTT\n"]
    for cue in sorted(cues, key=lambda c: (c.start, c.end)):
        text = "\n".join(line for line in cue.text.splitlines() if line.strip())
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        settings = _VTT_SETTINGS.get(cue.style, "")
        blocks.append(f"{format_vtt_time(cue.start)} --> {format_vtt_time(cue.end)}{settings}\n{text}\n")
    return "\n".join(blocks)


def parse_vtt(text: str) -> list[Cue]:
    """Parse WebVTT: skips NOTE/STYLE/REGION blocks and cue ids, drops inline tags."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = [b for b in re.split(r"\n{2,}", text.strip("\n")) if b.strip()]
    if not blocks or not blocks[0].startswith("WEBVTT"):
        raise SubtitleError("Not a WebVTT file: the first line must start with WEBVTT")
    cues: list[Cue] = []
    for block in blocks[1:]:
        lines = block.split("\n")
        if lines[0].startswith(("NOTE", "STYLE", "REGION")):
            continue
        if "-->" not in lines[0]:
            lines = lines[1:]  # cue identifier
        if not lines or "-->" not in lines[0]:
            raise SubtitleError(f"Expected a 'start --> end' line in WebVTT block: {block[:40]!r}")
        left, _, right = lines[0].partition("-->")
        parts = right.split()
        if not parts:
            raise SubtitleError(f"Missing end time in WebVTT line: {lines[0]!r}")
        start, end = parse_vtt_time(left), parse_vtt_time(parts[0])
        settings = dict(p.split(":", 1) for p in parts[1:] if ":" in p)
        style = DEFAULT_STYLE
        if settings.get("line", "").rstrip("%") == "0":
            style = TITLE_STYLE if settings.get("align") in ("start", "left") else TOP_STYLE
        body = re.sub(r"<[^>]*>", "", "\n".join(lines[1:]))
        body = body.replace("&lt;", "<").replace("&gt;", ">").replace("&nbsp;", " ").replace("&amp;", "&")
        if body.strip():
            cues.append(Cue(start=start, end=end, text=body.strip("\n"), style=style))
    return cues


def read_subtitles(path: Path) -> list[Cue]:
    """Read a ``.srt``, ``.ass``/``.ssa`` or ``.vtt`` file (UTF-8, BOM allowed).

    A ``.csv``/``.tsv`` dialogue sheet is read too, timed with the default reading speed
    (see :func:`parse_sheet`).
    """
    p = Path(path)
    data = p.read_text(encoding="utf-8-sig")
    ext = p.suffix.lower()
    if ext in SHEET_SUFFIXES:
        return parse_sheet(data, SHEET_SUFFIXES[ext])
    if ext == ".srt":
        return parse_srt(data)
    if ext in (".ass", ".ssa"):
        return parse_ass(data)
    if ext == ".vtt":
        return parse_vtt(data)
    raise SubtitleError(
        f"Unsupported subtitle format: {p.suffix or '(none)'} (use .srt, .ass, .vtt or a .csv/.tsv sheet)"
    )


def write_subtitles(cues: Iterable[Cue], path: Path, **ass_options: object) -> Path:
    """Write cues as ``.srt``, ``.ass`` or ``.vtt`` (chosen by suffix), UTF-8 with LF line endings."""
    p = Path(path)
    ext = p.suffix.lower()
    if ext in (".srt", ".vtt"):
        if ass_options:
            raise SubtitleError(f"ASS options are not valid for {ext} output")
        content = to_srt(cues) if ext == ".srt" else to_vtt(cues)
    elif ext == ".ass":
        content = to_ass(cues, **ass_options)  # type: ignore[arg-type]
    else:
        raise SubtitleError(f"Unsupported subtitle format: {p.suffix or '(none)'} (use .srt, .ass or .vtt)")
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    return p
