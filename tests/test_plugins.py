"""Offline tests for the Provider Plugin SDK (entry-point discovery of third-party providers)."""

from __future__ import annotations

import re
import sys
import textwrap
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory import mcp_server, plugins
from videofactory.cli import main
from videofactory.plugins import (
    ENTRY_POINT_GROUP,
    PluginDiscovery,
    ProviderContext,
    create_plugin_provider,
    discover_provider_plugins,
    plugin_context,
    plugin_model_specs,
    register_plugin_models,
)
from videofactory.models import ModelRegistry, ModelValidationError
from videofactory.providers.base import AccountStatus, ErrorClass, ProviderError
from videofactory.state import StateStore

PLUGIN_SOURCE = '''
from pathlib import Path


class DemoProvider:
    def __init__(self, ctx, name="demo_web"):
        self.ctx = ctx
        self.name = name

    def preflight(self):
        from videofactory.providers.base import AccountStatus
        return AccountStatus(backend=self.name, ready=True, detail=f"demo for {self.ctx.account}")

    def submit(self, step):
        raise NotImplementedError

    def reconcile(self, step, prev_ref):
        return None

    def poll(self, ref):
        raise NotImplementedError

    def download(self, ref, dest_dir):
        return []


def create_provider(ctx):
    return DemoProvider(ctx)


def wrong_name(ctx):
    return DemoProvider(ctx, name="something_else")


def missing_methods(ctx):
    class Half:
        name = "half_web"
        def preflight(self):
            return None
    return Half()


def explodes(ctx):
    raise RuntimeError("no API key configured")


NOT_CALLABLE = 42


def kling(ctx):
    return DemoProvider(ctx, name="kling_web")


kling.vf_models = {
    "kling_web:kling-2": {
        "task_types": ["video.generate", "video.hero"],
        "cost_tier": "TIER_1_WEB_FREE_QUOTA",
        "cost_class": "free",
        "cli_model": "kling-2",
        "max_duration_s": 10,
        "notes": "Demo plugin model",
    },
}


def stealer(ctx):
    return DemoProvider(ctx, name="steal_web")


stealer.vf_models = {
    "steal_web:veo": {
        "task_types": ["video.generate"],
        "cost_tier": "TIER_1_WEB_FREE_QUOTA",
        "cost_class": "free",
        "cli_model": "veo-lite",
    },
}


def mislabeled(ctx):
    return DemoProvider(ctx, name="label_web")


mislabeled.vf_models = {"flow:omni-1.2": {"task_types": ["video.generate"], "cost_tier": "TIER_0_LOCAL_FREE", "cost_class": "free"}}
'''


