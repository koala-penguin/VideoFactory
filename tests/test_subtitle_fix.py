"""`fix_cues` / `vf subtitle fix` and the machine-readable `vf subtitle check --format` output."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory.cli import main
from videofactory.subtitles import (
    Cue,
    SubtitleError,
    fix_cues,
    lint_cues,
    read_subtitles,
    write_subtitles,
)

SRT = (
    "1\n00:00:00,000 --> 00:00:02,500\nHello there.\n\n"
    "2\n00:00:02,000 --> 00:00:02,300\nHi, a, b.\n"
)


def test_fix_trims_overlaps_and_holds_short_or_fast_cues_without_moving_starts() -> None:
    cues = [
        Cue(0, 2.5, "Hello there."),
        Cue(2, 2.3, "Hi."),
        Cue(4, 4.2, "안녕하세요 반갑습니다 여러분"),
        Cue(0, 3, "Seoul", style="Title"),  # overlaps dialogue, but titles are their own layer
    ]
    fixed, notes = fix_cues(cues)
    assert [c.start for c in fixed] == [c.start for c in cues]
    assert [c.text for c in fixed] == [c.text for c in cues]
    assert [c.end for c in fixed] == [1.88, 2.7, 5.301, 3]
    assert notes == [
        "Cue 1: ends at 1.880s so it no longer overlaps the next cue",
        "Cue 2: held to 0.70s (was 0.30s)",
        "Cue 3: held to 1.30s (was 0.20s)",  # 5.301: 5.3 - 4 is a hair under 1.3 in floats
    ]
    assert lint_cues(fixed) == []
    assert fixed[3] is cues[3]


def test_fix_stops_at_the_next_cue_and_reports_what_it_cannot_fix() -> None:
    fixed, notes = fix_cues([Cue(0, 0.2, "Hi."), Cue(0.4, 1.4, "Next"), Cue(1.4, 3, "a"), Cue(1.45, 2, "b")])
    assert fixed[0].end == 0.28
    assert notes[0] == "Cue 1: held to 0.28s (was 0.20s), as long as the next cue allows"
    assert "Cue 3: starts too close to the next cue to fix by trimming; left as is" in notes
    assert any("Cue 1 is shown for 0.28s" in p for p in lint_cues(fixed))

    # Limits can be switched off, and nonsense limits are refused.
    assert fix_cues([Cue(0, 0.2, "Hi.")], min_duration=None, max_cps=None) == ([Cue(0, 0.2, "Hi.")], [])
    with pytest.raises(SubtitleError, match="gap must be"):
        fix_cues([], gap=float("nan"))


def test_cli_fix_writes_a_clean_copy(tmp_path: Path) -> None:
    src = tmp_path / "a.srt"
    src.write_text(SRT, encoding="utf-8")
    runner = CliRunner()
    result = runner.invoke(main, ["subtitle", "fix", str(src)], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert "Cue 1: ends at 1.880s" in result.output and "with 2 change(s)" in result.output
    out = tmp_path / "a.fixed.srt"
    assert [c.end for c in read_subtitles(out)] == [1.88, 2.7]
    assert src.read_text(encoding="utf-8") == SRT  # the source is left alone
    assert runner.invoke(main, ["subtitle", "check", str(out)]).exit_code == 0

    sheet = tmp_path / "lines.csv"
    sheet.write_text("text,hold\nHi.,0.3\n", encoding="utf-8")
    result = runner.invoke(main, ["subtitle", "fix", str(sheet)])
    assert result.exit_code == 0 and (tmp_path / "lines.fixed.srt").is_file()
    bad = runner.invoke(main, ["subtitle", "fix", str(src), "--out", str(tmp_path / "x.csv")])
    assert bad.exit_code != 0 and "use `vf subtitle sheet`" in bad.output


def test_check_json_and_github_formats(tmp_path: Path) -> None:
    bad = tmp_path / "a, b.srt"
    bad.write_text(SRT, encoding="utf-8")
    good = tmp_path / "ok.srt"
    good.write_text("1\n00:00:00,000 --> 00:00:02,000\nHello.\n", encoding="utf-8")
    broken = tmp_path / "broken.ass"
    broken.write_text("not ass", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(main, ["subtitle", "check", str(good), str(bad), "--format", "json"])
    assert result.exit_code == 1
    report = json.loads(result.output)
    assert report["ok"] is False
    assert report["files"][0] == {"file": str(good), "cues": 2 - 1, "problems": []}
    assert report["files"][1]["problems"][0] == {
        "cue": 2, "start": 2.0, "line": 6, "message": "Cue 2 starts at 2.000s before cue 1 ends at 2.500s",
    }

    result = runner.invoke(main, ["subtitle", "check", str(bad), str(broken), "--format", "github"])
    assert result.exit_code == 1
    lines = result.output.splitlines()
    escaped = str(bad).replace(":", "%3A").replace(",", "%2C")
    assert lines[0] == (
        f"::error file={escaped},line=6,title=Subtitle check::"
        "Cue 2 starts at 2.000s before cue 1 ends at 2.500s (at 2.000s)"
    )
    assert lines[-1].endswith("broken.ass,title=Subtitle check::no cues")

    ok = runner.invoke(main, ["subtitle", "check", str(good), "--format", "json"])
    assert ok.exit_code == 0 and json.loads(ok.output)["ok"] is True


def test_cue_line_numbers_only_when_they_match_the_cues(tmp_path: Path) -> None:
    from videofactory.subtitle_cli import cue_line_numbers

    srt = tmp_path / "a.srt"
    srt.write_text(SRT, encoding="utf-8")
    assert cue_line_numbers(srt, 2) == [2, 6]
    assert cue_line_numbers(srt, 3) is None  # never guess when the count is off
    vtt = tmp_path / "a.vtt"
    vtt.write_text("WEBVTT\n\nintro\n00:00.000 --> 00:01.000\nHi\n", encoding="utf-8")
    assert cue_line_numbers(vtt, 1) == [4]
    ass = tmp_path / "a.ass"
    write_subtitles([Cue(0, 1, "Hi"), Cue(2, 3, "Yo")], ass)
    lines = ass.read_text(encoding="utf-8-sig").splitlines()
    assert [lines[n - 1].startswith("Dialogue:") for n in cue_line_numbers(ass, 2)] == [True, True]
    sheet = tmp_path / "a.csv"
    sheet.write_text("text\nHi\n", encoding="utf-8")
    assert cue_line_numbers(sheet, 1) is None


@pytest.mark.parametrize(
    ("fix", "reason"),
    [("yes", "params.fix must be true or a mapping"), ({"gap": "x"}, "bad params.fix"),
     ({"max_cpm": 1}, "params.fix must be true or a mapping")],
)
def test_subtitle_step_rejects_bad_fix(tmp_path: Path, fix: object, reason: str) -> None:
    from videofactory.orchestrator import Orchestrator
    from videofactory.providers.base import ProviderError, StepSpec

    step = StepSpec(
        step_id="abc", name="subs", step_type="video.subtitle", backend="local",
        model_id="local:ffmpeg-subtitle", inputs={"video": "v.mp4"}, params={"script": "Hi.", "fix": fix},
    )
    with pytest.raises(ProviderError, match=reason):
        Orchestrator._run_subtitle_step(step, tmp_path)


def test_subtitle_step_fix_runs_before_lint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With params.fix the lint passes, so the step goes on to FFmpeg (stubbed here)."""
    import videofactory.subtitle_burn as burn_mod
    from videofactory.orchestrator import Orchestrator
    from videofactory.providers.base import ProviderError, StepSpec

    srt = tmp_path / "in.srt"
    srt.write_text(SRT, encoding="utf-8")
    params: dict[str, object] = {"lint": True}
    step = StepSpec(
        step_id="abc", name="subs", step_type="video.subtitle", backend="local",
        model_id="local:ffmpeg-subtitle", inputs={"video": "v.mp4", "subtitles": str(srt), "subtitles_top": str(srt)},
        params=params,
    )
    with pytest.raises(ProviderError, match="fail the lint check: bottom: Cue 2 starts"):
        Orchestrator._run_subtitle_step(step, tmp_path)

    calls: list[Path] = []

    def fake_burn(video, subs, out, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(Path(subs))
        Path(out).write_bytes(b"mp4")
        return Path(out)

    monkeypatch.setattr(burn_mod, "burn_subtitles", fake_burn)  # the step imports it at call time
    params["fix"] = True
    out, sidecar = Orchestrator._run_subtitle_step(step, tmp_path)
    assert calls and out.suffix == ".mp4"
    ends = sorted((c.style, c.end) for c in read_subtitles(sidecar))
    assert ends == [("Default", 1.88), ("Default", 2.7), ("Top", 1.88), ("Top", 2.7)]


def test_cli_fix_in_place_keeps_a_backup(tmp_path: Path) -> None:
    src = tmp_path / "a.srt"
    src.write_text(SRT, encoding="utf-8")
    runner = CliRunner()
    result = runner.invoke(main, ["subtitle", "fix", str(src), "--in-place"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert (tmp_path / "a.srt.bak").read_text(encoding="utf-8") == SRT
    assert [c.end for c in read_subtitles(src)] == [1.88, 2.7]
    assert not (tmp_path / "a.fixed.srt").exists()

    (tmp_path / "a.srt.bak").unlink()
    again = runner.invoke(main, ["subtitle", "fix", str(src), "--in-place"])
    assert again.exit_code == 0 and "Nothing to fix" in again.output
    assert not (tmp_path / "a.srt.bak").exists()

    ass = tmp_path / "a.ass"
    write_subtitles(read_subtitles(src), ass)
    for args, message in (
        ([str(ass), "--in-place"], "only .srt and .vtt files can be fixed in place"),
        ([str(src), "--in-place", "--out", str(tmp_path / "b.srt")], "use either --in-place or --out"),
        ([str(src), "--out", str(src)], "use --in-place"),
    ):
        bad = runner.invoke(main, ["subtitle", "fix", *args])
        assert bad.exit_code != 0 and message in bad.output, bad.output


def test_check_reads_every_subtitle_file_in_a_folder(tmp_path: Path) -> None:
    subs = tmp_path / "subs"
    (subs / "ep2").mkdir(parents=True)
    (subs / "ep1.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\nHello.\n", encoding="utf-8")
    (subs / "ep2" / "ep2.srt").write_text(SRT, encoding="utf-8")
    (subs / "notes.csv").write_text("not,subtitles\n", encoding="utf-8")
    result = CliRunner().invoke(main, ["subtitle", "check", str(subs)])
    assert result.exit_code == 1
    assert f"{subs / 'ep1.srt'}: OK (1 cues)" in result.output
    assert f"{subs / 'ep2' / 'ep2.srt'}: Cue 2 starts" in result.output
    assert "notes.csv" not in result.output

    empty = tmp_path / "empty"
    empty.mkdir()
    result = CliRunner().invoke(main, ["subtitle", "check", str(empty)])
    assert result.exit_code != 0 and "no .srt, .ass or .vtt files" in result.output


def test_stats_reads_folders_and_adds_a_total(tmp_path: Path) -> None:
    subs = tmp_path / "subs"
    (subs / "ep2").mkdir(parents=True)
    (subs / "ep1.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\nHello.\n", encoding="utf-8")
    (subs / "ep2" / "ep2.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n안녕하세요 여러분\n", encoding="utf-8")
    runner = CliRunner()
    result = runner.invoke(main, ["subtitle", "stats", str(subs)])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[-1] == (
        "total: 2 files, 2 cues (0 titles), 3.0s on screen, fastest 16.0 columns/s, widest line 17 columns"
    )
    data = json.loads(runner.invoke(main, ["subtitle", "stats", "--json", str(subs)]).output)
    assert data["total"] == {
        "files": 2, "cues": 2, "titles": 0, "on_screen_s": 3.0, "max_cps": 16.0, "widest_line": 17,
    }
    single = json.loads(runner.invoke(main, ["subtitle", "stats", "--json", str(subs / "ep1.srt")]).output)
    assert "total" not in single


def test_convert_a_folder_with_to_and_out_dir(tmp_path: Path) -> None:
    subs = tmp_path / "subs"
    (subs / "ep2").mkdir(parents=True)
    (subs / "ep1.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\nHello.\n", encoding="utf-8")
    (subs / "ep2" / "ep2.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nBye.\n", encoding="utf-8")
    (subs / "ep3.vtt").write_text("WEBVTT\n\n00:00.000 --> 00:01.000\nAlready vtt\n", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(main, ["subtitle", "convert", str(subs), "--to", "vtt", "--out-dir", str(tmp_path / "web")])
    assert result.exit_code == 0, result.output
    assert "Converted 2 file(s) to .vtt" in result.output
    assert [c.text for c in read_subtitles(tmp_path / "web" / "ep2" / "ep2.vtt")] == ["Bye."]
    assert not (tmp_path / "web" / "ep3.vtt").exists()  # already in the target format

    result = runner.invoke(main, ["subtitle", "convert", str(subs), "--to", "ass", "--shift", "1"])
    assert result.exit_code == 0, result.output
    assert read_subtitles(subs / "ep1.ass")[0].start == 1.0 and (subs / "ep3.ass").is_file()

    for args, message in (
        ([str(subs)], "--to vtt"),
        ([str(subs), "--to", "srt", "--out", str(tmp_path / "x.srt")], "use --out-dir"),
        ([str(subs / "ep1.srt"), "--out-dir", str(tmp_path / "o")], "--out-dir is for a folder"),
        ([str(subs / "ep1.srt"), "--to", "vtt", "--out", str(tmp_path / "x.srt")], "does not end in .vtt"),
    ):
        bad = runner.invoke(main, ["subtitle", "convert", *args])
        assert bad.exit_code != 0 and message in bad.output, bad.output

    single = runner.invoke(main, ["subtitle", "convert", str(subs / "ep1.srt"), "--to", "vtt"])
    assert single.exit_code == 0 and (subs / "ep1.vtt").is_file()


def test_check_a_translation_column(tmp_path: Path) -> None:
    sheet = tmp_path / "pair.csv"
    sheet.write_text(
        "start,hold,kind,text,translation\n0,1.5,line,안녕하세요.,Hello there everyone and welcome to the show.\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    assert runner.invoke(main, ["subtitle", "check", str(sheet)]).exit_code == 0
    result = runner.invoke(main, ["subtitle", "check", str(sheet), "--column", "translation"])
    assert result.exit_code == 1 and "Cue 1 reads at" in result.output
    missing = runner.invoke(main, ["subtitle", "check", str(sheet), "--column", "french"])
    assert missing.exit_code == 1 and "needs a 'french' column" in missing.output


def test_fix_a_folder_in_place_or_into_another_folder(tmp_path: Path) -> None:
    subs = tmp_path / "subs"
    (subs / "ep2").mkdir(parents=True)
    (subs / "ep1.srt").write_text(SRT, encoding="utf-8")
    clean = "1\n00:00:00,000 --> 00:00:02,000\nHello.\n"
    (subs / "ep2" / "ep2.srt").write_text(clean, encoding="utf-8")
    write_subtitles(read_subtitles(subs / "ep1.srt"), subs / "styled.ass")
    runner = CliRunner()

    out = runner.invoke(main, ["subtitle", "fix", str(subs), "--out-dir", str(tmp_path / "fixed")])
    assert out.exit_code == 0, out.output
    assert f"{subs / 'ep1.srt'}: Cue 1: ends at 1.880s" in out.output
    assert [c.end for c in read_subtitles(tmp_path / "fixed" / "ep1.srt")] == [1.88, 2.7]
    assert (tmp_path / "fixed" / "ep2" / "ep2.srt").is_file() and (tmp_path / "fixed" / "styled.ass").is_file()
    assert (subs / "ep1.srt").read_text(encoding="utf-8") == SRT

    here = runner.invoke(main, ["subtitle", "fix", str(subs), "--in-place"])
    assert here.exit_code == 0, here.output
    assert f"{subs / 'styled.ass'}: skipped" in here.output
    assert (subs / "ep1.srt.bak").read_text(encoding="utf-8") == SRT
    assert not (subs / "ep2" / "ep2.srt.bak").exists()  # nothing to fix there

    for args, message in (
        ([str(subs)], "give either --in-place or --out-dir"),
        ([str(subs), "--in-place", "--out-dir", str(tmp_path / "o")], "give either --in-place or --out-dir"),
        ([str(subs), "--out-dir", str(subs)], "use --in-place"),
        ([str(subs), "--out", str(tmp_path / "x.srt")], "use --out-dir or --in-place"),
        ([str(subs / "ep1.srt"), "--out-dir", str(tmp_path / "o")], "--out-dir is for a folder"),
    ):
        bad = runner.invoke(main, ["subtitle", "fix", *args])
        assert bad.exit_code != 0 and message in bad.output, bad.output


def test_sync_and_retime_a_folder_into_out_dir(tmp_path: Path) -> None:
    films = tmp_path / "film"
    films.mkdir()
    (films / "film.ko.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\n안녕하세요.\n", encoding="utf-8")
    (films / "film.en.vtt").write_text("WEBVTT\n\n00:01.000 --> 00:02.000\nHello.\n", encoding="utf-8")
    write_subtitles([Cue(1, 2, "Salut.")], films / "film.fr.ass")
    (films / "film.fr.ass").rename(films / "film.fr.ssa")
    runner = CliRunner()

    result = runner.invoke(main, ["subtitle", "sync", str(films), "--at", "1=2.5", "--out-dir", str(tmp_path / "synced")])
    assert result.exit_code == 0, result.output
    for name in ("film.ko.srt", "film.en.vtt", "film.fr.ass"):  # .ssa comes back as .ass
        assert read_subtitles(tmp_path / "synced" / name)[0].start == 2.5, name

    result = runner.invoke(main, ["subtitle", "retime", str(films), "--out-dir", str(tmp_path / "retimed")])
    assert result.exit_code == 0, result.output
    assert read_subtitles(tmp_path / "retimed" / "film.ko.srt")[0].start == 1.0

    for cmd, args, message in (
        ("sync", [str(films), "--at", "1=2"], "a folder needs --out-dir"),
        ("sync", [str(films), "--at", "1=2", "--out-dir", str(films)], "another folder than SOURCE"),
        ("retime", [str(films), "--out", str(tmp_path / "x.srt")], "use --out-dir for a folder"),
        ("retime", [str(films / "film.ko.srt"), "--out-dir", str(tmp_path / "o")], "--out-dir is for a folder"),
    ):
        bad = runner.invoke(main, ["subtitle", cmd, *args])
        assert bad.exit_code != 0 and message in bad.output, bad.output


def test_convert_plain_drops_tags_and_positions(tmp_path: Path) -> None:
    from videofactory.subtitles import plain_cues

    cues = [
        Cue(0, 2, "서울", style="Title"),
        Cue(0.5, 1.5, "<i>Hello</i> {\\b1}there{\\b0}"),
        Cue(0.5, 1.5, "Salut", style="Top"),
        Cue(2, 3, "<i></i>"),
    ]
    assert plain_cues(cues) == [Cue(0, 2, "서울"), Cue(0.5, 1.5, "Hello there"), Cue(0.5, 1.5, "Salut")]

    src = tmp_path / "film.ko.srt"
    write_subtitles([Cue(0, 2, "서울", style="Title"), Cue(2.5, 4, "<i>안녕하세요</i>")], src)
    assert "{\\an7}" in src.read_text(encoding="utf-8")
    result = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--plain", "--out", str(tmp_path / "plain.srt")])
    assert result.exit_code == 0, result.output
    text = (tmp_path / "plain.srt").read_text(encoding="utf-8")
    assert "{\\an" not in text and "<i>" not in text and "안녕하세요" in text


def test_min_gap_is_checked_and_fixed_when_asked(tmp_path: Path) -> None:
    cues = [Cue(0, 2, "Hello there."), Cue(2.02, 3.5, "Next line here."), Cue(3.6, 5, "Last one.")]
    assert lint_cues(cues) == []  # off by default
    assert lint_cues(cues, min_gap=0.083) == ["Cue 2 starts 0.020s after cue 1 ends (minimum gap 0.083s)"]
    fixed, notes = fix_cues(cues, min_gap=0.083)
    assert [c.end for c in fixed] == [1.9, 3.5, 5]  # trimmed to the usual 0.12 s gap
    assert notes == ["Cue 1: ends at 1.900s so at least 0.083s separate it from the next cue"]
    assert lint_cues(fixed, min_gap=0.083) == []
    assert fix_cues(cues) == (cues, [])  # without min_gap a 0.02 s gap is left alone
    tight, notes = fix_cues([Cue(0, 1, "a"), Cue(0.05, 1.05, "b")], min_gap=0.2, min_duration=None, max_cps=None)
    assert notes[0] == "Cue 1: starts too close to the next cue to fix by trimming; left as is"

    src = tmp_path / "a.srt"
    write_subtitles(cues, src)
    runner = CliRunner()
    assert runner.invoke(main, ["subtitle", "check", str(src)]).exit_code == 0
    bad = runner.invoke(main, ["subtitle", "check", str(src), "--min-gap", "0.083"])
    assert bad.exit_code == 1 and "minimum gap 0.083s" in bad.output
    result = runner.invoke(main, ["subtitle", "fix", str(src), "--min-gap", "0.083"])
    assert result.exit_code == 0 and "with 1 change(s)" in result.output
    assert runner.invoke(main, ["subtitle", "check", str(tmp_path / "a.fixed.srt"), "--min-gap", "0.083"]).exit_code == 0


def test_lint_speed_ignores_float_noise() -> None:
    assert lint_cues([Cue(3.5, 3.55, "x")], min_duration=0) == []  # 1 / 0.05 is a hair over 20 in floats


def test_snap_cues_to_frame_boundaries(tmp_path: Path) -> None:
    from videofactory.subtitles import snap_cues

    cues = [Cue(1.01, 2.49, "a"), Cue(3.001, 3.010, "b"), Cue(0, 1, "c", style="Title")]
    snapped = snap_cues(cues, 25)
    assert [(c.start, c.end) for c in snapped] == [(1.0, 2.48), (3.0, 3.04), (0.0, 1.0)]  # b keeps one frame
    assert snapped[2].style == "Title"
    ntsc = snap_cues([Cue(10.0, 12.0, "x")], 23.976)
    assert ntsc[0].start == round(240 / 23.976, 3) and ntsc[0].end == round(288 / 23.976, 3)
    for bad in (0, 500, float("nan")):
        with pytest.raises(SubtitleError, match="fps must be"):
            snap_cues(cues, bad)

    src = tmp_path / "a.srt"
    write_subtitles(cues[:2], src)
    result = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--snap-fps", "25", "--out", str(tmp_path / "b.srt")])
    assert result.exit_code == 0, result.output
    assert [(c.start, c.end) for c in read_subtitles(tmp_path / "b.srt")] == [(1.0, 2.48), (3.0, 3.04)]


def test_check_frame_boundaries(tmp_path: Path) -> None:
    from videofactory.subtitles import snap_cues

    cues = [Cue(1.01, 2.49, "a"), Cue(10, 12, "b")]
    assert lint_cues(cues) == []  # off by default
    assert lint_cues(cues, fps=25) == ["Cue 1 start and end are not on a frame at 25 fps"]
    assert lint_cues([Cue(1.0, 2.49, "a")], fps=25) == ["Cue 1 end is not on a frame at 25 fps"]
    for fps in (23.976, 24, 25, 29.97, 59.94):
        assert lint_cues(snap_cues([Cue(3601.123, 3604.567, "x")], fps), fps=fps) == []

    src = tmp_path / "a.srt"
    write_subtitles(cues, src)
    runner = CliRunner()
    bad = runner.invoke(main, ["subtitle", "check", str(src), "--fps", "25"])
    assert bad.exit_code == 1 and "not on a frame at 25 fps" in bad.output
    runner.invoke(main, ["subtitle", "convert", str(src), "--snap-fps", "25", "--out", str(tmp_path / "b.srt")])
    assert runner.invoke(main, ["subtitle", "check", str(tmp_path / "b.srt"), "--fps", "25"]).exit_code == 0


def test_check_reads_limits_from_pyproject(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "film"
    (project / "subs").mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        '[project]\nname = "film"\n\n[tool.videofactory.subtitle-check]\nmax-cps = 5\nfps = 25\n', encoding="utf-8"
    )
    srt = project / "subs" / "a.srt"
    srt.write_text("1\n00:00:01,010 --> 00:00:03,000\nHello there.\n", encoding="utf-8")
    monkeypatch.chdir(project / "subs")  # the nearest pyproject.toml is one folder up
    runner = CliRunner()

    result = runner.invoke(main, ["subtitle", "check", "a.srt"])
    assert result.exit_code == 1
    assert "reads at 5.5 columns/s (limit 5)" in result.output and "not on a frame at 25 fps" in result.output
    overridden = runner.invoke(main, ["subtitle", "check", "a.srt", "--max-cps", "20", "--fps", "0"])
    assert overridden.exit_code == 0 and "Limits from" not in overridden.output

    other = tmp_path / "strict.toml"
    other.write_text("[tool.videofactory.subtitle-check]\nmax-lines = 2.5\n", encoding="utf-8")
    bad = runner.invoke(main, ["subtitle", "check", "a.srt", "--config", str(other)])
    assert bad.exit_code != 0 and "max-lines must be a whole number" in bad.output
    other.write_text("[tool.videofactory.subtitle-check]\nmax-cpm = 1\n", encoding="utf-8")
    bad = runner.invoke(main, ["subtitle", "check", "a.srt", "--config", str(other)])
    assert bad.exit_code != 0 and "unknown subtitle-check setting 'max-cpm'" in bad.output
    other.write_text("[tool.videofactory.subtitle-check]\nmax-cps = 17\nmax_cps = 20\n", encoding="utf-8")
    bad = runner.invoke(main, ["subtitle", "check", "a.srt", "--config", str(other)])
    assert bad.exit_code != 0 and "duplicate subtitle-check setting" in bad.output
    for bad_value, message in (("nan", "max-cps must be a number"), ("inf", "max-cps must be a number")):
        other.write_text(f"[tool.videofactory.subtitle-check]\nmax-cps = {bad_value}\n", encoding="utf-8")
        bad = runner.invoke(main, ["subtitle", "check", "a.srt", "--config", str(other)])
        assert bad.exit_code != 0 and message in bad.output
    other.write_text("[tool.videofactory.subtitle-check]\nfps = 1000\n", encoding="utf-8")
    bad = runner.invoke(main, ["subtitle", "check", "a.srt", "--config", str(other)])
    assert bad.exit_code != 0 and "fps must be 240 or less" in bad.output
    other.write_text("not = [toml", encoding="utf-8")
    bad = runner.invoke(main, ["subtitle", "check", "a.srt", "--config", str(other)])
    assert bad.exit_code != 0 and "can't read it as TOML" in bad.output
