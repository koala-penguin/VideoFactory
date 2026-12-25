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

A plugin can also put its models in the router by giving the factory a ``vf_models`` attribute
with ``models.yaml``-style entries (ids must start with ``<backend>:``)::

    create_provider.vf_models = {
        "kling_web:kling-2": {
            "task_types": ["video.generate"],
            "cost_tier": "TIER_1_WEB_FREE_QUOTA",
            "cost_class": "free",
            "max_duration_s": 10,
        },
    }

Plugin models are routed after the built-in ones, and can never replace a built-in model id.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from typing import Any

from .models import ModelRegistry, ModelSpec, ModelValidationError, model_spec_from_config
from .providers.base import ErrorClass, Provider, ProviderError

ENTRY_POINT_GROUP = "videofactory.providers"
DISABLE_ENV = "VF_DISABLE_PLUGINS"
BUILTIN_BACKENDS = frozenset({"comfyui", "flow", "chatgpt_web", "gemini_web", "muse_web", "notebooklm", "local"})
REQUIRED_METHODS = ("preflight", "submit", "reconcile", "poll", "download")
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
MODELS_ATTR = "vf_models"
MAX_PLUGIN_MODELS = 50
COST_TIERS = frozenset({"TIER_0_LOCAL_FREE", "TIER_1_WEB_FREE_QUOTA", "TIER_2_SUBSCRIPTION_CREDITS"})
COST_CLASSES = frozenset({"free", "metered"})
_MODEL_KEYS = frozenset(
    {
        "backend", "task_types", "cost_tier", "cost_class", "cli_model", "tool_mode",
        "upscale_model", "max_duration_s", "max_refs", "retires_on", "replacement", "notes",
    }
)
_STR_KEYS = ("cli_model", "tool_mode", "upscale_model", "retires_on", "replacement", "notes")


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
    models: tuple[ModelSpec, ...] = ()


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
        try:
            models = plugin_model_specs(name, getattr(factory, MODELS_ATTR, None))
        except ValueError as exc:
            found.problems.append(PluginProblem(name, src, f"bad {MODELS_ATTR}: {exc}"))
            continue
        found.plugins[name] = ProviderPlugin(name=name, factory=factory, source=src, models=models)
    return found


def plugin_model_specs(backend: str, raw: Any) -> tuple[ModelSpec, ...]:
    """Validate a plugin's ``vf_models`` declaration; raises ValueError with a short reason."""
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        raise ValueError("must be a dict of model id -> settings")
    if len(raw) > MAX_PLUGIN_MODELS:
        raise ValueError(f"at most {MAX_PLUGIN_MODELS} models per plugin")
    specs: list[ModelSpec] = []
    for model_id, cfg in raw.items():
        if not isinstance(model_id, str) or not model_id.startswith(f"{backend}:") or model_id == f"{backend}:":
            raise ValueError(f"model id {model_id!r} must start with '{backend}:'")
        if not isinstance(cfg, dict):
            raise ValueError(f"{model_id}: settings must be a dict")
        unknown = sorted(set(cfg) - _MODEL_KEYS, key=str)
        if unknown:
            raise ValueError(f"{model_id}: unknown key(s) {', '.join(map(str, unknown))}")
        if cfg.get("backend", backend) != backend:
            raise ValueError(f"{model_id}: backend must be '{backend}'")
        task_types = cfg.get("task_types")
        if (
            not isinstance(task_types, list | tuple)
            or not task_types
            or not all(isinstance(t, str) and t.strip() for t in task_types)
        ):
            raise ValueError(f"{model_id}: task_types must be a non-empty list of strings")
        if cfg.get("cost_tier") not in COST_TIERS:
            raise ValueError(f"{model_id}: cost_tier must be one of {', '.join(sorted(COST_TIERS))}")
        if cfg.get("cost_class") not in COST_CLASSES:
            raise ValueError(f"{model_id}: cost_class must be 'free' or 'metered'")
        for key in ("max_duration_s", "max_refs"):
            val = cfg.get(key)
            if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val <= 0):
                raise ValueError(f"{model_id}: {key} must be a positive integer")
        for key in _STR_KEYS:
            if cfg.get(key) is not None and not isinstance(cfg[key], str):
                raise ValueError(f"{model_id}: {key} must be a string")
        specs.append(model_spec_from_config(model_id, {**cfg, "backend": backend, "task_types": list(task_types)}))
    return tuple(specs)


def register_plugin_models(registry: ModelRegistry, discovery: PluginDiscovery) -> PluginDiscovery:
    """Add each plugin's models to ``registry``; a plugin whose models clash is dropped and reported."""
    for name in sorted(discovery.plugins):
        plugin = discovery.plugins[name]
        if not plugin.models:
            continue
        try:
            registry.register_models(list(plugin.models))
        except ModelValidationError as exc:
            discovery.problems.append(PluginProblem(name, plugin.source, str(exc)))
            del discovery.plugins[name]
    return discovery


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