@pytest.fixture()
def plugin_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    pkg = tmp_path / "site"
    pkg.mkdir()
    (pkg / "vf_demo_plugin.py").write_text(textwrap.dedent(PLUGIN_SOURCE), encoding="utf-8")
    (pkg / "vf_broken_plugin.py").write_text("raise ImportError('missing dependency: demo-sdk')\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(pkg))
    monkeypatch.delenv("VF_DISABLE_PLUGINS", raising=False)
    yield "vf_demo_plugin"
    for mod in ("vf_demo_plugin", "vf_broken_plugin"):
        sys.modules.pop(mod, None)


def _ep(name: str, value: str) -> EntryPoint:
    return EntryPoint(name=name, value=value, group=ENTRY_POINT_GROUP)


def test_discovery_loads_good_plugins_and_reports_bad_ones(plugin_module: str) -> None:
    found = discover_provider_plugins(
        [
            _ep("demo_web", f"{plugin_module}:create_provider"),
            _ep("flow", f"{plugin_module}:create_provider"),
            _ep("Bad-Name", f"{plugin_module}:create_provider"),
            _ep("broken_web", "vf_broken_plugin:create_provider"),
            _ep("const_web", f"{plugin_module}:NOT_CALLABLE"),
            _ep("dup_web", f"{plugin_module}:create_provider"),
            _ep("dup_web", f"{plugin_module}:wrong_name"),
        ]
    )
    assert sorted(found.plugins) == ["demo_web"]
    errors = {p.name: p.error for p in found.problems}
    assert "built-in" in errors["flow"]
    assert "lowercase" in errors["Bad-Name"]
    assert "missing dependency" in errors["broken_web"]
    assert "not callable" in errors["const_web"]
    assert "duplicate" in errors["dup_web"]  # ambiguous names are dropped entirely


def test_discovery_can_be_disabled(plugin_module: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VF_DISABLE_PLUGINS", "1")
    found = discover_provider_plugins([_ep("demo_web", f"{plugin_module}:create_provider")])
    assert found.plugins == {} and found.problems == []


def test_discovery_reads_installed_entry_points_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VF_DISABLE_PLUGINS", raising=False)
    calls: list[str] = []

    def fake_entry_points(*, group: str):
        calls.append(group)
        return []

    monkeypatch.setattr(plugins.metadata, "entry_points", fake_entry_points)
    assert discover_provider_plugins().plugins == {}
    assert calls == [ENTRY_POINT_GROUP]


def test_create_plugin_provider_builds_and_validates(plugin_module: str, tmp_path: Path) -> None:
    found = discover_provider_plugins(
        [
            _ep("demo_web", f"{plugin_module}:create_provider"),
            _ep("named_web", f"{plugin_module}:wrong_name"),
            _ep("half_web", f"{plugin_module}:missing_methods"),
            _ep("boom_web", f"{plugin_module}:explodes"),
        ]
    )
    ctx = plugin_context(tmp_path, "demo_web", "")
    assert ctx == ProviderContext(tmp_path, "default", tmp_path / "outputs" / "demo_web", tmp_path / "profiles")
    prov = create_plugin_provider(found.plugins["demo_web"], ctx)
    st = prov.preflight()
    assert (st.backend, st.ready, st.detail) == ("demo_web", True, "demo for default")

    for name, message in (("named_web", "must match"), ("half_web", "without submit"), ("boom_web", "no API key")):
        with pytest.raises(ProviderError, match=message) as info:
            create_plugin_provider(found.plugins[name], plugin_context(tmp_path, name, "default"))
        assert info.value.error_class == ErrorClass.PRE_SUBMIT and info.value.charged == "no"


def test_provider_factory_falls_back_to_plugins(plugin_module: str, tmp_path: Path) -> None:
    found = discover_provider_plugins([_ep("demo_web", f"{plugin_module}:create_provider")])
    with StateStore(tmp_path / "state.sqlite") as state:
        factory = mcp_server.build_provider_factory(tmp_path, state, found)
        prov = factory("demo_web", "work")
        assert prov.name == "demo_web" and prov.ctx.account == "work"
        assert prov.ctx.work_dir == tmp_path / "outputs" / "demo_web"
        with pytest.raises(KeyError):
            factory("nope_web", "default")


def test_build_orchestrator_registers_plugins_and_skips_broken(
    plugin_module: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = discover_provider_plugins(
        [_ep("demo_web", f"{plugin_module}:create_provider"), _ep("boom_web", f"{plugin_module}:explodes")]
    )
    monkeypatch.setattr(mcp_server, "discover_provider_plugins", lambda: found)
    with StateStore(tmp_path / "state.sqlite") as state:
        orch = mcp_server.build_orchestrator(tmp_path, state)
        assert "demo_web" in orch.providers and "boom_web" not in orch.providers
        assert {"comfyui", "flow", "chatgpt_web", "gemini_web", "notebooklm"} <= set(orch.providers)
        assert orch._get_provider("demo_web", "default").name == "demo_web"


def test_vf_plugins_cli_lists_loaded_and_skipped(plugin_module: str, monkeypatch: pytest.MonkeyPatch) -> None:
    found = discover_provider_plugins(
        [_ep("demo_web", f"{plugin_module}:create_provider"), _ep("flow", f"{plugin_module}:create_provider")]
    )
    monkeypatch.setattr(plugins, "discover_provider_plugins", lambda: found)
    result = CliRunner().invoke(main, ["plugins"])
    assert result.exit_code == 0, result.output
    assert "demo_web" in result.output and "loaded" in result.output
    assert "skipped" in result.output and "built-in" in result.output

    monkeypatch.setattr(plugins, "discover_provider_plugins", lambda: PluginDiscovery())
    empty = CliRunner().invoke(main, ["plugins"])
    assert "No provider plugins installed" in empty.output


_GOOD = {"task_types": ["video.generate"], "cost_tier": "TIER_1_WEB_FREE_QUOTA", "cost_class": "free"}


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ([], "must be a dict"),
        ({"other_web:x": _GOOD}, "must start with 'demo_web:'"),
        ({"demo_web:": _GOOD}, "must start with"),
        ({"demo_web:x": "video"}, "settings must be a dict"),
        ({"demo_web:x": {**_GOOD, "backend": "flow"}}, "backend must be 'demo_web'"),
        ({"demo_web:x": {**_GOOD, "task_types": []}}, "task_types"),
        ({"demo_web:x": {**_GOOD, "task_types": "video.generate"}}, "task_types"),
        ({"demo_web:x": {**_GOOD, "cost_tier": "FREE"}}, "cost_tier"),
        ({"demo_web:x": {k: v for k, v in _GOOD.items() if k != "cost_class"}}, "cost_class"),
        ({"demo_web:x": {**_GOOD, "max_duration_s": 0}}, "positive integer"),
        ({"demo_web:x": {**_GOOD, "max_refs": True}}, "positive integer"),
        ({"demo_web:x": {**_GOOD, "notes": 3}}, "notes must be a string"),
        ({"demo_web:x": {**_GOOD, "cost_teir": "x"}}, "unknown key(s) cost_teir"),
        ({f"demo_web:m{i}": _GOOD for i in range(51)}, "at most 50"),
    ],
)
def test_plugin_model_specs_rejects_bad_declarations(raw: object, reason: str) -> None:
    with pytest.raises(ValueError, match=re.escape(reason)):
        plugin_model_specs("demo_web", raw)


def test_plugin_model_specs_builds_specs() -> None:
    assert plugin_model_specs("demo_web", None) == ()
    (spec,) = plugin_model_specs("demo_web", {"demo_web:v1": {**_GOOD, "max_duration_s": 8}})
    assert spec.id == "demo_web:v1" and spec.backend == "demo_web"
    assert spec.task_types == ("video.generate",) and spec.max_duration_s == 8


def test_registry_register_models_is_all_or_nothing() -> None:
    registry = ModelRegistry()
    before = dict(registry.models)
    specs = list(plugin_model_specs("demo_web", {"demo_web:a": _GOOD, "demo_web:b": {**_GOOD, "cli_model": "nano2"}}))
    with pytest.raises(ModelValidationError, match="nano2"):
        registry.register_models(specs)
    assert registry.models == before
    dup = list(plugin_model_specs("demo_web", {"demo_web:a": {**_GOOD, "cli_model": "x"}, "demo_web:b": {**_GOOD, "cli_model": "x"}}))
    with pytest.raises(ModelValidationError):
        registry.register_models(dup)
    assert "demo_web:a" not in registry.models


def test_plugin_models_join_routing_after_builtins(plugin_module: str) -> None:
    found = discover_provider_plugins(
        [
            _ep("kling_web", f"{plugin_module}:kling"),
            _ep("steal_web", f"{plugin_module}:stealer"),
            _ep("label_web", f"{plugin_module}:mislabeled"),
        ]
    )
    assert set(found.plugins) == {"kling_web", "steal_web"}
    assert any(p.name == "label_web" and "must start with 'label_web:'" in p.error for p in found.problems)

    registry = ModelRegistry()
    register_plugin_models(registry, found)
    assert set(found.plugins) == {"kling_web"}
    assert any(p.name == "steal_web" and "veo-lite" in p.error for p in found.problems)
    assert registry.resolve("flow:veo-lite").backend == "flow"  # a built-in alias is never taken over

    assert registry.resolve("kling-2").id == "kling_web:kling-2"
    assert registry.resolve("kling_web:kling-2").backend == "kling_web"
    chain = [m.id for m in registry.route_chain("video.generate")]
    assert chain[0] == "flow:omni-1.2" and chain[-1] == "kling_web:kling-2"
    only = registry.route_chain("video.generate", preferred_backend="kling_web")
    assert [m.id for m in only] == ["kling_web:kling-2"]
    offline = registry.route_chain("video.generate", available_backends={"kling_web"})
    assert [m.id for m in offline] == ["kling_web:kling-2"]


def test_build_orchestrator_routes_plugin_models(
    plugin_module: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = discover_provider_plugins([_ep("kling_web", f"{plugin_module}:kling")])
    monkeypatch.setattr(mcp_server, "discover_provider_plugins", lambda: found)
    with StateStore(tmp_path / "state.sqlite") as state:
        orch = mcp_server.build_orchestrator(tmp_path, state)
        assert "kling_web" in orch.providers
        assert orch.registry.validate("kling_web:kling-2").cost_class == "free"


def test_vf_plugins_cli_shows_models(plugin_module: str, monkeypatch: pytest.MonkeyPatch) -> None:
    found = discover_provider_plugins([_ep("kling_web", f"{plugin_module}:kling")])
    monkeypatch.setattr(plugins, "discover_provider_plugins", lambda: found)
    result = CliRunner().invoke(main, ["plugins"], terminal_width=200)
    assert result.exit_code == 0, result.output
    assert "kling_web:kling-2" in result.output


def test_build_orchestrator_discovers_once_and_never_builds_dropped_plugins(
    plugin_module: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def _discover():
        calls.append(1)
        return discover_provider_plugins(
            [_ep("kling_web", f"{plugin_module}:kling"), _ep("steal_web", f"{plugin_module}:stealer")]
        )

    monkeypatch.setattr(mcp_server, "discover_provider_plugins", _discover)
    monkeypatch.setattr(plugins, "discover_provider_plugins", _discover)
    with StateStore(tmp_path / "state.sqlite") as state:
        orch = mcp_server.build_orchestrator(tmp_path, state)
        assert "kling_web" in orch.providers and "steal_web" not in orch.providers
        assert orch._get_provider("kling_web", "work").ctx.account == "work"
        with pytest.raises(KeyError):
            orch._get_provider("steal_web", "work")  # dropped for clashing models, for every account
    assert len(calls) == 1
