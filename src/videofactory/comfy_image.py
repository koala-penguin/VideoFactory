"""Shared 0-credit local ComfyUI image/character-sheet helper used by MCP and CLI."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Callable

from .manifest import DailyBudgetConfig, ProjectManifest, StepManifest
from .orchestrator import Orchestrator
from .state import StateStore

COMFY_IMAGE_ASPECTS: tuple[str, ...] = ("16:9", "9:16", "1:1", "4:3", "3:4")


def run_comfy_image(
    root: Path,
    *,
    prompt: str,
    model: str = "comfyui:qwen-image-2.1",
    aspect: str = "16:9",
    reference_images: list[str] | None = None,
    out_file: str | None = None,
    character_profile: bool = False,
    allow_fallback: bool = False,
    width: int | None = None,
    height: int | None = None,
    seed: int = 0,
    orchestrator_builder: Callable[[Path, StateStore], Orchestrator] | None = None,
) -> dict[str, Any]:
    """Generate a 0-credit local ComfyUI image or 4-panel character sheet via Orchestrator."""
    if aspect not in COMFY_IMAGE_ASPECTS:
        raise ValueError(
            f"Unsupported aspect ratio '{aspect}'. Supported: {', '.join(COMFY_IMAGE_ASPECTS)}"
        )

    if orchestrator_builder is None:
        from .mcp_server import build_orchestrator as _default_builder

        builder = _default_builder
    else:
        builder = orchestrator_builder

    with StateStore(root / "state.sqlite") as state:
        orch = builder(root, state)
        spec = orch.registry.resolve(model)
        if spec.backend != "comfyui" or spec.cost_class != "free":
            raise ValueError(
                f"vf_comfy_image only supports 0-credit ComfyUI image models; got '{model}' ({spec.id})."
            )
        stype = "character.profile" if character_profile else "image.generate"
        if stype not in spec.task_types:
            raise ValueError(
                f"Model '{spec.id}' does not support '{stype}' (supports: {spec.task_types})."
            )
        step_name = "comfy_character_profile" if character_profile else "comfy_image"

        inputs: dict[str, Any] = {}
        if reference_images:
            max_refs = spec.max_refs or 16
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
                "VF_MCP_COMFY_IMAGE_DAILY_ATTEMPTS",
                os.environ.get("VF_MCP_DAILY_ATTEMPTS", "500"),
            )
        )
        daily_budgets: dict[str, DailyBudgetConfig] = {
            "comfyui": DailyBudgetConfig(max_attempts=daily_attempts, max_credits=0.0)
        }
        if allow_fallback:
            for fb in ("flow", "chatgpt_web", "gemini_web", "muse_web"):
                daily_budgets[fb] = DailyBudgetConfig(
                    max_attempts=daily_attempts, max_credits=0.0
                )

        params: dict[str, Any] = {"aspect": aspect}
        if width is not None:
            params["width"] = int(width)
        if height is not None:
            params["height"] = int(height)
        if seed:
            params["seed"] = int(seed)

        manifest = ProjectManifest(
            name="mcp_comfy_image",
            daily_budgets=daily_budgets,
            steps=[
                StepManifest(
                    name=step_name,
                    type=stype,
                    backend="comfyui",
                    model=spec.id,
                    prompt=prompt,
                    inputs=inputs,
                    params=params,
                    cost_class="free",
                    allow_fallback=allow_fallback,
                )
            ],
        )
        outputs = orch.run(manifest)
        files = outputs.get(step_name, [])
        payload: dict[str, Any] = {
            "files": [str(p) for p in files],
            "model": spec.id,
            "aspect": aspect,
            "credits_spent": 0,
        }
        if out_file and files:
            from PIL import Image

            src_path = files[0]
            dest = Path(out_file)
            dest.parent.mkdir(parents=True, exist_ok=True)
            ext_map = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}
            target_fmt = ext_map.get(dest.suffix.lower())
            if target_fmt and dest.suffix.lower() != src_path.suffix.lower():
                with Image.open(src_path) as im:
                    out_img = im.convert("RGB") if target_fmt == "JPEG" else im
                    out_img.save(dest, format=target_fmt)
            else:
                shutil.copy2(src_path, dest)
            payload["out_file"] = str(dest)
        return payload
