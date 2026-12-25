"""Local ComfyUI HTTP provider (http://127.0.0.1:8188) — Tier 0 free local execution."""

from __future__ import annotations

import copy
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

import httpx

from ..models import ModelRegistry
from .base import AccountStatus, ErrorClass, JobStatus, ProviderError, RemoteRef, StepSpec

WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / "workflows"
PLACEHOLDER_RE = re.compile(r"\{\{([A-Za-z0-9_]+)\}\}")

QWEN21_DEFAULT_UNET = "qwen_image_2.1_turbo_int8_convrot.safetensors"
QWEN21_DEFAULT_CLIP = "qwen3vl_8b_int8_convrot.safetensors"
QWEN21_DEFAULT_VAE = "qwen_image_2.1_vae_bf16.safetensors"
QWEN21_ASPECT_SIZES: dict[str, tuple[int, int]] = {
    "16:9": (2752, 1536),
    "9:16": (1536, 2752),
    "1:1": (2048, 2048),
    "4:3": (2304, 1728),
    "3:4": (1728, 2304),
}
_OUTPUT_SAVE_NODE_TYPES: frozenset[str] = frozenset(
    {"SaveImage", "SaveAnimatedWEBP", "SaveAnimatedPNG", "VHS_VideoCombine", "SaveVideo"}
)


def _collect_input_refs(inputs: dict[str, Any]) -> list[Path]:
    """Gather deduplicated reference image Paths from step.inputs in stable order."""
    raw: list[Any] = []
    for key in ("image", "seed_image"):
        if inputs.get(key):
            raw.append(inputs[key])
    for key in ("refs", "references"):
        extra = inputs.get(key)
        if isinstance(extra, list):
            raw.extend(extra)
    seen: set[str] = set()
    out: list[Path] = []
    for item in raw:
        if not item:
            continue
        p = Path(str(item)).resolve()
        key = str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _workflow_uses_temp_preview(workflow: dict[str, Any]) -> bool:
    """Return True when a ComfyUI workflow only emits PreviewImage outputs (no Save* node)."""
    node_types = {
        str(node.get("class_type") or "")
        for node in workflow.values()
        if isinstance(node, dict)
    }
    return "PreviewImage" in node_types and not (node_types & _OUTPUT_SAVE_NODE_TYPES)


