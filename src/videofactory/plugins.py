"""Provider Plugin SDK: discover third-party providers through Python entry points.

A separately installed package registers a provider factory in the ``videofactory.providers``
entry-point group, for example in its ``pyproject.toml``::

    [project.entry-points."videofactory.providers"]
    kling_web = "vf_kling.provider:create_provider"

The entry-point name is the backend name (``kling_web``) used in ``models.yaml`` and manifests.
The object it points to is called as ``factory(ctx)`` with a :class:`ProviderContext` and must
return an object implementing the :class:`~videofactory.providers.base.Provider` protocol
(``name``, ``preflight``, ``submit``, ``reconcile``, ``poll``, ``download``). A provider class
whose ``__init__`` takes a single ``ctx`` argument works as a factory too.

Safety rules: plugins can never replace a built-in backend, names must be lowercase identifiers,
a broken plugin is reported instead of breaking the others, and ``VF_DISABLE_PLUGINS=1`` turns
discovery off entirely. Plugins are ordinary installed Python code, so only install ones you trust.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from typing import Any

from .providers.base import ErrorClass, Provider, ProviderError

ENTRY_POINT_GROUP = "videofactory.providers"
DISABLE_ENV = "VF_DISABLE_PLUGINS"
BUILTIN_BACKENDS = frozenset({"comfyui", "flow", "chatgpt_web", "gemini_web", "notebooklm", "local"})
REQUIRED_METHODS = ("preflight", "submit", "reconcile", "poll", "download")
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")


@dataclass(frozen=True)
class ProviderContext:
    """What a plugin factory gets to build its provider."""

    workspace_root: Path
    account: str
    work_dir: Path  # <workspace>/outputs/<backend>, for downloads and scratch files
    profiles_dir: Path  # <workspace>/profiles, local-only (git-ignored) per-account state


@dataclass(frozen=True)
class ProviderPlugin:
    name: str
    factory: Callable[[ProviderContext], Any]
    source: str  # "dist-name 1.2.3 (module:attr)"


@dataclass(frozen=True)
class PluginProblem:
    name: str
    source: str
    error: str


@dataclass
class PluginDiscovery:
    plugins: dict[str, ProviderPlugin] = field(default_factory=dict)
    problems: list[PluginProblem] = field(default_factory=list)


def plugins_disabled() -> bool:
    return os.environ.get(DISABLE_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _source(ep: metadata.EntryPoint) -> str:
    dist = getattr(ep, "dist", None)
    if dist is not None:
        try:
            return f"{dist.metadata['Name']} {dist.version} ({ep.value})"
        except Exception:  # pragma: no cover - broken metadata
            pass
    return ep.value


def discover_provider_plugins(entry_points: Iterable[metadata.EntryPoint] | None = None) -> PluginDiscovery:
    """Load every ``videofactory.providers`` entry point; never raises for a bad plugin."""
    found = PluginDiscovery()
    if plugins_disabled():
        return found
    if entry_points is None:
        entry_points = metadata.entry_points(group=ENTRY_POINT_GROUP)
    seen: dict[str, str] = {}
    for ep in entry_points:
        src = _source(ep)
        name = ep.name
        if not _NAME_RE.match(name):
            found.problems.append(PluginProblem(name, src, "name must be 2-40 lowercase letters, digits or _"))
            continue
        if name in BUILTIN_BACKENDS:
            found.problems.append(PluginProblem(name, src, "name clashes with a built-in backend"))
            continue
        if name in seen:
            found.problems.append(PluginProblem(name, src, f"duplicate name, already provided by {seen[name]}"))
            found.plugins.pop(name, None)
            continue
        seen[name] = src
        try:
            factory = ep.load()
        except Exception as exc:  # third-party import errors of any kind
            found.problems.append(PluginProblem(name, src, f"import failed: {type(exc).__name__}: {exc}"))
            continue
        if not callable(factory):
            found.problems.append(PluginProblem(name, src, "entry point is not callable"))
            continue
        found.plugins[name] = ProviderPlugin(name=name, factory=factory, source=src)
    return found


def check_provider(obj: Any, expected_name: str) -> Provider:
    """Verify ``obj`` implements the Provider protocol for backend ``expected_name``."""
    missing = [m for m in REQUIRED_METHODS if not callable(getattr(obj, m, None))]
    if missing:
        raise ProviderError(
            f"Plugin '{expected_name}' returned {type(obj).__name__} without {', '.join(missing)}()",
            error_class=ErrorClass.PRE_SUBMIT,
            charged="no",
        )
    name = getattr(obj, "name", None)
    if name != expected_name:
        raise ProviderError(
            f"Plugin '{expected_name}' returned a provider named {name!r}; its name must match the entry point",
            error_class=ErrorClass.PRE_SUBMIT,
            charged="no",
        )
    return obj


def create_plugin_provider(plugin: ProviderPlugin, ctx: ProviderContext) -> Provider:
    """Build and validate a provider from a plugin; failures are PRE_SUBMIT with charged='no'."""
    try:
        obj = plugin.factory(ctx)
    except ProviderError:
        raise
    except Exception as exc:
        raise ProviderError(
            f"Plugin '{plugin.name}' failed to create its provider: {type(exc).__name__}: {exc}",
            error_class=ErrorClass.PRE_SUBMIT,
            charged="no",
        ) from exc
    return check_provider(obj, plugin.name)


def plugin_context(root: Path, backend: str, account: str) -> ProviderContext:
    return ProviderContext(
        workspace_root=root,
        account=account or "default",
        work_dir=root / "outputs" / backend,
        profiles_dir=root / "profiles",
    )
