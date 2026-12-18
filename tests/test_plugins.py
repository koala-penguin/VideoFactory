"""Offline tests for the Provider Plugin SDK (entry-point discovery of third-party providers)."""

from __future__ import annotations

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
)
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
