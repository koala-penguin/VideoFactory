"""`vf validate`: check manifests without touching a workspace (no state file, no outputs)."""

from __future__ import annotations

import difflib
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from .manifest import (
    ProjectManifest,
    resolve_step_chain,
    topo_sort_steps,
    validate_character_profile_rule,
)
from .models import ModelRegistry, ModelValidationError
from .providers.local_media import (
    synthetic_image_kwargs,
    synthetic_image_problems,
    synthetic_video_kwargs,
    synthetic_video_problems,
)
from .subtitle_params import subtitle_param_problems

# Params that VideoFactory's built-in local steps read (see Orchestrator._run_local_step and
# _run_subtitle_step); any other key is most likely a typo that would be ignored at run time.
COMMON_PARAMS = frozenset({"has_character", "estimated_credits", "max_credits", "poll_timeout_s"})
LOCAL_STEP_PARAMS: dict[str, frozenset[str]] = {
    "video.assemble": frozenset({"music_volume", "width", "height", "fps"}),
    "video.synthetic": frozenset({"pattern", "duration", "width", "height", "fps", "tone_hz", "color"}),
    "image.synthetic": frozenset({"width", "height", "color_a", "color_b", "direction"}),
    "video.subtitle": frozenset({
        "script", "script_top", "sheet_column", "sheet_column_top", "start", "title_duration", "cps",
        "min_duration", "max_duration", "gap", "max_width", "max_lines", "rewrap", "fix", "lint", "mode",
        "lang", "lang_top", "font", "font_size", "crf", "preset",
    }),
}


def unknown_params(step_type: str, params: dict[str, object]) -> list[str]:
    """For a built-in local step, one message per param it doesn't read, with the closest known name."""
    known = LOCAL_STEP_PARAMS.get(step_type)
    if known is None:
        return []
    out = []
    for key in params:
        if key in known or key in COMMON_PARAMS:
            continue
        close = difflib.get_close_matches(str(key), sorted(known | COMMON_PARAMS), n=1, cutoff=0.6)
        hint = f" (did you mean {close[0]!r}?)" if close else f" (known: {', '.join(sorted(known))})"
        out.append(f"unknown param {key!r} for {step_type}{hint}")
    return out


def local_value_problems(step_type: str, params: dict[str, Any], inputs: dict[str, Any]) -> list[str]:
    """Bad param values of a built-in local step, with the messages the step itself would give."""
    if step_type == "video.subtitle":
        return subtitle_param_problems(params, inputs)
    if step_type == "video.synthetic":
        return synthetic_video_problems(**synthetic_video_kwargs(params))
    if step_type == "image.synthetic":
        return synthetic_image_problems(**synthetic_image_kwargs(params))
    return []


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
        if step.backend in ("auto", "local") and (step.model is None or step.model.startswith("local:")):
            problems += [f"step '{step.name}': {msg}" for msg in unknown_params(step.type, step.params)]
            problems += [f"step '{step.name}': {msg}" for msg in local_value_problems(step.type, step.params, step.inputs)]
        try:
            resolve_step_chain(step, registry, routing_mode=manifest.effective_routing_mode)
        except ModelValidationError as exc:
            msg = str(exc)
            problems.append(msg if f"'{step.name}'" in msg else f"step '{step.name}': {msg}")
    return manifest, problems
