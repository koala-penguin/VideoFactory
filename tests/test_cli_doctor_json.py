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
