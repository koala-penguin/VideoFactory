"""Dialogue sheets (CSV/TSV) and literal '#'/'@' lines in subtitle scripts."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory.cli import main
from videofactory.subtitles import (
    SubtitleError,
    parse_script,
    parse_sheet,
    read_subtitles,
    sheet_to_script,
)


def test_backslash_keeps_hash_and_at_lines_as_text() -> None:
    cues = parse_script("# a comment\n\\#1 in the charts\n\\@home tonight\n\\\\server\n@hold 2\n\\#2 again")
    assert [c.text for c in cues] == ["#1 in the charts", "@home tonight", "\\server", "#2 again"]
    assert cues[-1].end - cues[-1].start == pytest.approx(2.0)
    # A lone backslash and a backslash before ordinary text stay as written.
    assert [c.text for c in parse_script("\\\nC:\\temp")] == ["\\", "C:\\temp"]


def test_sheet_columns_map_to_directives_and_extra_columns_are_ignored() -> None:
    sheet = (
        "\ufeffSpeaker,TEXT,Start,Hold,Kind,Notes\n"
        ",Seoul 2049,,4,title,opening\n"
        "Mina,\"Rain stopped,\nbut the city stayed awake.\",,,,\n"
        ",,,,,\n"
        "Jun,#1 tonight,0:03.2,2.5,LINE,\n"
    )
    script, rows = sheet_to_script(sheet)
    assert script.splitlines() == [
        "@title(4) Seoul 2049",
        "Rain stopped, but the city stayed awake.",
        "@at 3.2",
        "@hold 2.5",
        "\\#1 tonight",
    ]
    assert rows == {1: 2, 2: 3, 3: 5, 4: 5, 5: 5}

    cues = parse_sheet(sheet)
    assert [(c.text, c.style) for c in cues] == [
        ("Seoul 2049", "Title"),
        ("Rain stopped, but the city stayed awake.", "Default"),
        ("#1 tonight", "Default"),
    ]
    assert (cues[0].start, cues[0].end) == (0.0, 4.0)
    assert cues[2].start == pytest.approx(3.2) and cues[2].end == pytest.approx(5.7)


def test_tsv_sheet_and_timing_options() -> None:
    cues = parse_sheet("text\tstart\n안녕하세요.\t1\n", "\t", start=0.0, cps=10)
    assert [(c.text, c.start) for c in cues] == [("안녕하세요.", 1.0)]


@pytest.mark.parametrize(
    ("sheet", "message"),
    [
        ("", "the sheet is empty"),
        ("speaker,line\nA,hi\n", r"needs a 'text' column \(found: speaker, line\)"),
        ("text,kind\nhi,caption\n", "Row 2: kind must be 'line' or 'title'"),
        ("text,start\nhi,soon\n", "Row 2: start: invalid time 'soon'"),
        ("text,hold\nhi,-1\n", "Row 2: hold: invalid time"),
        ("speaker,text\nMina,\n", "Row 2: the text cell is empty"),
        ("text,start\nA,5\nB,1\n", r"Row 3: @at 1 is before the previous subtitle ends \(6.000s\)"),
        ("text,hold,kind\nA,0,title\n", "Row 2: title duration must be > 0"),
    ],
)
def test_sheet_errors_name_the_row(sheet: str, message: str) -> None:
    with pytest.raises(SubtitleError, match=message):
        parse_sheet(sheet)


def test_cli_build_reads_a_sheet(tmp_path: Path) -> None:
    sheet = tmp_path / "film.csv"
    sheet.write_text("speaker,text,start\nMina,안녕하세요.,0.5\nJun,반가워요.,\n", encoding="utf-8")
    result = CliRunner().invoke(main, ["subtitle", "build", str(sheet), "--lang", "ko"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    cues = read_subtitles(tmp_path / "film.ko.srt")
    assert [c.text for c in cues] == ["안녕하세요.", "반가워요."] and cues[0].start == 0.5

    bad = tmp_path / "bad.tsv"
    bad.write_text("text\tkind\nhi\tcaption\n", encoding="utf-8")
    result = CliRunner().invoke(main, ["subtitle", "build", str(bad)])
    assert result.exit_code != 0 and "Row 2: kind must be" in result.output
    assert not (tmp_path / "bad.srt").exists()


def test_cues_to_sheet_round_trips_times_titles_and_formula_text() -> None:
    from videofactory.subtitles import cues_to_sheet

    cues = parse_script("@title(4) Seoul, 2049\nRain stopped.\n@at 3.2\n-Tonight.\n\\@home\n=SUM(A1)")
    sheet = cues_to_sheet(cues)
    assert sheet.splitlines()[:4] == [
        "start,hold,kind,text",
        '0,4,title,"Seoul, 2049"',
        "0,1,line,Rain stopped.",
        "3.2,1,line,'-Tonight.",
    ]
    assert "'@home" in sheet and "'=SUM(A1)" in sheet
    assert parse_sheet(sheet) == sorted(cues, key=lambda c: (c.start, c.style != "Title", c.end))
    assert parse_sheet(cues_to_sheet(cues, "\t"), "\t") == parse_sheet(sheet)


def test_cues_to_sheet_refuses_dual_language_files() -> None:
    from videofactory.subtitles import Cue, cues_to_sheet

    with pytest.raises(SubtitleError, match="export each language on its own"):
        cues_to_sheet([Cue(0, 1, "Hi"), Cue(0, 1, "Salut", style="Top")])


def test_cli_sheet_exports_and_builds_back(tmp_path: Path) -> None:
    srt = tmp_path / "film.ko.srt"
    srt.write_text(
        "1\n00:00:00,500 --> 00:00:02,000\n안녕하세요.\n\n2\n00:00:03,000 --> 00:00:04,250\n반가워요.\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    result = runner.invoke(main, ["subtitle", "sheet", str(srt)], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    sheet = tmp_path / "film.ko.csv"
    assert "Wrote 2 rows" in result.output
    assert sheet.read_bytes().startswith(b"\xef\xbb\xbf")  # BOM so Excel reads Korean as UTF-8

    result = runner.invoke(main, ["subtitle", "build", str(sheet), "--out", str(tmp_path / "back.srt")])
    assert result.exit_code == 0, result.output
    assert read_subtitles(tmp_path / "back.srt") == read_subtitles(srt)

    bad = runner.invoke(main, ["subtitle", "sheet", str(srt), "--out", str(tmp_path / "x.xlsx")])
    assert bad.exit_code != 0 and "must end in .csv or .tsv" in bad.output


def test_translation_column_round_trip_and_side_by_side() -> None:
    from videofactory.subtitles import Cue, cues_to_sheet

    ko = parse_script("@title(4) 서울\n안녕하세요.\n@at 3\n반가워요.")
    blank = cues_to_sheet(ko, translate=True)
    assert blank.splitlines()[0] == "start,hold,kind,text,translation"
    assert all(line.endswith(",") for line in blank.splitlines()[1:])
    with pytest.raises(SubtitleError, match="Row 2: the translation cell is empty"):
        parse_sheet(blank, column="translation")

    en = [Cue(0, 4, "Seoul", style="Title"), Cue(0.1, 1.2, "Hello."), Cue(2.9, 4.5, "-Nice to meet you.")]
    sheet = cues_to_sheet(ko, translation=en)
    assert sheet.splitlines()[1:] == [
        "0,4,title,서울,Seoul",
        "0,1,line,안녕하세요.,Hello.",
        "3,1,line,반가워요.,'-Nice to meet you.",
    ]
    translated = parse_sheet(sheet, column="Translation")
    assert [(c.start, c.end, c.text, c.style) for c in translated] == [
        (c.start, c.end, t, c.style) for c, t in zip(
            sorted(ko, key=lambda c: (c.start, c.style != "Title")), ["Seoul", "Hello.", "-Nice to meet you."],
            strict=True,
        )
    ]
    for bad in ("start", " "):
        with pytest.raises(SubtitleError, match="the text column can't be"):
            parse_sheet(sheet, column=bad)


def test_read_subtitles_reads_sheets(tmp_path: Path) -> None:
    sheet = tmp_path / "lines.tsv"
    sheet.write_text("text\tstart\nHi.\t2\n", encoding="utf-8")
    assert [(c.text, c.start) for c in read_subtitles(sheet)] == [("Hi.", 2.0)]


def test_cli_sheet_translate_build_column_and_check(tmp_path: Path) -> None:
    runner = CliRunner()
    ko = tmp_path / "film.ko.srt"
    ko.write_text("1\n00:00:00,500 --> 00:00:02,000\n안녕하세요.\n", encoding="utf-8")
    en = tmp_path / "film.en.srt"
    en.write_text("1\n00:00:00,400 --> 00:00:02,100\nHello.\n", encoding="utf-8")

    result = runner.invoke(main, ["subtitle", "sheet", str(ko), "--with", str(en), "--out", str(tmp_path / "pair.csv")])
    assert result.exit_code == 0, result.output
    result = runner.invoke(
        main, ["subtitle", "build", str(tmp_path / "pair.csv"), "--column", "translation", "--out", str(tmp_path / "back.en.srt")]
    )
    assert result.exit_code == 0, result.output
    back = read_subtitles(tmp_path / "back.en.srt")
    assert [(c.start, c.end, c.text) for c in back] == [(0.5, 2.0, "Hello.")]

    script = tmp_path / "film.txt"
    script.write_text("Hi.\n", encoding="utf-8")
    result = runner.invoke(main, ["subtitle", "build", str(script), "--column", "translation"])
    assert result.exit_code != 0 and "only a .csv or .tsv sheet has columns" in result.output

    good = runner.invoke(main, ["subtitle", "check", str(tmp_path / "pair.csv")])
    assert good.exit_code == 0 and "OK (1 cues)" in good.output
    flash = tmp_path / "flash.csv"
    flash.write_text("text,hold\nHi.,0.3\n", encoding="utf-8")
    bad = runner.invoke(main, ["subtitle", "check", str(flash)])
    assert bad.exit_code == 1 and "Cue 1 is shown for 0.30s" in bad.output


def test_sheet_round_trip_keeps_quotes_and_millisecond_titles() -> None:
    from videofactory.subtitles import Cue, cues_to_sheet, location_title

    # A title's end is start + duration in floats; it must land on the millisecond like every cue.
    assert location_title("Seoul", 5.667, 1.645).end == 7.312
    cues = [
        Cue(0.5, 1.5, "'=already guarded"),
        Cue(2, 3, "''-two quotes"),
        Cue(4, 5, "'plain quote"),
        Cue(5.667, 7.312, "-title", style="Title"),
    ]
    sheet = cues_to_sheet(cues)
    assert "''=already guarded" in sheet and "'''-two quotes" in sheet and ",'plain quote" in sheet
    key = lambda c: (c.start, c.end, c.style, c.text)
    assert sorted(parse_sheet(sheet, max_width=1000), key=key) == sorted(cues, key=key)


@pytest.mark.parametrize(
    ("value", "seconds"),
    [("12.5", 12.5), ("1:02.5", 62.5), ("0:01:02.5", 62.5), (" 2:30 ", 150.0), ("99:59:59.999", 359999.999)],
)
def test_times_accept_plain_clock_values(value: str, seconds: float) -> None:
    from videofactory.subtitles import parse_time

    assert parse_time(value) == seconds


@pytest.mark.parametrize("value", ["1e9", "1.5:30", "1:60", "0:61:00", "100:00:00", "-1", "1:2:3:4", "inf", ""])
def test_times_reject_scientific_fractional_minutes_and_huge_values(value: str) -> None:
    from videofactory.subtitles import parse_time

    with pytest.raises(SubtitleError):
        parse_time(value)
    with pytest.raises(SubtitleError, match="Line 1"):
        parse_script(f"@hold {value}\nHi.")


def test_formatting_tags_do_not_count_toward_width_or_speed() -> None:
    from videofactory.subtitles import (
        Cue,
        lint_cues,
        text_width,
        visible_text,
        wrap_text,
    )

    tagged = '<i>Hello</i> <font color="#ff0000">there</font>'
    assert visible_text(tagged) == "Hello there" and text_width(tagged) == 11
    assert lint_cues([Cue(0, 1, tagged)]) == []  # was flagged as 45 columns/s and 47 columns wide
    assert text_width("{\\an8}위") == 2 and text_width("a < b {not a tag}") == len("a < b {not a tag}")
    lines = wrap_text("<i>one two three four five six seven eight</i>", max_width=20)
    assert all(text_width(line) <= 20 for line in lines) and lines[0].startswith("<i>")


def test_translation_matching_scales_to_long_files() -> None:
    import time

    from videofactory.subtitles import Cue, cues_to_sheet

    ko = [Cue(i * 2.0, i * 2.0 + 1.5, f"줄 {i}") for i in range(20000)]
    en = [Cue(i * 2.0 + 0.1, i * 2.0 + 1.4, f"line {i}") for i in range(20000)]
    began = time.perf_counter()
    sheet = cues_to_sheet(ko, translation=en)
    assert time.perf_counter() - began < 5  # was quadratic: about 30 s for 20k cues
    rows = sheet.splitlines()
    assert rows[1].endswith(",줄 0,line 0") and rows[-1].endswith(",줄 19999,line 19999")
