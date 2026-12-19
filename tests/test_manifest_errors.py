"""Clear errors for manifest mistakes: unknown step types and invalid fields."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory.cli import main
from videofactory.models import ModelRegistry, ModelValidationError


def test_unknown_step_type_names_the_closest_known_type() -> None:
    registry = ModelRegistry()
    registry.check_task_type("video.subtitle")  # known: no error
    with pytest.raises(ModelValidationError, match=r"Unknown step type 'video.subtitel' in step 'a'\. Did you mean 'video.subtitle'\?"):
        registry.check_task_type("video.subtitel", step_name="a")
    with pytest.raises(ModelValidationError, match="Known types: .*video.assemble"):
        registry.check_task_type("zzz")


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "m.yaml"
    path.write_text(body, encoding="utf-8")
    return path


@pytest.mark.parametrize("command", ["plan", "run"])
def test_cli_reports_manifest_mistakes_without_a_traceback(tmp_path: Path, command: str) -> None:
    runner = CliRunner()
    typo = _write(tmp_path, "name: t\nsteps:\n  - name: a\n    type: image.synthetc\n    backend: local\n")
    result = runner.invoke(main, ["--workspace", str(tmp_path / "ws"), command, str(typo)])
    assert result.exit_code == 1
    assert "Did you mean 'image.synthetic'?" in result.output and "Traceback" not in result.output
    assert not (tmp_path / "ws" / "outputs" / "local").exists()  # nothing ran

    missing = _write(tmp_path, "name: t\nsteps:\n  - name: a\n")
    result = runner.invoke(main, ["--workspace", str(tmp_path / "ws"), command, str(missing)])
    assert result.exit_code == 1 and "steps.0.type: Field required" in result.output


def test_registered_plugin_types_count_as_known() -> None:
    from videofactory.plugins import plugin_model_specs

    registry = ModelRegistry()
    with pytest.raises(ModelValidationError):
        registry.check_task_type("audio.podcast")
    registry.register_models(
        list(plugin_model_specs("pod_web", {"pod_web:v1": {
            "task_types": ["audio.podcast"], "cost_tier": "TIER_0_LOCAL_FREE", "cost_class": "free"}}))
    )
    registry.check_task_type("audio.podcast")
