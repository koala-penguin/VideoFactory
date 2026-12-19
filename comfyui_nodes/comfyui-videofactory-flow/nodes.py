"""VideoFactory Google Flow 0-credit image & character-sheet node for ComfyUI."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import torch
from PIL import Image

DEFAULT_WORKSPACE_ROOT = os.environ.get("VF_WORKSPACE", "")
FLOW_MODELS = ["flow:nano3", "flow:nano2", "flow:nano2-lite", "flow:nano-pro"]
FLOW_ASPECTS = ["16:9", "9:16", "1:1", "4:3", "3:4"]


def _save_tensor_ref(tensor: Any, refs_dir: Path) -> Path:
    """Save the first frame of a ComfyUI IMAGE tensor [B, H, W, C] deterministically as PNG."""
    arr = tensor
    if hasattr(arr, "detach"):
        arr = arr.detach().cpu().numpy()
    arr = np.asarray(arr)
    if arr.ndim == 4:
        arr = arr[0]
    if arr.ndim != 3:
        raise ValueError(f"Expected IMAGE tensor with 3 or 4 dims, got shape {arr.shape}")
    if arr.shape[-1] == 4:
        arr = arr[..., :3]
    uint8 = np.clip(arr * 255.0, 0, 255).round().astype(np.uint8)
    digest = hashlib.sha256(uint8.tobytes() + str(uint8.shape).encode("ascii")).hexdigest()
    refs_dir.mkdir(parents=True, exist_ok=True)
    out_path = refs_dir / f"ref_{digest[:16]}.png"
    if not out_path.is_file():
        Image.fromarray(uint8, mode="RGB").save(out_path, format="PNG")
    return out_path


def _parse_last_json(stdout: str) -> dict[str, Any]:
    """Extract the last JSON object from subprocess stdout."""
    dec = json.JSONDecoder()
    objs: list[dict[str, Any]] = []
    idx = 0
    n = len(stdout)
    while idx < n:
        pos = stdout.find("{", idx)
        if pos < 0:
            break
        try:
            obj, end = dec.raw_decode(stdout, pos)
        except json.JSONDecodeError:
            idx = pos + 1
            continue
        if isinstance(obj, dict):
            objs.append(obj)
        idx = max(end, pos + 1)
    if not objs:
        raise RuntimeError(f"vf flow-image returned no JSON payload. stdout={stdout[:500]!r}")
    return objs[-1]


def _load_image_tensor(path: Path) -> torch.Tensor:
    with Image.open(path) as im:
        rgb = im.convert("RGB")
        arr = np.asarray(rgb, dtype=np.float32) / 255.0
    return torch.from_numpy(arr).unsqueeze(0)


class VideoFactoryFlowImage:
    """Generate a 0-credit Google Flow image or 4-panel character sheet via VideoFactory."""

    CATEGORY = "VideoFactory/Flow"
    RETURN_TYPES = ("IMAGE", "STRING")
    RETURN_NAMES = ("image", "image_path")
    FUNCTION = "generate"

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "prompt": ("STRING", {"multiline": True, "default": ""}),
                "model": (FLOW_MODELS, {"default": "flow:nano2"}),
                "aspect": (FLOW_ASPECTS, {"default": "16:9"}),
                "character_profile": ("BOOLEAN", {"default": False}),
                "seed": ("INT", {"default": 0, "min": 0, "max": 2147483647}),
            },
            "optional": {
                "ref_image_1": ("IMAGE",),
                "ref_image_2": ("IMAGE",),
                "ref_image_3": ("IMAGE",),
                "ref_path": ("STRING", {"default": "", "multiline": False}),
                "workspace_root": ("STRING", {"default": DEFAULT_WORKSPACE_ROOT, "multiline": False}),
            },
        }

    def generate(
        self,
        prompt: str,
        model: str = "flow:nano2",
        aspect: str = "16:9",
        character_profile: bool = False,
        seed: int = 0,
        ref_image_1: Any = None,
        ref_image_2: Any = None,
        ref_image_3: Any = None,
        ref_path: str = "",
        workspace_root: str = DEFAULT_WORKSPACE_ROOT,
    ) -> tuple[torch.Tensor, str]:
        if not prompt or not prompt.strip():
            raise ValueError("VideoFactoryFlowImage requires a non-empty prompt.")

        raw_ws = (workspace_root or "").strip() or os.environ.get("VF_WORKSPACE", "").strip()
        if raw_ws:
            ws = Path(raw_ws)
        else:
            # Auto-detect when running directly inside a VideoFactory checkout
            candidate = Path(__file__).resolve().parents[2]
            if (candidate / ".venv" / "Scripts" / "vf.exe").is_file() or (
                candidate / ".venv" / "bin" / "vf"
            ).is_file():
                ws = candidate
            else:
                raise RuntimeError(
                    "VideoFactory workspace_root is empty. Set the 'workspace_root' widget "
                    "on the node or set the VF_WORKSPACE environment variable."
                )
        vf_exe = ws / ".venv" / "Scripts" / "vf.exe"
        if not vf_exe.is_file():
            vf_exe_unix = ws / ".venv" / "bin" / "vf"
            if vf_exe_unix.is_file():
                vf_exe = vf_exe_unix
            else:
                raise RuntimeError(
                    f"VideoFactory CLI not found at '{vf_exe}'. "
                    f"Check workspace_root='{ws}'."
                )

        refs_dir = ws / "outputs" / "comfy_refs"
        ref_paths: list[str] = []
        for tensor in (ref_image_1, ref_image_2, ref_image_3):
            if tensor is not None:
                saved = _save_tensor_ref(tensor, refs_dir)
                ref_paths.append(str(saved))

        if ref_path and ref_path.strip():
            for raw_item in ref_path.replace("\r", "\n").replace(";", "\n").splitlines():
                cleaned = raw_item.strip().strip('"').strip("'")
                if cleaned:
                    ref_paths.append(cleaned)

        cmd: list[str] = [
            str(vf_exe),
            "--workspace",
            str(ws),
            "flow-image",
            "--prompt",
            prompt,
            "--model",
            model,
            "--aspect",
            aspect,
            "--seed",
            str(int(seed)),
            "--json",
        ]
        if character_profile:
            cmd.append("--character-profile")
        for rp in ref_paths:
            cmd.extend(["--ref", rp])

        env = os.environ.copy()
        env.update(
            {
                "VF_WORKSPACE": str(ws),
                "GFLOW_CLI_TELEMETRY": "0",
                "GFLOW_CLI_UPDATE_CHECK": "0",
                "DO_NOT_TRACK": "1",
                "FASTMCP_TELEMETRY_MODE": "off",
                "FASTMCP_CHECK_FOR_UPDATES": "off",
                "PYTHONUTF8": "1",
            }
        )

        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=360,
            env=env,
            check=False,
        )
        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout or "").strip()[-1000:]
            raise RuntimeError(
                f"VideoFactory flow-image failed (exit {proc.returncode}): {err_tail}"
            )

        payload = _parse_last_json(proc.stdout)
        files = payload.get("files") or []
        if not files:
            raise RuntimeError(f"vf flow-image returned no output files: {payload}")
        img_path = Path(files[0])
        if not img_path.is_file():
            raise RuntimeError(f"Generated Flow image not found on disk: {img_path}")

        return (_load_image_tensor(img_path), str(img_path))


NODE_CLASS_MAPPINGS = {
    "VideoFactoryFlowImage": VideoFactoryFlowImage,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "VideoFactoryFlowImage": "VideoFactory Flow Image (0 Credits)",
}
