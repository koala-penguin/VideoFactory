"""Offline tests for the `vf subtitle build` / `vf subtitle convert` CLI."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory.cli import main
from videofactory.subtitle_cli import default_output_path, read_script_lines
from videofactory.subtitles import Cue, read_subtitles, write_subtitles


def _invoke(*args: str):  # type: ignore[no-untyped-def]
    return CliRunner().invoke(main, ["subtitle", *args], catch_exceptions=False)


def test_read_script_lines_skips_blanks_and_comments(tmp_path: Path) -> None:
    script = tmp_path / "film.txt"
    script.write_text("\ufeff# scene 1\n\nFirst line.\n   \n  # note\n두 번째 줄\n", encoding="utf-8")
    assert read_script_lines(script) == ["First line.", "두 번째 줄"]


def test_default_output_path_adds_language_and_format() -> None:
    assert default_output_path(Path("dir/film.txt"), "srt", "ko") == Path("dir/film.ko.srt")
    assert default_output_path(Path("film.txt"), "ass", None) == Path("film.ass")
    import click

    for bad in ("", "../x", "ko/kr"):
        with pytest.raises(click.BadParameter):
            default_output_path(Path("film.txt"), "srt", bad)


def test_build_writes_language_named_srt(tmp_path: Path) -> None:
    script = tmp_path / "film.txt"
    script.write_text("안녕하세요, 여러분.\n오늘은 서울의 밤하늘을 함께 보러 갑니다.\n", encoding="utf-8")
    result = _invoke("build", str(script), "--lang", "ko", "--start", "0.5")
    assert result.exit_code == 0, result.output
    out = tmp_path / "film.ko.srt"
    assert "Wrote 2 cues" in result.output
    cues = read_subtitles(out)
    assert [c.text for c in cues] == ["안녕하세요, 여러분.", "오늘은 서울의 밤하늘을 함께 보러 갑니다."]
    assert cues[0].start == 0.5 and cues[1].start > cues[0].end


def test_build_ass_from_out_suffix_with_resolution_and_font(tmp_path: Path) -> None:
    script = tmp_path / "s.txt"
    script.write_text("Hello there.\n", encoding="utf-8")
    out = tmp_path / "subs" / "s.en.ass"
    result = _invoke("build", str(script), "--out", str(out), "--width", "1280", "--height", "720",
                     "--font", "Noto Sans CJK KR")
    assert result.exit_code == 0, result.output
    ass = out.read_text(encoding="utf-8")
    assert "PlayResY: 720" in ass and "Style: Default,Noto Sans CJK KR,36," in ass


def test_build_rejects_mismatched_suffix_empty_script_and_bad_font(tmp_path: Path) -> None:
    script = tmp_path / "s.txt"
    script.write_text("Hello.\n", encoding="utf-8")
    runner = CliRunner()
    bad_suffix = runner.invoke(main, ["subtitle", "build", str(script), "--format", "ass", "--out", str(tmp_path / "x.srt")])
    assert bad_suffix.exit_code != 0 and "does not end in .ass" in bad_suffix.output
    empty = tmp_path / "empty.txt"
    empty.write_text("# only a comment\n", encoding="utf-8")
    no_lines = runner.invoke(main, ["subtitle", "build", str(empty)])
    assert no_lines.exit_code != 0 and "No subtitle lines" in no_lines.output
    bad_font = runner.invoke(main, ["subtitle", "build", str(script), "--format", "ass", "--font", "A,B"])
    assert bad_font.exit_code != 0 and "Font name" in bad_font.output


def test_convert_srt_to_ass_and_back_with_shift(tmp_path: Path) -> None:
    src = write_subtitles([Cue(1.0, 2.0, "one"), Cue(3.0, 4.5, "二つ目")], tmp_path / "a.srt")
    result = _invoke("convert", str(src))
    assert result.exit_code == 0, result.output
    ass_path = tmp_path / "a.ass"
    assert [c.text for c in read_subtitles(ass_path)] == ["one", "二つ目"]

    back = tmp_path / "b.srt"
    result = _invoke("convert", str(ass_path), "--out", str(back), "--shift", "-1.5")
    assert result.exit_code == 0, result.output
    cues = read_subtitles(back)
    assert [(c.start, c.end, c.text) for c in cues] == [(0.0, 0.5, "one"), (1.5, 3.0, "二つ目")]


def test_convert_warns_on_fast_cues_and_rejects_bad_input(tmp_path: Path) -> None:
    src = write_subtitles([Cue(0.0, 0.4, "Far too many words for this cue")], tmp_path / "fast.srt")
    result = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--max-cps", "17"])
    assert result.exit_code == 0
    assert "warning: Cue 1 reads at" in result.output

    broken = tmp_path / "broken.srt"
    broken.write_text("1\nnope\ntext\n", encoding="utf-8")
    bad = CliRunner().invoke(main, ["subtitle", "convert", str(broken)])
    assert bad.exit_code != 0 and "expected 'start --> end'" in bad.output

    same = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--out", str(src)])
    assert same.exit_code != 0 and "same file" in same.output

    txt = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--out", str(tmp_path / "x.txt")])
    assert txt.exit_code != 0 and ".srt, .ass or .vtt" in txt.output


def test_subtitle_group_is_listed_in_vf_help() -> None:
    result = CliRunner().invoke(main, ["--help"])
    assert "subtitle" in result.output


def test_build_rejects_non_utf8_script_and_convert_rejects_non_finite_shift(tmp_path: Path) -> None:
    script = tmp_path / "latin1.txt"
    script.write_bytes("caf\xe9 cr\xe8me\n".encode("latin-1"))
    bad = CliRunner().invoke(main, ["subtitle", "build", str(script)])
    assert bad.exit_code != 0 and "not UTF-8" in bad.output

    src = write_subtitles([Cue(0.0, 1.0, "x")], tmp_path / "a.srt")
    for value in ("inf", "nan", "-inf"):
        res = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--shift", value])
        assert res.exit_code != 0 and "finite" in res.output


def test_build_script_with_title_and_at_directives_to_ass(tmp_path: Path) -> None:
    script = tmp_path / "film.txt"
    script.write_text("@title(2) Seoul, 2049\nHello.\n@at 5\nLater line.\n", encoding="utf-8")
    result = _invoke("build", str(script), "--format", "ass", "--lang", "en")
    assert result.exit_code == 0, result.output
    cues = read_subtitles(tmp_path / "film.en.ass")
    assert sorted((c.style, c.text, c.start) for c in cues) == [
        ("Default", "Hello.", 0.0), ("Default", "Later line.", 5.0), ("Title", "Seoul, 2049", 0.0)
    ]


def test_build_reports_bad_directive_with_file_and_line(tmp_path: Path) -> None:
    script = tmp_path / "bad.txt"
    script.write_text("ok\n@wait 3\n", encoding="utf-8")
    result = CliRunner().invoke(main, ["subtitle", "build", str(script)])
    assert result.exit_code != 0 and "Line 2" in result.output and "unknown directive" in result.output


def test_build_refuses_to_overwrite_its_own_script(tmp_path: Path) -> None:
    script = tmp_path / "film.srt"
    original = "Hello there.\nSecond line.\n"
    script.write_text(original, encoding="utf-8")
    result = CliRunner().invoke(main, ["subtitle", "build", str(script)])
    assert result.exit_code != 0
    assert "overwrite" in result.output
    assert script.read_text(encoding="utf-8") == original


def test_subtitle_check_passes_clean_files_and_fails_bad_ones(tmp_path: Path) -> None:
    good = tmp_path / "good.ko.srt"
    good.write_text("1\n00:00:01,000 --> 00:00:03,000\n안녕하세요.\n", encoding="utf-8")
    bad = tmp_path / "bad.srt"
    bad.write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nfirst\n\n"
        "2\n00:00:02,500 --> 00:00:02,900\nA line that is far too long to read in a flash, honestly.\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    ok = runner.invoke(main, ["subtitle", "check", str(good)])
    assert ok.exit_code == 0, ok.output
    assert "OK (1 cues)" in ok.output

    result = runner.invoke(main, ["subtitle", "check", str(good), str(bad)])
    assert result.exit_code == 1
    out = result.output
    assert "Cue 2 starts at 2.500s before cue 1 ends" in out
    assert "columns/s" in out and "columns wide" in out and "shown for 0.40s" in out

    relaxed = runner.invoke(
        main, ["subtitle", "check", str(bad), "--max-cps", "0", "--max-width", "0", "--min-duration", "0"]
    )
    assert relaxed.exit_code == 1 and "columns" not in relaxed.output  # the overlap still fails

    broken = tmp_path / "broken.srt"
    broken.write_text("not a subtitle\n", encoding="utf-8")
    err = runner.invoke(main, ["subtitle", "check", str(broken)])
    assert err.exit_code == 1 and "error:" in err.output


def test_build_lint_refuses_to_write_failing_subtitles(tmp_path: Path) -> None:
    script = tmp_path / "film.txt"
    script.write_text("Hi.\nShort.\n", encoding="utf-8")
    runner = CliRunner()
    bad = runner.invoke(
        main, ["subtitle", "build", str(script), "--lint", "--min-duration", "0.3", "--max-duration", "0.4"]
    )
    assert bad.exit_code == 1
    assert "Cue 1 is shown for 0.30s (minimum 0.7s)" in bad.output and "nothing written" in bad.output
    assert not (tmp_path / "film.srt").exists()

    good = runner.invoke(main, ["subtitle", "build", str(script), "--lint"])
    assert good.exit_code == 0, good.output
    assert [c.text for c in read_subtitles(tmp_path / "film.srt")] == ["Hi.", "Short."]


def test_convert_lint_refuses_to_write_failing_subtitles(tmp_path: Path) -> None:
    src = tmp_path / "in.srt"
    src.write_text("1\n00:00:01,000 --> 00:00:01,200\nflash\n", encoding="utf-8")
    bad = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--lint"])
    assert bad.exit_code == 1 and "nothing written" in bad.output
    assert not (tmp_path / "in.ass").exists()
    ok = CliRunner().invoke(main, ["subtitle", "convert", str(src)])
    assert ok.exit_code == 0 and (tmp_path / "in.ass").exists()


@pytest.mark.parametrize("value", ["inf", "nan"])
def test_subtitle_check_rejects_non_finite_limits(tmp_path: Path, value: str) -> None:
    src = tmp_path / "a.srt"
    src.write_text("1\n00:00:01,000 --> 00:00:03,000\nhello\n", encoding="utf-8")
    result = CliRunner().invoke(main, ["subtitle", "check", str(src), "--max-cps", value])
    assert result.exit_code == 1 and "finite number" in result.output and "Traceback" not in result.output


def _srt(tmp_path: Path) -> Path:
    src = tmp_path / "film.ko.srt"
    src.write_text(
        "1\n00:00:10,000 --> 00:00:12,000\n안녕하세요.\n\n2\n00:01:40,000 --> 00:01:42,000\n잘 가요.\n", encoding="utf-8"
    )
    return src


def test_subtitle_sync_shifts_or_stretches(tmp_path: Path) -> None:
    src = _srt(tmp_path)
    runner = CliRunner()
    one = runner.invoke(main, ["subtitle", "sync", str(src), "--at", "10=11.5"])
    assert one.exit_code == 0, one.output
    assert [c.start for c in read_subtitles(tmp_path / "film.ko.synced.srt")] == [11.5, 101.5]

    out = tmp_path / "fixed.ass"
    two = runner.invoke(main, ["subtitle", "sync", str(src), "--at", "10=10.4", "--at", "1:40=1:44.5", "--out", str(out)])
    assert two.exit_code == 0, two.output
    assert [c.start for c in read_subtitles(out)] == [10.4, 104.5]

    for bad, msg in ((["--at", "10"], "NOW=SHOULD"), (["--at", "x=1"], "invalid time"),
                     (["--at", "10=10", "--at", "10=12"], "different source times"),
                     (["--at", "1=1", "--at", "2=2", "--at", "3=3"], "one or two")):
        result = runner.invoke(main, ["subtitle", "sync", str(src), "--out", str(tmp_path / "x.srt"), *bad])
        assert result.exit_code != 0 and msg in result.output, (bad, result.output)
    same = runner.invoke(main, ["subtitle", "sync", str(src), "--at", "1=2", "--out", str(src)])
    assert same.exit_code != 0 and "same file" in same.output


def test_subtitle_retime_resets_ends_by_reading_speed(tmp_path: Path) -> None:
    src = _srt(tmp_path)
    result = CliRunner().invoke(main, ["subtitle", "retime", str(src), "--min-duration", "0.5"])
    assert result.exit_code == 0, result.output
    cues = read_subtitles(tmp_path / "film.ko.retimed.srt")
    assert [c.start for c in cues] == [10.0, 100.0]
    assert cues[0].end == pytest.approx(10.0 + 11 / 17, abs=1e-3)  # 5 Hangul (2 columns each) + "." = 11 columns


def test_subtitle_merge_and_stats(tmp_path: Path) -> None:
    import json

    ko = tmp_path / "film.ko.srt"
    ko.write_text("1\n00:00:01,000 --> 00:00:03,000\n안녕하세요.\n", encoding="utf-8")
    en = tmp_path / "film.en.srt"
    en.write_text("1\n00:00:01,000 --> 00:00:03,000\nHello.\n", encoding="utf-8")
    runner = CliRunner()
    merged = runner.invoke(main, ["subtitle", "merge", str(ko), str(en)])
    assert merged.exit_code == 0, merged.output
    dual = tmp_path / "film.ko.dual.srt"
    assert [(c.text, c.style) for c in read_subtitles(dual)] == [("안녕하세요.", "Default"), ("Hello.", "Top")]
    clash = runner.invoke(main, ["subtitle", "merge", str(ko), str(en), "--out", str(en)])
    assert clash.exit_code != 0 and "same file" in clash.output

    text = runner.invoke(main, ["subtitle", "stats", str(dual)])
    assert text.exit_code == 0 and "2 cues (0 titles)" in text.output
    data = json.loads(runner.invoke(main, ["subtitle", "stats", "--json", str(dual)]).output)
    assert data[str(dual)]["styles"] == ["Default", "Top"]


def test_subtitle_convert_to_and_from_webvtt(tmp_path: Path) -> None:
    src = tmp_path / "film.ko.srt"
    src.write_text("1\n00:00:00,000 --> 00:00:03,000\n{\\an7}서울\n\n2\n00:00:01,000 --> 00:00:03,000\n안녕 & <잘 가>\n", encoding="utf-8")
    runner = CliRunner()
    vtt = tmp_path / "film.ko.vtt"
    to_vtt_result = runner.invoke(main, ["subtitle", "convert", str(src), "--out", str(vtt)])
    assert to_vtt_result.exit_code == 0, to_vtt_result.output
    text = vtt.read_text(encoding="utf-8")
    assert text.startswith("WEBVTT\n") and "line:0 position:4% align:start" in text and "&amp; &lt;잘 가&gt;" in text
    back = runner.invoke(main, ["subtitle", "convert", str(vtt)])  # .vtt -> .srt by default
    assert back.exit_code == 0, back.output
    assert read_subtitles(tmp_path / "film.ko.srt") == read_subtitles(vtt)
    script = tmp_path / "lines.txt"
    script.write_text("@title Busan\nHello there.\n", encoding="utf-8")
    built = runner.invoke(main, ["subtitle", "build", str(script), "--format", "vtt", "--lang", "en"])
    assert built.exit_code == 0, built.output
    assert sorted(c.style for c in read_subtitles(tmp_path / "lines.en.vtt")) == ["Default", "Title"]
    stats = runner.invoke(main, ["subtitle", "check", str(vtt)])
    assert stats.exit_code == 0, stats.output
