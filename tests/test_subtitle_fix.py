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
        "cue": 2, "start": 2.0, "message": "Cue 2 starts at 2.000s before cue 1 ends at 2.500s",
    }

    result = runner.invoke(main, ["subtitle", "check", str(bad), str(broken), "--format", "github"])
    assert result.exit_code == 1
    lines = result.output.splitlines()
    escaped = str(bad).replace(":", "%3A").replace(",", "%2C")
    assert lines[0] == (
        f"::error file={escaped},title=Subtitle check::Cue 2 starts at 2.000s before cue 1 ends at 2.500s (at 2.000s)"
    )
    assert lines[-1].endswith("broken.ass,title=Subtitle check::no cues")

    ok = runner.invoke(main, ["subtitle", "check", str(good), "--format", "json"])
    assert ok.exit_code == 0 and json.loads(ok.output)["ok"] is True
