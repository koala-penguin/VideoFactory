"""docs/CLI.md is generated from the click commands and must stay current."""

from __future__ import annotations

from pathlib import Path

from videofactory.cli_reference import render

DOC = Path(__file__).resolve().parents[1] / "docs" / "CLI.md"


def test_cli_reference_is_current() -> None:
    assert DOC.read_text(encoding="utf-8") == render(), (
        "docs/CLI.md is stale: run `python -m videofactory.cli_reference > docs/CLI.md`"
    )


def test_cli_reference_covers_every_command() -> None:
    text = render()
    for heading in ("## `vf plan`", "## `vf models`", "## `vf subtitle check`", "## `vf plugins new`", "## `vf schema`"):
        assert heading in text
    assert "[srt\\|ass\\|vtt]" in text  # pipes in choices are escaped so tables stay intact
