"""Shared 0-credit Google Flow image generation helper used by MCP, CLI, and ComfyUI."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Callable

from .manifest import DailyBudgetConfig, ProjectManifest, StepManifest
from .models import ModelSpec
from .orchestrator import Orchestrator
from .providers.base import ErrorClass, ProviderError
from .providers.flow import sibling_flow_image_models
from .state import StateStore

FLOW_IMAGE_ASPECTS: tuple[str, ...] = ("16:9", "9:16", "1:1", "4:3", "3:4")


def run_flow_image(
    root: Path,
    *,
    prompt: str,
    model: str = "flow:nano2",
    aspect: str = "16:9",
    reference_images: list[str] | None = None,
    out_file: str | None = None,
    character_profile: bool = False,
    allow_fallback: bool = False,
    allow_model_fallback: bool = False,
    account: str = "default",
    seed: int = 0,
    project: str | None = None,
    orchestrator_builder: Callable[[Path, StateStore], Orchestrator] | None = None,
) -> dict[str, Any]:
    """Generate a 0-credit Google Flow image (or 4-panel character sheet) via Orchestrator."""
    if aspect not in FLOW_IMAGE_ASPECTS:
        raise ValueError(
            f"Unsupported aspect ratio '{aspect}'. Supported: {', '.join(FLOW_IMAGE_ASPECTS)}"
        )

    if orchestrator_builder is None:
        from .mcp_server import build_orchestrator as _default_builder

        builder = _default_builder
    else:
        builder = orchestrator_builder

    with StateStore(root / "state.sqlite") as state:
        orch = builder(root, state)
        spec = orch.registry.resolve(model)
        if (
            spec.backend != "flow"
            or spec.cost_class != "free"
            or "image.generate" not in spec.task_types
        ):
            raise ValueError(
                f"vf_flow_image only supports 0-credit Flow image models "
                f"(flow:nano3, flow:nano2, flow:nano2-lite, flow:nano-pro); got '{model}' ({spec.id})."
            )
        stype = "character.profile" if character_profile else "image.generate"
        if stype not in spec.task_types:
            raise ValueError(
                f"Model '{spec.id}' does not support '{stype}' (supports: {spec.task_types})."
            )
        step_name = "flow_character_profile" if character_profile else "flow_image"

        inputs: dict[str, Any] = {}
        if reference_images:
            max_refs = spec.max_refs or 10
            if len(reference_images) > max_refs:
                raise ValueError(
                    f"Model '{spec.id}' supports at most {max_refs} reference images; "
                    f"got {len(reference_images)}."
                )
            resolved_refs: list[str] = []
            for raw_ref in reference_images:
                ref_path = Path(raw_ref)
                if not ref_path.is_file():
                    raise FileNotFoundError(f"Reference image not found: {raw_ref}")
                resolved_refs.append(str(ref_path.resolve()))
            inputs["refs"] = resolved_refs

        daily_attempts = int(
            os.environ.get(
                "VF_MCP_FLOW_IMAGE_DAILY_ATTEMPTS",
                os.environ.get("VF_MCP_DAILY_ATTEMPTS", "200"),
            )
        )
        daily_budgets: dict[str, DailyBudgetConfig] = {
            "flow": DailyBudgetConfig(max_attempts=daily_attempts, max_credits=0.0)
        }
        if allow_fallback:
            for fb in ("chatgpt_web", "gemini_web", "muse_web", "comfyui"):
                daily_budgets[fb] = DailyBudgetConfig(
                    max_attempts=daily_attempts, max_credits=0.0
                )

        params: dict[str, Any] = {"aspect": aspect}
        if seed:
            params["seed"] = int(seed)
        resolved_project = (project or "").strip() or os.environ.get("VF_FLOW_PROJECT", "").strip()
        if resolved_project:
            params["project"] = resolved_project

        candidate_specs: list[ModelSpec] = [spec]
        if allow_model_fallback:
            ref_count = len(reference_images or ())
            for alt_id in sibling_flow_image_models(spec.id):
                try:
                    alt = orch.registry.resolve(alt_id)
                except Exception:
                    continue
                if (
                    alt.backend != "flow"
                    or alt.cost_class != "free"
                    or alt.is_retiring
                    or stype not in alt.task_types
                ):
                    continue
                if ref_count and alt.max_refs is not None and ref_count > alt.max_refs:
                    continue
                candidate_specs.append(alt)

        chosen_spec = spec
        fallback_errors: list[str] = []
        outputs: dict[str, list[Path]] = {}
        for idx, cand_spec in enumerate(candidate_specs):
            manifest = ProjectManifest(
                name="mcp_flow_image",
                account=account,
                daily_budgets=daily_budgets,
                steps=[
                    StepManifest(
                        name=step_name,
                        type=stype,
                        backend="flow",
                        model=cand_spec.id,
                        prompt=prompt,
                        inputs=inputs,
                        params=params,
                        cost_class="free",
                        allow_fallback=allow_fallback,
                    )
                ],
            )
            try:
                outputs = orch.run(manifest)
                chosen_spec = cand_spec
                break
            except ProviderError as exc:
                if (
                    allow_model_fallback
                    and exc.error_class == ErrorClass.QUOTA
                    and exc.charged == "no"
                    and idx + 1 < len(candidate_specs)
                ):
                    fallback_errors.append(f"{cand_spec.id}: {exc}")
                    continue
                if fallback_errors:
                    tried = ", ".join([*(c.id for c in candidate_specs[: idx + 1])])
                    raise ProviderError(
                        f"{exc} (tried Flow pools: {tried})",
                        error_class=exc.error_class,
                        charged=exc.charged,
                    ) from exc
                raise

        files = outputs.get(step_name, [])
        payload: dict[str, Any] = {
            "files": [str(p) for p in files],
            "model": chosen_spec.id,
            "aspect": aspect,
            "credits_spent": 0,
        }
        if chosen_spec.id != spec.id:
            payload["requested_model"] = spec.id
            payload["fallback_from"] = spec.id
            if fallback_errors:
                payload["fallback_reason"] = fallback_errors[0]
        if out_file and files:
            dest = Path(out_file)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(files[0], dest)
            payload["out_file"] = str(dest)
        return payload
