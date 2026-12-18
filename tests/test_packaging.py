"""Packaging checks: everything the installed package reads at runtime ships in the wheel."""

from __future__ import annotations

import fnmatch
import shutil
import tomllib
from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory.cli import main as vf_main
from videofactory.providers.local_media import verify_media

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "src" / "videofactory"
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="FFmpeg not on PATH"
)


def test_every_data_file_in_the_package_is_declared_as_package_data() -> None:
    patterns = PYPROJECT["tool"]["setuptools"]["package-data"]["videofactory"]
    data_files = [
        p.relative_to(PKG).as_posix()
        for p in PKG.rglob("*")
        if p.is_file() and p.suffix not in (".py", ".pyc") and "__pycache__" not in p.parts
    ]
    assert data_files, "expected models.yaml and friends"
    missing = [f for f in data_files if not any(fnmatch.fnmatch(f, pat) for pat in patterns)]
    assert not missing, f"not shipped in the wheel: {missing}"


def test_packaged_demo_manifest_matches_the_example() -> None:
    packaged = (PKG / "examples" / "hello_offline.yaml").read_bytes()
    assert packaged == (ROOT / "examples" / "hello_offline.yaml").read_bytes()


def test_console_script_and_python_floor() -> None:
    assert PYPROJECT["project"]["scripts"]["vf"] == "videofactory.cli:main"
    assert PYPROJECT["project"]["requires-python"] == ">=3.11"


def test_vf_demo_plan_only_needs_no_ffmpeg(tmp_path: Path) -> None:
    result = CliRunner().invoke(vf_main, ["--workspace", str(tmp_path), "demo", "--plan-only"])
    assert result.exit_code == 0, result.output
    assert "final_cut: local:ffmpeg-assemble (local) RUN" in result.output


def test_vf_demo_save_manifest_never_overwrites(tmp_path: Path) -> None:
    target = tmp_path / "mine" / "hello.yaml"
    ok = CliRunner().invoke(
        vf_main, ["--workspace", str(tmp_path), "demo", "--plan-only", "--save-manifest", str(target)]
    )
    assert ok.exit_code == 0, ok.output
    assert target.read_bytes() == (PKG / "examples" / "hello_offline.yaml").read_bytes()
    target.write_text("# my edits\n", encoding="utf-8")
    again = CliRunner().invoke(
        vf_main, ["--workspace", str(tmp_path), "demo", "--plan-only", "--save-manifest", str(target)]
    )
    assert again.exit_code != 0 and "already exists" in again.output
    assert target.read_text(encoding="utf-8") == "# my edits\n"


def test_vf_demo_reports_missing_ffmpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from videofactory.providers import local_media

    def _missing(name: str = "ffmpeg") -> str:
        raise FileNotFoundError(f"{name} binary not found on PATH")

    monkeypatch.setattr(local_media, "find_ffmpeg_bin", _missing)
    result = CliRunner().invoke(vf_main, ["--workspace", str(tmp_path), "demo"])
    assert result.exit_code != 0 and "Install FFmpeg" in result.output


@needs_ffmpeg
def test_vf_demo_renders_the_offline_mp4(tmp_path: Path) -> None:
    result = CliRunner().invoke(vf_main, ["--workspace", str(tmp_path), "demo"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    finals = list((tmp_path / "outputs" / "local").glob("*_final_cut.mp4"))
    assert len(finals) == 1
    assert verify_media(finals[0])["has_audio"] is True
