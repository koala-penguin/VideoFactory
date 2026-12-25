"""`vf subtitle convert --rewrap/--lint` with the project's [tool.videofactory.subtitle-check] limits."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory.cli import main
from videofactory.subtitles import Cue, parse_srt, text_width, to_srt

LONG = "We should leave before the storm reaches the harbour tonight, or we stay."


def _project(tmp_path: Path, table: str) -> Path:
    (tmp_path / "pyproject.toml").write_text(f"[tool.videofactory.subtitle-check]\n{table}\n", encoding="utf-8")
    src = tmp_path / "film.srt"
    src.write_text(to_srt([Cue(0, 4, LONG), Cue(5, 7, "Fine as is")]), encoding="utf-8")
    return src


def test_convert_rewrap_uses_project_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = _project(tmp_path, "max-width = 40\nmax-cps = 5")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "out.srt"
    result = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--rewrap", "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert "Limits from" in result.output and "max-width 40" in result.output
    assert "max-cps" not in result.output  # only --lint uses the reading-speed limit
    assert "to 2 line(s) of 40 columns" in result.output
    first = parse_srt(out.read_text(encoding="utf-8"))[0]
    assert all(text_width(line) <= 40 for line in first.text.splitlines())

    # An option on the command line wins over the project.
    wide = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--rewrap", "--max-width", "60", "--out", str(out)])
    assert wide.exit_code == 0, wide.output
    assert "of 60 columns" in wide.output and "Limits from" not in wide.output


def test_convert_lint_uses_project_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = _project(tmp_path, "max-cps = 5\nmax-width = 0")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "out.srt"
    result = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--lint", "--out", str(out)])
    assert result.exit_code == 1
    assert "max-cps 5" in result.output and "wide" not in result.output  # width check turned off by the project
    assert "nothing written" in result.output and not out.exists()


def test_convert_config_needs_rewrap_or_lint(tmp_path: Path) -> None:
    src = _project(tmp_path, "max-width = 40")
    result = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--config", str(tmp_path / "pyproject.toml")])
    assert result.exit_code == 2 and "only --rewrap and --lint" in result.output
    bad = tmp_path / "bad.toml"
    bad.write_text("[tool.videofactory.subtitle-check]\nmax-widht = 40\n", encoding="utf-8")
    result = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--rewrap", "--config", str(bad)])
    assert result.exit_code == 1 and "unknown subtitle-check setting 'max-widht'" in result.output


def test_convert_lint_cli_max_cps_overrides_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = _project(tmp_path, "max-cps = 5\nmax-width = 0")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "out.srt"
    # Looser CLI --max-cps overrides stricter project max-cps.
    ok = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--lint", "--max-cps", "25", "--out", str(out)])
    assert ok.exit_code == 0, ok.output
    assert "max-cps" not in ok.output and out.exists()

    # Stricter CLI --max-cps overrides looser project max-cps.
    (tmp_path / "pyproject.toml").write_text("[tool.videofactory.subtitle-check]\nmax-cps = 25\nmax-width = 0\n", encoding="utf-8")
    out2 = tmp_path / "out2.srt"
    fail = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--lint", "--max-cps", "5", "--out", str(out2)])
    assert fail.exit_code == 1
    assert "nothing written" in fail.output and not out2.exists()


def test_convert_rewrap_and_lint_combined(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = _project(tmp_path, "max-width = 40\nmax-cps = 25")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "out.srt"
    res = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--rewrap", "--lint", "--out", str(out)])
    assert res.exit_code == 0, res.output
    first = parse_srt(out.read_text(encoding="utf-8"))[0]
    assert all(text_width(line) <= 40 for line in first.text.splitlines())


def test_convert_rewrap_max_width_zero_and_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = _project(tmp_path, "max-width = 0")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "out.srt"
    zero = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--rewrap", "--out", str(out)])
    assert zero.exit_code == 0, zero.output
    assert "to 2 line(s) of 42 columns" in zero.output

    (tmp_path / "pyproject.toml").write_text("[tool.videofactory.subtitle-check]\nmax-width = 1\n", encoding="utf-8")
    one = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--rewrap", "--out", str(out)])
    assert one.exit_code == 1
    assert "max-width must be 2 or more" in one.output


def test_convert_arg_validation_runs_before_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "film.srt"
    src.write_text(to_srt([Cue(0, 4, LONG)]), encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[tool.videofactory.subtitle-check\nbroken", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    res = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--lint", "--out-dir", str(tmp_path)])
    assert res.exit_code == 2
    assert "Limits from" not in res.output
    assert "--out-dir" in res.output
