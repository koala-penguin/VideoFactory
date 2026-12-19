"""Model, routing, and Cloud-First fallback registry for VideoFactory."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

CONFIG_PATH = Path(__file__).parent / "config" / "models.yaml"


class ModelValidationError(ValueError):
    """Raised when a requested model is unknown or retired."""


class RetiringModelError(ModelValidationError):
    """Raised when a manifest selects a retiring model without explicit override."""


@dataclass(frozen=True)
class ModelSpec:
    id: str
    backend: str
    task_types: tuple[str, ...]
    cost_tier: str
    cost_class: str
    cli_model: str | None = None
    tool_mode: str | None = None
    upscale_model: str | None = None
    max_duration_s: int | None = None
    max_refs: int | None = None
    retires_on: str | None = None
    replacement: str | None = None
    notes: str = ""

    @property
    def is_retiring(self) -> bool:
        return bool(self.retires_on)


def _parse_routing_table(section: dict[str, Any] | None) -> dict[str, dict[str, list[str]]]:
    parsed: dict[str, dict[str, list[str]]] = {}
    for task_type, val in (section or {}).items():
        if isinstance(val, list):
            parsed[task_type] = {"default": list(val)}
        elif isinstance(val, dict):
            parsed[task_type] = {k: list(v) for k, v in val.items()}
    return parsed


def model_spec_from_config(model_id: str, cfg: dict[str, Any]) -> ModelSpec:
    """Build a :class:`ModelSpec` from one ``models.yaml``-style entry."""
    return ModelSpec(
        id=model_id,
        backend=cfg["backend"],
        task_types=tuple(cfg.get("task_types", [])),
        cost_tier=cfg["cost_tier"],
        cost_class=cfg.get("cost_class", "free"),
        cli_model=cfg.get("cli_model"),
        tool_mode=cfg.get("tool_mode"),
        upscale_model=cfg.get("upscale_model"),
        max_duration_s=cfg.get("max_duration_s"),
        max_refs=cfg.get("max_refs"),
        retires_on=cfg.get("retires_on"),
        replacement=cfg.get("replacement"),
        notes=cfg.get("notes", ""),
    )


class ModelRegistry:
    """Loads models.yaml and provides Cloud-First / Local-First fallback routing."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or CONFIG_PATH
        raw: dict[str, Any] = yaml.safe_load(self.path.read_text(encoding="utf-8"))
        self.default_mode: str = (raw.get("routing_defaults") or {}).get("mode", "cloud_first")
        self.models: dict[str, ModelSpec] = {}
        self.aliases: dict[str, str] = {}
        for model_id, cfg in (raw.get("models") or {}).items():
            self._add(model_spec_from_config(model_id, cfg))

        self.cloud_first_routing = _parse_routing_table(raw.get("cloud_first_routing"))
        local_raw = raw.get("local_first_routing") or raw.get("frugal_routing")
        self.local_first_routing = _parse_routing_table(local_raw)
        # Keep attribute alias for backward compatibility.
        self.frugal_routing = {
            k: list(v.get("default", [])) for k, v in self.local_first_routing.items()
        }

    def _add(self, spec: ModelSpec) -> None:
        self.models[spec.id] = spec
        if spec.cli_model:
            self.aliases[spec.cli_model] = spec.id
            self.aliases[f"{spec.backend}:{spec.cli_model}"] = spec.id

    def register_models(self, specs: list[ModelSpec]) -> None:
        """Add extra models (e.g. from provider plugins) after the built-in ones.

        All-or-nothing: if any id or ``cli_model`` alias is already taken (or repeated within
        ``specs``), nothing is added and :class:`ModelValidationError` is raised. Registered
        models are not in the routing tables, so ``route_chain`` lists them after the built-ins.
        """
        taken = set(self.models) | set(self.aliases)
        new_names: set[str] = set()
        for spec in specs:
            names = {spec.id}
            if spec.cli_model:
                names |= {spec.cli_model, f"{spec.backend}:{spec.cli_model}"}
            clash = sorted(names & (taken | new_names))
            if clash:
                raise ModelValidationError(f"Model '{spec.id}' clashes with existing model name(s): {', '.join(clash)}")
            new_names |= names
        for spec in specs:
            self._add(spec)

    def task_types(self) -> set[str]:
        """Every step type that at least one registered model supports."""
        return {t for spec in self.models.values() for t in spec.task_types}

    def check_task_type(self, task_type: str, *, step_name: str | None = None) -> None:
        """Raise a clear error, with the closest known type, when no model supports ``task_type``."""
        known = self.task_types()
        if task_type in known:
            return
        import difflib

        where = f" in step '{step_name}'" if step_name else ""
        close = difflib.get_close_matches(task_type, sorted(known), n=1, cutoff=0.6)
        hint = f" Did you mean '{close[0]}'?" if close else f" Known types: {', '.join(sorted(known))}."
        raise ModelValidationError(f"Unknown step type '{task_type}'{where}.{hint}")

    def resolve(self, model_ref: str) -> ModelSpec:
        ref_lower = model_ref.lower()
        if "edge-tts" in ref_lower or "edge_tts" in ref_lower:
            raise ModelValidationError(
                f"Model '{model_ref}' is permanently banned in VideoFactory (edge-tts is forbidden). "
                "Embed speech, dialogue, and soundscape directly in video AI prompts "
                "(flow:omni-1.2, flow:veo-lite, gemini_web:video, comfyui:ltx-2.5, comfyui:minimax-h3), "
                "or use local ComfyUI neural voice models (comfyui:vibevoice, comfyui:soulx-podcast)."
            )
        if model_ref in self.models:
            return self.models[model_ref]
        if model_ref in self.aliases:
            return self.models[self.aliases[model_ref]]
        raise ModelValidationError(f"Unknown model '{model_ref}' in {self.path}")

    def validate(self, model_ref: str, *, allow_retiring: bool = False) -> ModelSpec:
        spec = self.resolve(model_ref)
        if spec.is_retiring and not allow_retiring:
            hint = f" Use '{spec.replacement}' instead." if spec.replacement else ""
            raise RetiringModelError(
                f"Model '{spec.id}' retires on {spec.retires_on} and is blocked by default.{hint}"
            )
        return spec

    def _table_candidates(
        self, task_type: str, *, routing_mode: str, complexity: str | None
    ) -> list[str]:
        table = (
            self.local_first_routing
            if routing_mode == "local_first"
            else self.cloud_first_routing
        )
        task_map = table.get(task_type) or self.cloud_first_routing.get(task_type) or {}
        if complexity and complexity in task_map:
            return list(task_map[complexity])
        if "default" in task_map:
            return list(task_map["default"])
        return [
            m.id
            for m in self.models.values()
            if task_type in m.task_types and not m.is_retiring
        ]

    def route_chain(
        self,
        task_type: str,
        *,
        routing_mode: str | None = None,
        frugal_mode: bool | None = None,
        complexity: str | None = None,
        pinned_model: str | None = None,
        preferred_backend: str | None = None,
        available_backends: set[str] | None = None,
        allow_retiring: bool = False,
        allow_fallback: bool | None = None,
        allow_metered: bool = True,
    ) -> list[ModelSpec]:
        """Return ordered candidate ModelSpecs supporting Cloud-First routing and fallback."""
        if routing_mode is None:
            mode = "local_first" if frugal_mode is True else self.default_mode
        else:
            mode = routing_mode

        base_ids = self._table_candidates(task_type, routing_mode=mode, complexity=complexity)

        def _eligible(spec: ModelSpec) -> bool:
            if spec.is_retiring and not allow_retiring:
                return False
            if not allow_metered and spec.cost_class == "metered":
                return False
            if available_backends is not None and spec.backend not in available_backends:
                return False
            return True

        if pinned_model:
            pinned = self.validate(pinned_model, allow_retiring=allow_retiring)
            chain: list[ModelSpec] = [pinned]
            if allow_fallback is True:
                seen = {pinned.id}
                for mid in base_ids:
                    if mid in seen:
                        continue
                    cand = self.models[mid]
                    if _eligible(cand):
                        chain.append(cand)
                        seen.add(cand.id)
            return chain

        candidates = [self.models[mid] for mid in base_ids if mid in self.models]
        # Append any other eligible models supporting task_type that weren't listed explicitly.
        seen_ids = {c.id for c in candidates}
        for spec in self.models.values():
            if spec.id not in seen_ids and task_type in spec.task_types:
                candidates.append(spec)
                seen_ids.add(spec.id)

        filtered = [c for c in candidates if _eligible(c)]
        if preferred_backend and preferred_backend != "auto":
            preferred = [c for c in filtered if c.backend == preferred_backend]
            others = [c for c in filtered if c.backend != preferred_backend]
            if allow_fallback is True:
                result = preferred + others
            else:
                result = preferred
        else:
            if allow_fallback is False:
                result = filtered[:1]
            else:
                result = filtered

        if not result:
            raise ModelValidationError(
                f"No active model found for task_type='{task_type}' (backend={preferred_backend}, mode={mode})"
            )
        return result

    def route(
        self,
        task_type: str,
        *,
        preferred_backend: str | None = None,
        available_backends: set[str] | None = None,
        routing_mode: str | None = None,
        frugal_mode: bool | None = None,
        complexity: str | None = None,
    ) -> ModelSpec:
        return self.route_chain(
            task_type,
            routing_mode=routing_mode,
            frugal_mode=frugal_mode,
            complexity=complexity,
            preferred_backend=preferred_backend,
            available_backends=available_backends,
        )[0]
