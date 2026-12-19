"""Pydantic project.yaml manifest parser and DAG dependency planner."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator

from .models import ModelRegistry, ModelSpec, ModelValidationError

STEP_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class StepManifest(BaseModel):
    name: str
    type: str
    backend: str = "auto"
    model: str | None = None
    complexity: str | None = None
    allow_fallback: bool | None = None
    has_character: bool = False
    prompt: str = ""
    inputs: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    cost_class: str | None = None
    max_paid_attempts: int = 2
    allow_retiring: bool = False

    @field_validator("name")
    @classmethod
    def validate_safe_name(cls, v: str) -> str:
        if ".." in v or not STEP_NAME_PATTERN.match(v):
            raise ValueError(
                f"Invalid step name '{v}': must match ^[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}$ without '..'"
            )
        return v


class DailyBudgetConfig(BaseModel):
    max_attempts: int = 20
    max_credits: float = 100.0


class ProjectManifest(BaseModel):
    name: str
    account: str = "default"
    routing_mode: Literal["cloud_first", "local_first"] | None = None
    frugal_mode: bool | None = None
    daily_budgets: dict[str, DailyBudgetConfig] = Field(default_factory=dict)
    steps: list[StepManifest]

    @field_validator("name", "account")
    @classmethod
    def validate_safe_identifier(cls, v: str) -> str:
        if ".." in v or not STEP_NAME_PATTERN.match(v):
            raise ValueError(
                f"Invalid identifier '{v}': must match ^[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}$ without '..'"
            )
        return v

    @property
    def effective_routing_mode(self) -> str:
        if self.routing_mode is not None:
            return self.routing_mode
        if self.frugal_mode is True:
            return "local_first"
        return "cloud_first"


_TURNAROUND_HINT_RE = re.compile(
    r"turnaround|character\s+sheet|model\s+sheet|front.*side.*back", re.I
)
_FICTIONAL_HINT_RE = re.compile(
    r"\bfictional\b|not\s+(?:depicting\s+)?(?:any\s+|a\s+)?real\s+person|imaginary\s+character",
    re.I,
)
_FICTIONAL_PREFIX = (
    "Original fictional AI-generated character (completely fictional, not depicting any real person, "
    "celebrity, or public figure). "
)


def build_character_video_prompt(prompt: str) -> str:
    """Ensure a moving-character video prompt explicitly declares a fictional character."""
    stripped = prompt.strip()
    if not stripped or _FICTIONAL_HINT_RE.search(stripped):
        return prompt
    return f"{_FICTIONAL_PREFIX}{stripped}"


def build_character_profile_prompt(subject_prompt: str) -> str:
    """Wrap a short human/animal description into a fictional 4-panel studio turnaround prompt."""
    clean = " ".join(subject_prompt.split()).strip()
    if not clean:
        return subject_prompt
    if _TURNAROUND_HINT_RE.search(clean):
        if _FICTIONAL_HINT_RE.search(clean):
            return subject_prompt
        return f"{_FICTIONAL_PREFIX}{subject_prompt.strip()}"
    return (
        "Original fictional AI-generated character design (completely fictional, not depicting "
        "any real person, celebrity, or public figure). "
        "Character model turnaround reference sheet on a clean solid pure white (#FFFFFF) "
        "studio background, 16:9 horizontal 4-panel layout arranged side-by-side: "
        "[Left panel] high-detail front close-up portrait showing eyes, facial structure, "
        "hair/fur texture, ears, and accessories; "
        "[Center-left panel] full-body front standing view in neutral upright pose; "
        "[Center-right panel] full-body 90-degree side profile view showing exact silhouette "
        "and proportions; "
        "[Right panel] full-body back view showing rear hair/fur/tail and back costume details. "
        "Strict character consistency across all four panels, even soft studio lighting, "
        "sharp crisp details, no text labels, no watermarks. "
        f"Character/subject: {clean}"
    )


def validate_character_profile_rule(manifest: ProjectManifest) -> None:
    """Enforce Profile-Sheet-First: character video steps must reference a character profile sheet."""
    by_name = {s.name: s for s in manifest.steps}

    def _raw_ref_values(step: StepManifest) -> list[str]:
        vals: list[str] = []
        img = step.inputs.get("image")
        if isinstance(img, str) and img.strip():
            vals.append(img.strip())
        refs = step.inputs.get("refs")
        if isinstance(refs, list):
            for item in refs:
                if isinstance(item, str) and item.strip():
                    vals.append(item.strip())
        elif isinstance(refs, str) and refs.strip():
            vals.append(refs.strip())
        return vals

    def _has_profile_grounding(step_name: str, seen: set[str]) -> bool:
        if step_name in seen or step_name not in by_name:
            return False
        seen.add(step_name)
        s = by_name[step_name]
        if s.type == "character.profile":
            return True
        if s.type not in ("image.generate", "image.edit", "image.upscale"):
            return False
        for ref_val in _raw_ref_values(s):
            if ref_val.startswith("step:"):
                dep = ref_val[5:].split(".", 1)[0]
                if _has_profile_grounding(dep, seen):
                    return True
            else:
                return True
        return False

    for step in manifest.steps:
        has_char = step.has_character or bool(step.params.get("has_character"))
        if not has_char or step.type not in ("video.generate", "video.hero"):
            continue
        ok = False
        for ref_val in _raw_ref_values(step):
            if ref_val.startswith("step:"):
                dep = ref_val[5:].split(".", 1)[0]
                if _has_profile_grounding(dep, set()):
                    ok = True
                    break
            else:
                ok = True
                break
        if not ok:
            raise ValueError(
                f"Step '{step.name}' ({step.type}) sets has_character=True but has no "
                "character profile sheet reference in inputs.refs or inputs.image. "
                "Create a 'character.profile' step first and reference it via inputs.refs "
                "(or via an upstream keyframe derived from it)."
            )


def load_manifest(path: Path) -> ProjectManifest:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    manifest = ProjectManifest.model_validate(raw)
    validate_character_profile_rule(manifest)
    return manifest


def extract_step_dependencies(step: StepManifest) -> list[str]:
    deps: list[str] = []

    def _walk(val: Any) -> None:
        if isinstance(val, str) and val.startswith("step:"):
            deps.append(val[5:].split(".", 1)[0])
        elif isinstance(val, list):
            for item in val:
                _walk(item)
        elif isinstance(val, dict):
            for item in val.values():
                _walk(item)

    _walk(step.inputs)
    return list(dict.fromkeys(deps))


def topo_sort_steps(steps: list[StepManifest]) -> list[StepManifest]:
    by_name = {s.name: s for s in steps}
    if len(by_name) != len(steps):
        raise ValueError("Duplicate step names found in project manifest.")
    indeg: dict[str, int] = {s.name: 0 for s in steps}
    adj: dict[str, list[str]] = {s.name: [] for s in steps}
    for s in steps:
        for dep in extract_step_dependencies(s):
            if dep not in by_name:
                raise ValueError(f"Step '{s.name}' depends on unknown step '{dep}'")
            adj[dep].append(s.name)
            indeg[s.name] += 1

    queue = [s.name for s in steps if indeg[s.name] == 0]
    ordered: list[StepManifest] = []
    while queue:
        cur = queue.pop(0)
        ordered.append(by_name[cur])
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)
    if len(ordered) != len(steps):
        raise ValueError("Cycle detected in project manifest step dependencies.")
    return ordered


def resolve_step_chain(
    step: StepManifest,
    registry: ModelRegistry,
    *,
    routing_mode: str = "cloud_first",
    frugal_mode: bool | None = None,
    available_backends: set[str] | None = None,
) -> list[ModelSpec]:
    registry.check_task_type(step.type, step_name=step.name)
    if step.model:
        spec = registry.validate(step.model, allow_retiring=step.allow_retiring)
        if step.backend not in ("auto", spec.backend):
            raise ModelValidationError(
                f"Step '{step.name}' backend '{step.backend}' mismatches model '{spec.id}' backend '{spec.backend}'"
            )
        if step.type not in spec.task_types:
            raise ModelValidationError(
                f"Model '{spec.id}' does not support step type '{step.type}' (supports: {spec.task_types})"
            )
    return registry.route_chain(
        step.type,
        routing_mode=routing_mode,
        frugal_mode=frugal_mode,
        complexity=step.complexity,
        pinned_model=step.model,
        preferred_backend=step.backend,
        available_backends=available_backends,
        allow_retiring=step.allow_retiring,
        allow_fallback=step.allow_fallback,
    )


def resolve_step_model(
    step: StepManifest,
    registry: ModelRegistry,
    *,
    routing_mode: str = "cloud_first",
    frugal_mode: bool | None = None,
    available_backends: set[str] | None = None,
) -> ModelSpec:
    return resolve_step_chain(
        step,
        registry,
        routing_mode=routing_mode,
        frugal_mode=frugal_mode,
        available_backends=available_backends,
    )[0]
