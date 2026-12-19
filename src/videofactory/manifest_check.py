"""`vf validate`: check manifests without touching a workspace (no state file, no outputs)."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from .manifest import ProjectManifest, resolve_step_chain, topo_sort_steps, validate_character_profile_rule
from .models import ModelRegistry, ModelValidationError


def check_manifest(path: Path, registry: ModelRegistry) -> tuple[ProjectManifest | None, list[str]]:
    """Return the parsed manifest (or None) and every problem found, not just the first."""
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        return None, [f"can't read YAML: {exc}"]
    if not isinstance(raw, dict):
        return None, ["the manifest must be a mapping with `name` and `steps`"]
    try:
        manifest = ProjectManifest.model_validate(raw)
    except ValidationError as exc:
        return None, [
            f"{'.'.join(str(p) for p in err.get('loc', ())) or '<root>'}: {err.get('msg')}" for err in exc.errors()
        ]

    problems: list[str] = []
    if not manifest.steps:
        problems.append("steps: the manifest has no steps")
    for check in (validate_character_profile_rule, lambda m: topo_sort_steps(m.steps)):
        try:
            check(manifest)
        except ValueError as exc:
            problems.append(str(exc))
    for step in manifest.steps:
        try:
            resolve_step_chain(step, registry, routing_mode=manifest.effective_routing_mode)
        except ModelValidationError as exc:
            msg = str(exc)
            problems.append(msg if f"'{step.name}'" in msg else f"step '{step.name}': {msg}")
    return manifest, problems
