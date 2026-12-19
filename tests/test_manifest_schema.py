"""`vf schema` and docs/manifest.schema.json: every example validates, typos don't, and the file is current."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
import yaml
from click.testing import CliRunner

from videofactory.cli import main
from videofactory.manifest_schema import manifest_schema
from videofactory.models import ModelRegistry
from videofactory.plugins import plugin_model_specs

ROOT = Path(__file__).resolve().parents[1]
COMMITTED = ROOT / "docs" / "manifest.schema.json"


def test_committed_schema_is_current() -> None:
    fresh = json.dumps(manifest_schema(ModelRegistry()), indent=2, ensure_ascii=False) + "\n"
    assert COMMITTED.read_text(encoding="utf-8") == fresh, (
        "docs/manifest.schema.json is stale: run `VF_DISABLE_PLUGINS=1 vf schema --out docs/manifest.schema.json`"
    )


@pytest.mark.parametrize("example", sorted((ROOT / "examples").glob("*.yaml")), ids=lambda p: p.name)
def test_examples_validate(example: Path) -> None:
    schema = json.loads(COMMITTED.read_text(encoding="utf-8"))
    jsonschema.validate(yaml.safe_load(example.read_text(encoding="utf-8")), schema)


@pytest.mark.parametrize(
    "step",
    [
        {"name": "a", "type": "video.subtitel"},
        {"name": "a", "type": "video.generate", "model": "flow:omni-9"},
        {"name": "a", "type": "video.generate", "backend": "flwo"},
        {"type": "video.generate"},
    ],
)
def test_typos_are_rejected(step: dict) -> None:
    schema = manifest_schema(ModelRegistry())
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"name": "t", "steps": [step]}, schema)


def test_aliases_and_plugin_models_are_allowed() -> None:
    registry = ModelRegistry()
    registry.register_models(list(plugin_model_specs("pod_web", {"pod_web:v1": {
        "task_types": ["audio.podcast"], "cost_tier": "TIER_0_LOCAL_FREE", "cost_class": "free"}})))
    schema = manifest_schema(registry)
    jsonschema.validate(
        {"name": "t", "steps": [
            {"name": "a", "type": "video.generate", "model": "omni-1.2"},
            {"name": "b", "type": "audio.podcast", "model": "pod_web:v1", "backend": "pod_web"},
        ]},
        schema,
    )


def test_vf_schema_prints_and_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VF_DISABLE_PLUGINS", "1")
    runner = CliRunner()
    printed = runner.invoke(main, ["schema"])
    assert printed.exit_code == 0, printed.output
    assert json.loads(printed.output)["title"] == "VideoFactory project manifest"
    out = tmp_path / "s" / "manifest.schema.json"
    written = runner.invoke(main, ["schema", "--out", str(out)])
    assert written.exit_code == 0 and out.read_text(encoding="utf-8") == COMMITTED.read_text(encoding="utf-8")


@pytest.mark.parametrize("example", sorted((ROOT / "examples").glob("*.yaml")), ids=lambda p: p.name)
def test_examples_point_editors_at_the_schema(example: Path) -> None:
    first = example.read_text(encoding="utf-8").splitlines()[0]
    assert first == f"# yaml-language-server: $schema={json.loads(COMMITTED.read_text(encoding='utf-8'))['$id']}"
