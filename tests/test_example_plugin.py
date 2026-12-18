"""The example plugin under examples/plugins/ is discovered, routed and run end to end, offline."""

from __future__ import annotations

import sys
import tomllib
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
from PIL import Image

from videofactory.manifest import load_manifest
from videofactory.models import ModelRegistry
from videofactory.orchestrator import Orchestrator
from videofactory.plugins import (
    ENTRY_POINT_GROUP,
    create_plugin_provider,
    discover_provider_plugins,
    plugin_context,
    register_plugin_models,
)
from videofactory.state import StateStore

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "examples" / "plugins" / "vf-example-plugin"


@pytest.fixture()
def example_entry_points(monkeypatch: pytest.MonkeyPatch) -> list[EntryPoint]:
    monkeypatch.syspath_prepend(str(PLUGIN_DIR / "src"))
    monkeypatch.delenv("VF_DISABLE_PLUGINS", raising=False)
    meta = tomllib.loads((PLUGIN_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    eps = meta["project"]["entry-points"][ENTRY_POINT_GROUP]
    yield [EntryPoint(name=name, value=value, group=ENTRY_POINT_GROUP) for name, value in eps.items()]
    sys.modules.pop("vf_example_plugin", None)


def test_example_plugin_is_discovered_with_its_model(example_entry_points: list[EntryPoint]) -> None:
    found = discover_provider_plugins(example_entry_points)
    assert not found.problems
    assert set(found.plugins) == {"solid_card"}
    registry = ModelRegistry()
    register_plugin_models(registry, found)
    assert registry.resolve("solid-flat").id == "solid_card:flat"
    assert [m.id for m in registry.route_chain("image.generate", available_backends={"solid_card"})] == [
        "solid_card:flat"
    ]


def test_example_plugin_renders_a_card_through_the_orchestrator(
    example_entry_points: list[EntryPoint], tmp_path: Path
) -> None:
    found = discover_provider_plugins(example_entry_points)
    registry = ModelRegistry()
    register_plugin_models(registry, found)
    provider = create_plugin_provider(found.plugins["solid_card"], plugin_context(tmp_path, "solid_card", "default"))
    assert provider.preflight().ready

    manifest_path = tmp_path / "card.yaml"
    manifest_path.write_text(
        "name: plugin_card\nsteps:\n"
        "  - name: card\n    type: image.generate\n    model: solid_card:flat\n"
        "    params: {color: '#1B2A4A', width: 64, height: 36}\n",
        encoding="utf-8",
    )
    manifest = load_manifest(manifest_path)
    with StateStore(tmp_path / "state.sqlite") as state:

        def factory(backend: str, account: str):
            assert backend == "solid_card"
            return provider

        orch = Orchestrator(
            workspace_root=tmp_path,
            state_store=state,
            providers={"solid_card": provider},
            provider_factory=factory,
            registry=registry,
            jitter_range=(0.0, 0.0),
        )
        assert [p.backend for p in orch.plan(manifest)] == ["solid_card"]
        outputs = orch.run(manifest)
        (card,) = outputs["card"]
        with Image.open(card) as im:
            assert im.size == (64, 36)
            assert im.getpixel((10, 10)) == (0x1B, 0x2A, 0x4A)
        assert all(p.cached for p in orch.plan(manifest))


def test_example_plugin_rejects_bad_params(example_entry_points: list[EntryPoint], tmp_path: Path) -> None:
    from videofactory.providers.base import ErrorClass, ProviderError, StepSpec

    found = discover_provider_plugins(example_entry_points)
    provider = create_plugin_provider(found.plugins["solid_card"], plugin_context(tmp_path, "solid_card", "default"))
    for params in ({"color": "red"}, {"width": 8}, {"height": True}):
        step = StepSpec(step_id="s1", name="card", step_type="image.generate", backend="solid_card",
                        model_id="solid_card:flat", params=params)
        with pytest.raises(ProviderError) as info:
            provider.submit(step)
        assert info.value.error_class == ErrorClass.PRE_SUBMIT
    assert not (tmp_path / "outputs" / "solid_card").exists()
