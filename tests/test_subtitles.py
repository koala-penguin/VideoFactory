"""Offline tests for the multi-language subtitle engine (videofactory.subtitles)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from videofactory.subtitles import (
    TITLE_STYLE,
    Cue,
    SubtitleError,
    auto_time,
    format_ass_time,
    format_srt_time,
    location_title,
    parse_ass,
    parse_ass_time,
    parse_script,
    parse_srt,
    parse_srt_time,
    read_subtitles,
    shift_cues,
    text_width,
    to_ass,
    to_srt,
    validate_cues,
    wrap_text,
    write_subtitles,
)


# --- Cue model -------------------------------------------------------------------------------


def test_cue_rejects_bad_timing_and_empty_text() -> None:
    with pytest.raises(SubtitleError):
        Cue(start=-0.1, end=1.0, text="x")
    with pytest.raises(SubtitleError):
        Cue(start=2.0, end=2.0, text="x")
    with pytest.raises(SubtitleError):
        Cue(start=0.0, end=1.0, text="   ")
    with pytest.raises(SubtitleError):
        Cue(start=0.0, end=1.0, text="x", style="Bad,Style")
    for bad_end in (float("inf"), float("nan")):
        with pytest.raises(SubtitleError, match="finite"):
            Cue(start=0.0, end=bad_end, text="x")


def test_location_title_uses_title_style() -> None:
    cue = location_title("Seoul, 2049", 1.5, duration=2.0)
    assert cue.style == TITLE_STYLE
    assert (cue.start, cue.end) == (1.5, 3.5)


# --- Width & wrapping ------------------------------------------------------------------------


def test_text_width_counts_wide_characters_as_two_columns() -> None:
    assert text_width("hello") == 5
    assert text_width("안녕하세요") == 10
    assert text_width("東京") == 4
    assert text_width("e\u0301") == 1  # combining accent adds no width


def test_wrap_text_keeps_short_lines_and_balances_two_lines() -> None:
    assert wrap_text("Short line.") == ["Short line."]
    lines = wrap_text("The quick brown fox jumps over the lazy dog near the river bank", max_width=42)
    assert len(lines) == 2
    assert all(text_width(line) <= 42 for line in lines)
    # Balanced, and the bottom line is never shorter than the top on a tie.
    assert abs(text_width(lines[0]) - text_width(lines[1])) <= 8
    assert " ".join(lines) == "The quick brown fox jumps over the lazy dog near the river bank"


def test_wrap_text_keeps_hangul_words_intact() -> None:
    text = "오늘 밤 서울의 하늘은 유난히 맑고 별빛이 가득했다 우리는 옥상에서 오래 이야기를 나눴다"
    lines = wrap_text(text, max_width=30)
    assert all(text_width(line) <= 30 for line in lines)
    original_words = text.split()
    assert [w for line in lines for w in line.split()] == original_words


def test_wrap_text_breaks_chinese_japanese_between_characters_without_leading_punctuation() -> None:
    text = "東京の夜はとても静かで、私たちは長い間ずっと話し続けていた。"
    lines = wrap_text(text, max_width=24)
    assert len(lines) >= 2
    assert all(text_width(line) <= 24 for line in lines)
    assert "".join(lines) == text
    assert not any(line[0] in "、。" for line in lines)


def test_wrap_text_respects_explicit_newlines_and_greedy_overflow() -> None:
    assert wrap_text("one\ntwo") == ["one", "two"]
    long = " ".join(["word"] * 40)
    lines = wrap_text(long, max_width=20, max_lines=2)
    assert len(lines) > 2
    assert all(text_width(line) <= 20 for line in lines)
    with pytest.raises(SubtitleError):
        wrap_text("x", max_width=1)


# --- Auto timing -----------------------------------------------------------------------------


def test_auto_time_is_sequential_and_clamped() -> None:
    cues = auto_time(["Hi.", "", "A much longer line that takes a little more time to read aloud."], start=1.0)
    assert len(cues) == 2
    assert cues[0].start == 1.0
    assert cues[0].duration == pytest.approx(1.0)  # clamped to min_duration
    assert cues[1].start == pytest.approx(cues[0].end + 0.12)
    assert 1.0 < cues[1].duration <= 7.0
    assert validate_cues(cues) == []


def test_auto_time_splits_long_lines_into_several_cues() -> None:
    paragraph = " ".join(["subtitle"] * 30)
    cues = auto_time([paragraph], max_width=30, max_lines=2, max_duration=5.0)
    assert len(cues) >= 3
    for cue in cues:
        assert len(cue.text.split("\n")) <= 2
        assert cue.duration <= 5.0
    assert all(b.start > a.end for a, b in zip(cues, cues[1:]))


def test_auto_time_gives_wide_text_more_time_than_same_length_latin() -> None:
    latin = auto_time(["abcdefghijklmnopqrst"], cps=10)[0]
    korean = auto_time(["가나다라마바사아자차카타파하가나다라마바"], cps=10)[0]
    assert korean.duration > latin.duration


@pytest.mark.parametrize(
    "kwargs",
    [{"cps": 0}, {"min_duration": 0}, {"min_duration": 3, "max_duration": 2}, {"gap": -1}, {"max_lines": 0}],
)
def test_auto_time_rejects_invalid_settings(kwargs: dict) -> None:
    with pytest.raises(SubtitleError):
        auto_time(["x"], **kwargs)


def test_shift_cues_clips_and_drops() -> None:
    cues = [Cue(0.5, 1.0, "gone"), Cue(1.0, 3.0, "clipped"), Cue(4.0, 5.0, "moved")]
    shifted = shift_cues(cues, -1.5)
    assert [c.text for c in shifted] == ["clipped", "moved"]
    assert (shifted[0].start, shifted[0].end) == (0.0, 1.5)
    assert (shifted[1].start, shifted[1].end) == (2.5, 3.5)
    # A cue that would end within half a millisecond of 0 is dropped, not turned into a 0-length cue.
    assert shift_cues([Cue(1.0, 2.0, "edge")], -1.9997) == []


def test_validate_cues_reports_overlap_and_fast_reading() -> None:
    cues = [Cue(0.0, 2.0, "first"), Cue(1.5, 3.0, "second"), location_title("Busan", 0.5)]
    warnings = validate_cues(cues)
    assert len(warnings) == 1 and "Cue 2" in warnings[0]  # the title may overlap dialogue
    fast = validate_cues([Cue(0.0, 0.5, "This is far too much text to read")], max_cps=17)
    assert fast and "columns/s" in fast[0]


# --- SRT -------------------------------------------------------------------------------------


def test_srt_time_round_trip() -> None:
    assert format_srt_time(3723.456) == "01:02:03,456"
    assert format_srt_time(1.2344) == "00:00:01,234"
    assert parse_srt_time("01:02:03,456") == pytest.approx(3723.456)
    assert parse_srt_time("00:00:01.5") == pytest.approx(1.5)
    for bad in ("1:2", "00:61:00,000", "aa:bb:cc,ddd"):
        with pytest.raises(SubtitleError):
            parse_srt_time(bad)


def test_srt_round_trip_multilanguage() -> None:
    cues = [
        Cue(1.0, 2.5, "Hello,\nworld"),
        Cue(3.0, 4.25, "안녕하세요"),
        Cue(5.0, 6.0, "こんにちは、世界"),
    ]
    srt = to_srt(cues)
    assert srt.startswith("1\n00:00:01,000 --> 00:00:02,500\nHello,\nworld\n")
    assert parse_srt(srt) == cues


def test_parse_srt_tolerates_bom_crlf_missing_index_and_positions() -> None:
    data = "\ufeff1\r\n00:00:01,000 --> 00:00:02,000 X1:10 X2:20\r\nFirst\r\n\r\n00:00:03.000 --> 00:00:04.000\r\nSecond\r\n"
    cues = parse_srt(data)
    assert [(c.start, c.end, c.text) for c in cues] == [(1.0, 2.0, "First"), (3.0, 4.0, "Second")]


def test_parse_srt_reports_line_numbers() -> None:
    with pytest.raises(SubtitleError, match="Line 1"):
        parse_srt("1\nnot a timing line\ntext\n")
    with pytest.raises(SubtitleError, match="Line 1"):
        parse_srt("00:00:05,000 --> 00:00:04,000\nbackwards\n")


# --- ASS -------------------------------------------------------------------------------------


def test_ass_time_format_and_parse_bounds() -> None:
    assert format_ass_time(3723.456) == "1:02:03.46"
    assert format_ass_time(0) == "0:00:00.00"
    assert parse_ass_time("1:02:03.46") == pytest.approx(3723.46)
    for bad in ("0:60:00.00", "0:00:75.00", "x:00:00.00"):
        with pytest.raises(SubtitleError):
            parse_ass_time(bad)


def test_to_ass_has_scaled_styles_and_title_layer() -> None:
    cues = [Cue(0.0, 2.0, "Line one\nLine two"), location_title("Seoul, 2049", 0.0)]
    ass = to_ass(cues, width=1280, height=720)
    assert "PlayResX: 1280" in ass and "PlayResY: 720" in ass
    assert "Style: Default,Arial,36," in ass  # 5% of 720
    assert "Style: Title,Arial,29," in ass  # 4% of 720, top-left alignment 7
    assert ",7,51,51,32,1" in ass
    assert "Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,Line one\\NLine two" in ass
    assert "Dialogue: 1,0:00:00.00,0:00:03.00,Title,,0,0,0,,Seoul, 2049" in ass


def test_to_ass_escapes_override_braces_and_backslashes() -> None:
    ass = to_ass([Cue(0.0, 1.0, r"{\an8}hack \N not a break")])
    event = [line for line in ass.splitlines() if line.startswith("Dialogue:")][0]
    assert "{\\an8}" not in event
    assert "\\{" in event and "\\}" in event
    assert parse_ass(ass)[0].text == r"{\an8}hack \N not a break"


def test_to_ass_declares_extra_styles_and_rejects_bad_font() -> None:
    ass = to_ass([Cue(0.0, 1.0, "x", style="Narrator")])
    assert "Style: Narrator," in ass
    with pytest.raises(SubtitleError):
        to_ass([Cue(0.0, 1.0, "x")], font="Bad,Font")


def test_ass_round_trip_keeps_styles_and_text() -> None:
    cues = [Cue(0.5, 2.0, "첫 줄\n둘째 줄"), location_title("부산, 1999", 0.0, 2.5)]
    parsed = parse_ass(to_ass(cues))
    assert sorted(parsed, key=lambda c: c.style) == sorted(cues, key=lambda c: c.style)


def test_parse_ass_strips_override_tags_and_honours_format_order() -> None:
    data = (
        "[Script Info]\nScriptType: v4.00+\n\n[Events]\n"
        "Format: Layer, Style, Start, End, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Comment: 0,Default,0:00:00.00,0:00:01.00,,0,0,0,,ignored\n"
        "Dialogue: 0,Default,0:00:01.00,0:00:02.50,,0,0,0,,{\\i1}Hi{\\i0}, there\\Nfriend\n"
    )
    cues = parse_ass(data)
    assert cues == [Cue(1.0, 2.5, "Hi, there\nfriend")]
    with pytest.raises(SubtitleError):
        parse_ass("[Events]\nDialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,x\n")


# --- Files -----------------------------------------------------------------------------------


def test_write_and_read_files_by_suffix(tmp_path: Path) -> None:
    cues = auto_time(["First subtitle line.", "두 번째 자막입니다."], start=0.5)
    srt_path = write_subtitles(cues, tmp_path / "out" / "demo.ko.srt")
    ass_path = write_subtitles(cues, tmp_path / "demo.ass", width=1280, height=720)
    assert b"\r\n" not in srt_path.read_bytes()
    assert read_subtitles(srt_path) == cues
    assert [(round(c.start, 2), round(c.end, 2), c.text) for c in read_subtitles(ass_path)] == [
        (round(c.start, 2), round(c.end, 2), c.text) for c in cues
    ]
    with pytest.raises(SubtitleError):
        write_subtitles(cues, tmp_path / "demo.txt")
    assert read_subtitles(write_subtitles(cues, tmp_path / "demo.vtt")) == cues
    with pytest.raises(SubtitleError):
        write_subtitles(cues, tmp_path / "demo.srt", width=1280)
    (tmp_path / "bad.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SubtitleError):
        read_subtitles(tmp_path / "bad.txt")


# --- Script directives -----------------------------------------------------------------------


def test_parse_script_dialogue_titles_and_at_jumps() -> None:
    script = (
        "\ufeff# Scene 1\n"
        "@title Seoul, 2049\n"
        "Hello.\n"
        "How are you?\n"
        "\n"
        "@at 0:10\n"
        "@title(4.5) 부산, 1999\n"
        "Second scene line.\n"
    )
    cues = parse_script(script, start=1.0)
    titles = [c for c in cues if c.style == TITLE_STYLE]
    dialogue = [c for c in cues if c.style != TITLE_STYLE]
    assert [(t.text, t.start, t.end) for t in titles] == [("Seoul, 2049", 1.0, 4.0), ("부산, 1999", 10.0, 14.5)]
    assert [d.text for d in dialogue] == ["Hello.", "How are you?", "Second scene line."]
    assert dialogue[0].start == 1.0  # titles don't move the cursor
    assert dialogue[1].start == pytest.approx(dialogue[0].end + 0.12)
    assert dialogue[2].start == 10.0
    assert validate_cues(cues) == []


def test_parse_script_passes_timing_options_and_title_duration() -> None:
    cues = parse_script("@title Here\nA line.\nB line.\n", title_duration=2.0, gap=0.5, min_duration=2.0)
    assert cues[0].duration == 2.0
    assert cues[2].start == pytest.approx(cues[1].end + 0.5)
    assert cues[1].duration == 2.0


@pytest.mark.parametrize(
    ("script", "message"),
    [
        ("@foo bar\n", "unknown directive"),
        ("@at\n", "@at <time>"),
        ("@at(3) 4\n", "@at <time>"),
        ("@at soon\n", "invalid time"),
        ("@at 1:75\n", "invalid time"),
        ("A long enough first line.\n@at 0.2\nB\n", "before the previous subtitle ends"),
        ("@title\n", "needs text"),
        ("@title(0) X\n", "> 0"),
        ("@title(x) X\n", "invalid time"),
    ],
)
def test_parse_script_rejects_bad_directives_with_line_numbers(script: str, message: str) -> None:
    with pytest.raises(SubtitleError, match=message) as info:
        parse_script(script)
    assert "Line " in str(info.value)


def test_parse_script_rejects_bad_title_duration_and_allows_empty() -> None:
    with pytest.raises(SubtitleError):
        parse_script("x\n", title_duration=0)
    assert parse_script("# nothing here\n\n") == []


def test_srt_keeps_location_titles_top_left_with_an7() -> None:
    from videofactory.subtitles import SRT_TITLE_TAG

    cues = [location_title("서울, 2049년", 0.0, 3.0), Cue(0.5, 2.0, "비가 그쳤다.\n도시는 깨어 있다.")]
    text = to_srt(cues)
    assert "1\n00:00:00,000 --> 00:00:03,000\n{\\an7}서울, 2049년\n" in text
    assert text.count(SRT_TITLE_TAG) == 1
    back = parse_srt(text)
    assert back == sorted(cues, key=lambda c: (c.start, c.end))
    assert parse_srt(to_srt(back)) == back
    # Converting the SRT to ASS keeps the title in its own top-left style.
    assert "Dialogue: 1,0:00:00.00,0:00:03.00,Title," in to_ass(back)


def test_srt_an7_tag_edge_cases() -> None:
    # Only a leading {\an7} (title) or {\an8} (top line) is read as a style; later tags stay text.
    parsed = parse_srt(
        "1\n00:00:01,000 --> 00:00:02,000\n{\\an8}top centre\n\n"
        "2\n00:00:03,000 --> 00:00:04,000\nsay {\\an7} here\n\n"
        "3\n00:00:05,000 --> 00:00:06,000\n{\\an7} Busan\n"
    )
    assert [(c.text, c.style) for c in parsed] == [
        ("top centre", "Top"),
        ("say {\\an7} here", "Default"),
        ("Busan", "Title"),
    ]
    with pytest.raises(SubtitleError, match="Line 1"):
        parse_srt("1\n00:00:01,000 --> 00:00:02,000\n{\\an7}\n")


def test_validate_cues_optional_layout_checks() -> None:
    cues = [
        Cue(0.0, 2.0, "짧은 줄"),
        Cue(2.5, 3.0, "가" * 22),  # 44 columns, 0.5 s
        Cue(3.5, 6.0, "one\ntwo\nthree"),
    ]
    assert validate_cues(cues) == []
    problems = validate_cues(cues, max_width=42, max_lines=2, min_duration=0.7)
    assert problems == [
        "Cue 2 has a line 44 columns wide (limit 42)",
        "Cue 2 is shown for 0.50s (minimum 0.7s)",
        "Cue 3 has 3 lines (limit 2)",
    ]


def test_lint_cues_uses_check_defaults_and_can_turn_limits_off() -> None:
    from videofactory.subtitles import LINT_DEFAULTS, lint_cues

    assert LINT_DEFAULTS == {
        "max_cps": 20.0, "max_width": 42, "max_lines": 2, "min_duration": 0.7, "min_gap": 0, "fps": 0,
    }
    flash = [Cue(0.0, 0.3, "ok")]
    assert lint_cues(flash) == ["Cue 1 is shown for 0.30s (minimum 0.7s)"]
    assert lint_cues(flash, min_duration=0) == []
    assert lint_cues(flash, min_duration=None) == []
    with pytest.raises(SubtitleError, match="unknown lint limit"):
        lint_cues(flash, max_wdith=40)
    with pytest.raises(SubtitleError, match="max_lines"):
        lint_cues(flash, max_lines=True)
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(SubtitleError, match="max_width"):
            lint_cues(flash, max_width=bad)


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan")])
def test_lint_cues_rejects_non_finite_limits(bad: float) -> None:
    from videofactory.subtitles import lint_cues

    for key in ("max_cps", "max_width", "max_lines", "min_duration"):
        with pytest.raises(SubtitleError, match="finite number"):
            lint_cues([Cue(0.0, 2.0, "ok")], **{key: bad})


def test_script_pause_and_hold() -> None:
    cues = parse_script("Hello there.\n@pause 2\nAfter the pause.\n@hold 4\nHeld line.\nNormal again.")
    assert [(c.start, c.end, c.text) for c in cues] == [
        (0.0, 1.0, "Hello there."),
        (3.12, 4.12, "After the pause."),
        (4.24, 8.24, "Held line."),
        (8.36, 9.36, "Normal again."),
    ]
    # @pause also works with clock syntax, and @at still may not go backwards past a hold.
    assert parse_script("@pause 0:01.5\nHi.")[0].start == 1.5
    with pytest.raises(SubtitleError, match="Line 3: @at 1 is before"):
        parse_script("@hold 5\nLong.\n@at 1\nNext.")


@pytest.mark.parametrize(
    ("script", "message"),
    [
        ("@pause\nHi.", "Line 1: use '@pause <seconds>'"),
        ("@hold(2) 3\nHi.", "Line 1: use '@hold <seconds>'"),
        ("@pause 0\nHi.", "Line 1: @pause needs a positive time"),
        ("@pause soon\nHi.", "Line 1"),
        ("Hi.\n@hold 3", "@hold must be followed by a subtitle line"),
        ("@wait 3\nHi.", "use @at, @pause, @hold or @title"),
    ],
)
def test_script_pause_and_hold_errors(script: str, message: str) -> None:
    with pytest.raises(SubtitleError, match=re.escape(message) if message.startswith(("Line", "use")) else message):
        parse_script(script)


def test_parse_time_accepts_clock_and_srt_forms() -> None:
    from videofactory.subtitles import parse_time

    assert parse_time("12.5") == 12.5 and parse_time("1:02.5") == 62.5 and parse_time("00:01:02,500") == 62.5
    with pytest.raises(SubtitleError, match="invalid time"):
        parse_time("1:75")


def test_stretch_cues_fixes_drift_between_two_sync_points() -> None:
    from videofactory.subtitles import stretch_cues

    cues = [Cue(10.0, 12.0, "a"), Cue(55.0, 57.0, "mid"), Cue(100.0, 102.0, "b")]
    out = stretch_cues(cues, (10.0, 10.4), (100.0, 104.5))
    assert [(c.start, c.text) for c in out] == [(10.4, "a"), (57.45, "mid"), (104.5, "b")]
    assert out[0].end == pytest.approx(12.491, abs=1e-3)
    # 25 fps subtitles on a 23.976 fps video: everything later by 25/23.976.
    film = stretch_cues([Cue(0.0, 1.0, "x"), Cue(600.0, 601.0, "y")], (0.0, 0.0), (600.0, 600.0 * 25 / 23.976))
    assert film[1].start == pytest.approx(625.626, abs=1e-3)
    # Cues pushed before 0 are clipped or dropped.
    early = stretch_cues([Cue(0.5, 1.0, "gone"), Cue(1.0, 3.0, "clipped")], (2.0, 0.0), (10.0, 8.0))
    assert [(c.start, c.end, c.text) for c in early] == [(0.0, 1.0, "clipped")]


@pytest.mark.parametrize(
    ("first", "second", "message"),
    [
        ((10.0, 10.0), (10.0, 12.0), "different source times"),
        ((10.0, 20.0), (20.0, 15.0), "reverse"),
        ((0.0, 0.0), (10.0, 30.0), "x3.000"),
        ((0.0, float("nan")), (10.0, 10.0), "finite"),
    ],
)
def test_stretch_cues_rejects_bad_sync_points(first, second, message) -> None:
    from videofactory.subtitles import stretch_cues

    with pytest.raises(SubtitleError, match=message):
        stretch_cues([Cue(1.0, 2.0, "a")], first, second)


def test_retime_cues_keeps_starts_and_never_overlaps() -> None:
    from videofactory.subtitles import retime_cues

    title = location_title("서울", 0.0, 3.0)
    cues = [
        Cue(0.0, 5.0, "짧다"),
        Cue(5.05, 6.0, "이 문장은 꽤 길어서 읽는 데 시간이 조금 더 걸립니다"),
        Cue(7.0, 7.5, "next"),
        title,
    ]
    out = retime_cues(cues)
    by_text = {c.text: c for c in out}
    assert by_text["짧다"].end == 1.0  # min duration
    assert by_text["이 문장은 꽤 길어서 읽는 데 시간이 조금 더 걸립니다"].end == 6.88  # stops 0.12 s before "next"
    assert by_text["next"].start == 7.0 and by_text["서울"] == title
    assert [c.start for c in out] == sorted(c.start for c in cues)
    assert validate_cues(out) == []
    with pytest.raises(SubtitleError, match="cps"):
        retime_cues(cues, cps=0)


def test_merge_dual_puts_second_language_on_top() -> None:
    from videofactory.subtitles import TOP_STYLE, merge_dual

    ko = [location_title("서울", 0.0, 3.0), Cue(1.0, 3.0, "안녕하세요.")]
    en = [Cue(1.0, 3.0, "Hello."), location_title("Seoul", 0.0, 3.0)]
    merged = merge_dual(ko, en)
    assert [(c.text, c.style) for c in merged] == [("서울", "Title"), ("안녕하세요.", "Default"), ("Hello.", TOP_STYLE)]
    assert validate_cues(merged) == []  # same times on different styles don't count as overlap
    srt = to_srt(merged)
    assert "{\\an8}Hello." in srt and parse_srt(srt) == merged
    ass = to_ass(merged, height=1080)
    top = next(line for line in ass.splitlines() if line.startswith("Style: Top,"))
    assert top.split(",")[18] == "8" and top.split(",")[2] == str(round(54 * 0.85))  # top-centre, 85% size
    assert [(c.text, c.style) for c in parse_ass(ass)] == [(c.text, c.style) for c in merged]
    assert "Style: Top," not in to_ass(ko)


def test_subtitle_stats() -> None:
    from videofactory.subtitles import subtitle_stats

    cues = [location_title("T", 0.0, 3.0), Cue(1.0, 2.0, "가나다라마"), Cue(3.0, 5.0, "ab\ncd")]
    st = subtitle_stats(cues)
    assert st["cues"] == 3 and st["titles"] == 1 and st["styles"] == ["Default", "Title"]
    assert st["first_start"] == 0.0 and st["last_end"] == 5.0 and st["on_screen_s"] == 3.0
    assert st["max_cps"] == 10.0 and st["fastest_cues"] == [2, 3] and st["mean_cps"] == 6.0
    assert st["widest_line"] == 10 and st["max_lines"] == 2
    empty = subtitle_stats([])
    assert empty["cues"] == 0 and empty["mean_cps"] is None and empty["first_start"] is None


def test_webvtt_round_trip_and_parsing() -> None:
    from videofactory.subtitles import format_vtt_time, merge_dual, parse_vtt, parse_vtt_time, to_vtt

    assert format_vtt_time(3725.5) == "01:02:05.500"
    assert parse_vtt_time("02:05.500") == 125.5 and parse_vtt_time("1:02:05.500") == 3725.5
    with pytest.raises(SubtitleError):
        parse_vtt_time("02:05,500")
    cues = merge_dual([location_title("서울", 0.0, 3.0), Cue(1.0, 3.0, "a < b & c\nline two")], [Cue(1.0, 3.0, "Hello.")])
    assert parse_vtt(to_vtt(cues)) == sorted(cues, key=lambda c: (c.start, c.end))

    parsed = parse_vtt(
        "\ufeffWEBVTT - a title\r\n\r\nNOTE written by hand\r\nsecond note line\r\n\r\n"
        "STYLE\r\n::cue { color: yellow }\r\n\r\n"
        "intro\r\n00:01.000 --> 00:02.500 align:center\r\n<v Mina><b>Hi</b> &amp; bye&nbsp;now</v>\r\n\r\n"
        "00:00:03.000 --> 00:00:04.000 line:0%\r\nOn top\r\n"
    )
    assert [(c.start, c.end, c.text, c.style) for c in parsed] == [
        (1.0, 2.5, "Hi & bye now", "Default"),
        (3.0, 4.0, "On top", "Top"),
    ]
    with pytest.raises(SubtitleError, match="WEBVTT"):
        parse_vtt("1\n00:00:01,000 --> 00:00:02,000\nnot vtt\n")
    with pytest.raises(SubtitleError, match="start --> end"):
        parse_vtt("WEBVTT\n\nid\nno timing here\n")


def test_retime_cues_handles_two_cues_that_start_together() -> None:
    from videofactory.subtitles import retime_cues

    cues = [
        Cue(start=1.0, end=3.0, text="first speaker"),
        Cue(start=1.0, end=2.5, text="second speaker"),
        Cue(start=5.0, end=6.0, text="later"),
    ]
    out = retime_cues(cues, min_duration=1.0, max_duration=7.0)
    assert [c.start for c in out] == [1.0, 1.0, 5.0]
    assert all(c.end > c.start for c in out)
    assert max(c.end for c in out[:2]) <= 5.0 - 0.12 + 1e-9
