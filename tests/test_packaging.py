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


def test_version_matches_package() -> None:
    import videofactory

    assert PYPROJECT["project"]["version"] == videofactory.__version__


def test_project_urls_point_at_the_repo() -> None:
    urls = PYPROJECT["project"]["urls"]
    assert urls["Homepage"] == "https://github.com/koala-penguin/VideoFactory"
    assert all(u.startswith("https://github.com/koala-penguin/VideoFactory") for u in urls.values())


def test_publish_workflow_only_runs_by_hand_and_uses_trusted_publishing() -> None:
    import yaml

    text = (ROOT / ".github" / "workflows" / "publish.yml").read_text(encoding="utf-8")
    wf = yaml.safe_load(text)
    triggers = wf.get("on", wf.get(True))  # PyYAML reads the bare key `on` as True
    assert set(triggers) == {"workflow_dispatch"}
    assert triggers["workflow_dispatch"]["inputs"]["target"]["default"] == "testpypi"
    assert wf["permissions"] == {"contents": "read"}
    publish = wf["jobs"]["publish"]
    assert publish["permissions"] == {"id-token": "write"}
    assert publish["environment"] == "${{ inputs.target }}"
    assert "secrets." not in text and "password" not in text


def test_readme_links_work_on_pypi() -> None:
    import re

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    targets = re.findall(r"\]\(([^)\s]+)\)", readme)
    relative = [t for t in targets if not re.match(r"https?://|#|mailto:", t)]
    assert not relative, f"relative links break on the PyPI page: {relative}"
    base = "https://github.com/koala-penguin/VideoFactory/"
    for url in targets:
        if url.startswith(base):
            path = re.sub(r"^(raw|blob|tree)/main/", "", url[len(base):]).split("#")[0]
            if path and not path.startswith(("actions", "labels", "issues", "releases")):
                assert (ROOT / path).exists(), f"README links to a missing file: {url}"


def test_ci_validates_example_manifests() -> None:
    import yaml

    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    runs = [step.get("run", "") for step in wf["jobs"]["test"]["steps"]]
    assert any(r.strip() == "vf validate examples/*.yaml" for r in runs)
