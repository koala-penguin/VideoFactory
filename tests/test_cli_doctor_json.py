"""`vf doctor --json` reports tools and providers without network access (providers faked)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from videofactory import cli
from videofactory.providers.base import AccountStatus


class _Fake:
    def __init__(self, name: str, ready: bool) -> None:
        self.name, self.ready = name, ready

    def preflight(self) -> AccountStatus:
        return AccountStatus(backend=self.name, ready=self.ready, detail=f"{self.name} detail", credits=3.0 if self.ready else None)


def test_doctor_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = SimpleNamespace(providers={"flow": _Fake("flow", True), "comfyui": _Fake("comfyui", False)})
    monkeypatch.setattr(cli, "build_orchestrator", lambda root, state: fake)
    result = CliRunner().invoke(cli.main, ["--workspace", str(tmp_path), "doctor", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["version"] == cli.__version__ and data["workspace"] == str(tmp_path.resolve())
    assert data["providers"] == {
        "flow": {"ready": True, "detail": "flow detail", "credits": 3.0},
        "comfyui": {"ready": False, "detail": "comfyui detail", "credits": None},
    }
    assert data["circuit_breakers"] == [] or isinstance(data["circuit_breakers"], (list, dict))
    assert (data["ffmpeg"]["path"] is None) == (shutil.which("ffmpeg") is None)
    assert isinstance(data["ffmpeg"]["libass"], bool)
    assert set(data["browser"]) == {"kind", "path"}


def test_workspace_defaults_to_vf_workspace_envvar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "vf_root"
    other = tmp_path / "other_cwd"
    ws.mkdir()
    other.mkdir()
    monkeypatch.chdir(other)
    monkeypatch.delenv("VF_WORKSPACE", raising=False)

    fake = SimpleNamespace(providers={"flow": _Fake("flow", True)})
    monkeypatch.setattr(cli, "build_orchestrator", lambda root, state: fake)
    result = CliRunner().invoke(cli.main, ["doctor", "--json"], env={"VF_WORKSPACE": str(ws)})
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["workspace"] == str(ws.resolve())


def test_workspace_cli_flag_overrides_vf_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_ws = tmp_path / "env_root"
    cli_ws = tmp_path / "cli_root"
    env_ws.mkdir()
    cli_ws.mkdir()
    monkeypatch.delenv("VF_WORKSPACE", raising=False)

    fake = SimpleNamespace(providers={"flow": _Fake("flow", True)})
    monkeypatch.setattr(cli, "build_orchestrator", lambda root, state: fake)
    result = CliRunner().invoke(
        cli.main,
        ["--workspace", str(cli_ws), "doctor", "--json"],
        env={"VF_WORKSPACE": str(env_ws)},
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["workspace"] == str(cli_ws.resolve())


def test_mcp_uses_vf_workspace_envvar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "vf_root"
    other = tmp_path / "other_cwd"
    ws.mkdir()
    other.mkdir()
    monkeypatch.chdir(other)
    monkeypatch.delenv("VF_WORKSPACE", raising=False)

    recorded: list[Path | None] = []
    monkeypatch.setattr(cli, "run_mcp", lambda root=None: recorded.append(root))
    result = CliRunner().invoke(cli.main, ["mcp"], env={"VF_WORKSPACE": str(ws)})
    assert result.exit_code == 0, result.output
    assert recorded == [ws.resolve()]


def test_blank_vf_workspace_falls_back_to_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other_cwd"
    other.mkdir()
    monkeypatch.chdir(other)
    monkeypatch.delenv("VF_WORKSPACE", raising=False)

    fake = SimpleNamespace(providers={"flow": _Fake("flow", True)})
    monkeypatch.setattr(cli, "build_orchestrator", lambda root, state: fake)
    result = CliRunner().invoke(cli.main, ["doctor", "--json"], env={"VF_WORKSPACE": "   "})
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["workspace"] == str(other.resolve())
