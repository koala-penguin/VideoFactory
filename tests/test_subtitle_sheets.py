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
