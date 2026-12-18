"""`vf plugins new` writes a plugin package that VideoFactory discovers and whose own tests pass."""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory.cli import main
from videofactory.plugin_scaffold import ScaffoldError, scaffold_plugin
from videofactory.plugins import ENTRY_POINT_GROUP, create_plugin_provider, discover_provider_plugins, plugin_context
from videofactory.providers.base import ErrorClass, ProviderError, StepSpec


def test_cli_creates_package_and_refuses_to_overwrite(tmp_path: Path) -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["plugins", "new", "my_api", "--dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    root = tmp_path / "vf-my-api-plugin"
    assert "Created" in result.output and root.is_dir()
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) == [
        "README.md",
        "pyproject.toml",
        "src/vf_my_api_plugin/__init__.py",
        "tests/test_plugin.py",
    ]
    again = runner.invoke(main, ["plugins", "new", "my_api", "--dir", str(tmp_path)])
    assert again.exit_code != 0 and "already exists" in again.output


@pytest.mark.parametrize("name", ["flow", "My-API", "x", "9lives", "a" * 41])
def test_bad_names_are_refused(tmp_path: Path, name: str) -> None:
    with pytest.raises(ScaffoldError):
        scaffold_plugin(name, tmp_path)
    assert not any(tmp_path.iterdir())


def test_scaffold_is_discovered_and_fails_safe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = scaffold_plugin("my_api", tmp_path)
    monkeypatch.syspath_prepend(str(root / "src"))
    monkeypatch.delenv("VF_DISABLE_PLUGINS", raising=False)
    meta = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    eps = [EntryPoint(name=n, value=v, group=ENTRY_POINT_GROUP) for n, v in meta["project"]["entry-points"][ENTRY_POINT_GROUP].items()]
    try:
        found = discover_provider_plugins(eps)
        assert not found.problems and set(found.plugins) == {"my_api"}
        assert found.plugins["my_api"].models == ()  # nothing routes to an unfinished plugin
        provider = create_plugin_provider(found.plugins["my_api"], plugin_context(tmp_path, "my_api", "default"))
        assert provider.preflight().ready is False
        step = StepSpec(step_id="s", name="s", step_type="image.generate", backend="my_api", model_id="my_api:x")
        with pytest.raises(ProviderError) as info:
            provider.submit(step)
        assert info.value.error_class == ErrorClass.PRE_SUBMIT and info.value.charged == "no"
    finally:
        sys.modules.pop("vf_my_api_plugin", None)


def test_scaffold_own_tests_pass(tmp_path: Path) -> None:
    root = scaffold_plugin("my_api", tmp_path)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root / "src"), os.environ.get("PYTHONPATH", "")])}
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(root / "tests")],
        cwd=root, env=env, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "3 passed" in proc.stdout