def _substitute_placeholders(obj: Any, values: dict[str, Any]) -> Any:
    if isinstance(obj, dict):
        return {k: _substitute_placeholders(v, values) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_substitute_placeholders(v, values) for v in obj]
    if isinstance(obj, str):
        exact = PLACEHOLDER_RE.fullmatch(obj)
        if exact:
            key = exact.group(1)
            if key not in values or values[key] is None:
                raise ProviderError(
                    f"Missing ComfyUI workflow placeholder value for '{{{{{key}}}}}'",
                    error_class=ErrorClass.PRE_SUBMIT,
                )
            return values[key]

        def _repl(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in values or values[key] is None:
                raise ProviderError(
                    f"Missing ComfyUI workflow placeholder value for '{{{{{key}}}}}'",
                    error_class=ErrorClass.PRE_SUBMIT,
                )
            return str(values[key])

        return PLACEHOLDER_RE.sub(_repl, obj)
    return obj


class ComfyUIProvider:
    """Drives a local ComfyUI server via its standard REST API."""

    name = "comfyui"

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8188",
        timeout: float = 15.0,
        registry: ModelRegistry | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.registry = registry or ModelRegistry()
        self.client_id = f"vf-{uuid.uuid4().hex[:8]}"

    def _get(self, path: str, *, error_class: ErrorClass = ErrorClass.PRE_SUBMIT) -> Any:
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(f"{self.base_url}{path}")
                resp.raise_for_status()
                return resp.json()
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"ComfyUI request failed ({path}): {exc}",
                error_class=error_class,
                charged="no",
            ) from exc

    def system_stats(self) -> dict[str, Any]:
        return self._get("/system_stats")

    def list_model_folders(self) -> list[str]:
        return list(self._get("/models"))

    def list_models(self, folder: str) -> list[str]:
        return list(self._get(f"/models/{folder}"))

    def preflight(self) -> AccountStatus:
        try:
            stats = self.system_stats()
            sys_info = stats.get("system", {})
            devices = stats.get("devices", [])
            gpu = devices[0]["name"] if devices else "unknown"
            vram_gb = round(devices[0].get("vram_total", 0) / (1024**3), 1) if devices else 0.0
            folders = self.list_model_folders()
            return AccountStatus(
                backend=self.name,
                ready=True,
                detail=f"ComfyUI {sys_info.get('comfyui_version', '?')} online ({gpu}, {vram_gb} GB VRAM)",
                credits=None,
                extra={
                    "comfyui_version": sys_info.get("comfyui_version"),
                    "gpu": gpu,
                    "vram_gb": vram_gb,
                    "model_folders": folders,
                },
            )
        except Exception as exc:
            return AccountStatus(
                backend=self.name,
                ready=False,
                detail=f"ComfyUI unreachable at {self.base_url}: {exc}",
            )

    def upload_image(self, image_path: Path, *, image_type: str = "input") -> str:
        p = Path(image_path)
        if not p.is_file():
            raise ProviderError(f"Input image not found: {p}", error_class=ErrorClass.PRE_SUBMIT)
        data: dict[str, str] = {"overwrite": "true"}
        if image_type != "input":
            data["type"] = image_type
        try:
            with httpx.Client(timeout=30.0) as client, open(p, "rb") as fh:
                resp = client.post(
                    f"{self.base_url}/upload/image",
                    files={"image": (p.name, fh, "application/octet-stream")},
                    data=data,
                )
                resp.raise_for_status()
                payload = resp.json()
                sub = payload.get("subfolder", "")
                name = payload["name"]
                rel = f"{sub}/{name}" if sub else name
                return f"{rel} [{image_type}]" if image_type == "temp" else rel
        except Exception as exc:
            raise ProviderError(
                f"ComfyUI image upload failed: {exc}", error_class=ErrorClass.PRE_SUBMIT
            ) from exc

    def _build_workflow(self, step: StepSpec) -> dict[str, Any]:
        params = dict(step.params)
        built_in_qwen21 = False
        if "workflow" in params and isinstance(params["workflow"], dict):
            wf = copy.deepcopy(params["workflow"])
        elif "workflow_file" in params:
            wf_path = Path(params["workflow_file"])
            if not wf_path.is_absolute():
                cand = WORKFLOWS_DIR / wf_path
                if cand.is_file():
                    wf_path = cand
            try:
                wf = json.loads(wf_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ProviderError(
                    f"Invalid or missing ComfyUI workflow_file '{wf_path}': {exc}",
                    error_class=ErrorClass.PRE_SUBMIT,
                ) from exc
        elif step.step_type == "image.upscale":
            wf = json.loads((WORKFLOWS_DIR / "upscale_image.json").read_text(encoding="utf-8"))
        elif step.model_id == "comfyui:qwen-image-2.1" and step.step_type in (
            "character.profile",
            "image.generate",
            "image.edit",
        ):
            wf = json.loads((WORKFLOWS_DIR / "qwen21_turbo_ref_sheet.json").read_text(encoding="utf-8"))
            built_in_qwen21 = True
        else:
            raise ProviderError(
                "ComfyUI step requires params.workflow or params.workflow_file.",
                error_class=ErrorClass.PRE_SUBMIT,
            )

        default_upscale = "4x-UltraSharp.pth"
        try:
            mspec = self.registry.resolve(step.model_id)
            if mspec.upscale_model:
                default_upscale = mspec.upscale_model
        except Exception:
            pass

        if built_in_qwen21:
            default_w, default_h = QWEN21_ASPECT_SIZES.get(
                str(params.get("aspect") or "16:9"), (2752, 1536)
            )
            raw_seed = params.get("seed")
            seed_val = 424242 if raw_seed in (None, 0, "") else int(raw_seed)
            subs: dict[str, Any] = {
                "PROMPT": step.prompt,
                "NEGATIVE_PROMPT": params.get("negative_prompt", ""),
                "SEED": seed_val,
                "WIDTH": int(params.get("width") or default_w),
                "HEIGHT": int(params.get("height") or default_h),
                "REF_RESOLUTION": int(params.get("ref_resolution", 1024)),
                "UNET_MODEL": params.get("unet_model", QWEN21_DEFAULT_UNET),
                "CLIP_MODEL": params.get("clip_model", QWEN21_DEFAULT_CLIP),
                "VAE_MODEL": params.get("vae_model", QWEN21_DEFAULT_VAE),
            }
            built = _substitute_placeholders(wf, subs)
            refs = _collect_input_refs(step.inputs)[:16]
            for idx, ref_path in enumerate(refs, start=1):
                uploaded = self.upload_image(ref_path, image_type="temp")
                node_id = f"ref_{idx}"
                built[node_id] = {
                    "class_type": "LoadImage",
                    "inputs": {"image": uploaded},
                }
                built["5"]["inputs"][f"images.image_{idx}"] = [node_id, 0]
            return built

        subs = {
            "PROMPT": step.prompt,
            "SEED": params.get("seed", 42),
            "WIDTH": params.get("width", 1024),
            "HEIGHT": params.get("height", 1024),
            "UPSCALE_MODEL": params.get("upscale_model", default_upscale),
        }
        if "image" in step.inputs:
            subs["INPUT_IMAGE"] = self.upload_image(Path(step.inputs["image"]))
        else:
            refs = _collect_input_refs(step.inputs)
            if refs:
                subs["INPUT_IMAGE"] = self.upload_image(refs[0])
        return _substitute_placeholders(wf, subs)

    def submit(self, step: StepSpec) -> RemoteRef:
        workflow = self._build_workflow(step)
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(
                    f"{self.base_url}/prompt",
                    json={"prompt": workflow, "client_id": self.client_id},
                )
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"ComfyUI /prompt failed: {exc}",
                error_class=ErrorClass.PRE_SUBMIT,
                charged="no",
            ) from exc
        if data.get("node_errors"):
            raise ProviderError(
                f"ComfyUI workflow node errors: {data['node_errors']}",
                error_class=ErrorClass.PRE_SUBMIT,
                charged="no",
            )
        prompt_id = data["prompt_id"]
        meta = {"allow_temp_outputs": True} if _workflow_uses_temp_preview(workflow) else {}
        return RemoteRef(
            backend=self.name,
            ref_id=prompt_id,
            url=f"{self.base_url}/history/{prompt_id}",
            metadata=meta,
        )

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        if prev_ref is None:
            return None
        try:
            hist = self._get(f"/history/{prev_ref.ref_id}", error_class=ErrorClass.POST_SUBMIT)
            if prev_ref.ref_id in hist:
                return prev_ref
            queue = self._get("/queue", error_class=ErrorClass.POST_SUBMIT)
            for bucket in (queue.get("queue_running", []), queue.get("queue_pending", [])):
                for item in bucket:
                    if len(item) >= 2 and item[1] == prev_ref.ref_id:
                        return prev_ref
        except Exception:
            return None
        return None

    def poll(self, ref: RemoteRef) -> JobStatus:
        hist = self._get(f"/history/{ref.ref_id}", error_class=ErrorClass.POST_SUBMIT)
        entry = hist.get(ref.ref_id)
        if entry:
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                return JobStatus(state="failed", detail=json.dumps(status.get("messages", [])))
            outputs_list: list[dict[str, Any]] = []
            temp_outputs: list[dict[str, Any]] = []
            for _node_id, node_out in (entry.get("outputs") or {}).items():
                for key in ("images", "gifs", "videos", "audio"):
                    for item in node_out.get(key) or []:
                        ftype = item.get("type", "output")
                        if ftype == "output":
                            outputs_list.append(item)
                        elif ftype == "temp":
                            temp_outputs.append(item)
            if not outputs_list and bool(ref.metadata.get("allow_temp_outputs")) and temp_outputs:
                outputs_list = temp_outputs
            if outputs_list:
                return JobStatus(state="done", detail="completed", outputs=outputs_list)
            return JobStatus(
                state="failed",
                detail="ComfyUI history entry completed with zero 'output' files",
            )

        queue = self._get("/queue", error_class=ErrorClass.POST_SUBMIT)
        for bucket in (queue.get("queue_running", []), queue.get("queue_pending", [])):
            for item in bucket:
                if len(item) >= 2 and item[1] == ref.ref_id:
                    return JobStatus(state="running", detail="queued or executing")
        return JobStatus(
            state="failed",
            detail=f"Prompt {ref.ref_id} missing from both ComfyUI /history and /queue",
        )

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        status = self.poll(ref)
        if status.state != "done":
            raise ProviderError(
                f"ComfyUI job {ref.ref_id} is not complete (state={status.state}: {status.detail})",
                error_class=ErrorClass.POST_SUBMIT,
            )
        dest_dir.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []
        with httpx.Client(timeout=60.0) as client:
            for idx, item in enumerate(status.outputs):
                filename = item["filename"]
                subfolder = item.get("subfolder", "")
                ftype = item.get("type", "output")
                resp = client.get(
                    f"{self.base_url}/view",
                    params={"filename": filename, "subfolder": subfolder, "type": ftype},
                )
                resp.raise_for_status()
                out_path = dest_dir / f"{ref.ref_id}_{idx}_{Path(filename).name}"
                part_path = out_path.with_suffix(out_path.suffix + ".part")
                part_path.write_bytes(resp.content)
                os.replace(part_path, out_path)
                saved.append(out_path)
        if not saved:
            raise ProviderError(
                f"ComfyUI job {ref.ref_id} produced zero downloadable files.",
                error_class=ErrorClass.POST_SUBMIT,
            )
        return saved
