"""`diff_cues` / `vf subtitle diff`: what changed between two versions of a subtitle file."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory.cli import main
from videofactory.subtitles import Cue, SubtitleError, diff_cues, write_subtitles

OLD = [Cue(0, 1, "Hello"), Cue(1, 2, "World"), Cue(3, 4, "Bye"), Cue(5, 6, "The end")]


def test_identical_files_have_no_changes() -> None:
    assert diff_cues(OLD, list(OLD)) == []


def test_text_time_and_both_are_told_apart() -> None:
    new = [Cue(0, 1, "Hello!"), Cue(1.25, 2.25, "World"), Cue(3, 4.5, "Goodbye"), Cue(5, 6, "The end")]
    changes = diff_cues(OLD, new)
    assert [(c["change"], c["index"]) for c in changes] == [("text", 1), ("time", 2), ("text+time", 3)]
    assert changes[0]["old_text"] == "Hello" and changes[0]["new_text"] == "Hello!"
    assert (changes[1]["old_start"], changes[1]["new_start"]) == (1, 1.25)
    assert "old_text" not in changes[1] and "new_start" not in changes[0]


def test_an_inserted_or_deleted_cue_does_not_shift_the_rest() -> None:
    inserted = [*OLD[:2], Cue(2.2, 2.8, "Wait"), *OLD[2:]]
    assert [(c["change"], c["index"], c.get("new_text")) for c in diff_cues(OLD, inserted)] == [("added", 3, "Wait")]
    deleted = [OLD[0], *OLD[2:]]
    assert [(c["change"], c["index"], c.get("old_text")) for c in diff_cues(OLD, deleted)] == [("removed", 2, "World")]


def test_a_cue_rewritten_somewhere_else_in_time_is_removed_and_added() -> None:
    new = [*OLD[:3], Cue(8, 9, "A new ending")]
    assert [(c["change"], c["index"]) for c in diff_cues(OLD, new)] == [("removed", 4), ("added", 4)]


def test_formatting_only_change_counts_as_text_and_tolerance_absorbs_rounding() -> None:
    new = [Cue(0, 1.0004, "<i>Hello</i>"), *OLD[1:]]
    (change,) = diff_cues(OLD, new)
    assert change["change"] == "text" and change["new_text"] == "<i>Hello</i>"
    assert diff_cues(OLD, [Cue(0, 1.0004, "Hello"), *OLD[1:]]) == []
    assert [c["change"] for c in diff_cues(OLD, [Cue(0, 1.0004, "Hello"), *OLD[1:]], tolerance=0)] == ["time"]
    with pytest.raises(SubtitleError):
        diff_cues(OLD, OLD, tolerance=-1)


def test_cli_diff_across_formats_exit_codes_and_json(tmp_path: Path) -> None:
    srt = write_subtitles(OLD, tmp_path / "film.srt")
    ass = write_subtitles([Cue(0, 1, "Hello"), Cue(1, 2, "World\nagain"), *OLD[2:]], tmp_path / "film.ass")
    runner = CliRunner()
    same = runner.invoke(main, ["subtitle", "diff", str(srt), str(write_subtitles(OLD, tmp_path / "copy.ass"))])
    assert same.exit_code == 0 and same.output.strip().endswith("no changes")

    result = runner.invoke(main, ["subtitle", "diff", str(srt), str(ass)])
    assert result.exit_code == 1
    assert '~ 2 at 00:00:01,000: text "World" -> "World / again"' in result.output
    assert result.output.strip().endswith("1 changed, 0 added, 0 removed")

    as_json = runner.invoke(main, ["subtitle", "diff", str(srt), str(ass), "--json"])
    assert as_json.exit_code == 1
    assert [c["change"] for c in json.loads(as_json.output)["changes"]] == ["text"]
