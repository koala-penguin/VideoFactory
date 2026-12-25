"""Tests for built-in ComfyUI Qwen-Image 2.1 Turbo ref-sheet workflow, temp polling, and vf_comfy_image."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
import pytest
from click.testing import CliRunner
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image

import videofactory.cli as cli
import videofactory.mcp_server as mcp_server
from videofactory.orchestrator import Orchestrator
from videofactory.providers.base import (
    AccountStatus,
    ErrorClass,
    JobStatus,
    Provider,
    ProviderError,
    RemoteRef,
    StepSpec,
)
from videofactory.providers.comfyui import (
    QWEN21_DEFAULT_CLIP,
    QWEN21_DEFAULT_UNET,
    QWEN21_DEFAULT_VAE,
    ComfyUIProvider,
)
from videofactory.state import StateStore


def _write_png(path: Path, size: tuple[int, int] = (256, 256), color: tuple[int, int, int] = (20, 120, 200)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color=color).save(path, format="PNG")
    return path


def test_qwen21_builtin_workflow_refs_t2i_and_aspect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    prov = ComfyUIProvider("http://127.0.0.1:8188")
    uploads: list[tuple[Path, str]] = []

    def _fake_upload(image_path: Path, *, image_type: str = "input") -> str:
        uploads.append((image_path, image_type))
        return f"up_{len(uploads)}.png [{image_type}]" if image_type == "temp" else f"up_{len(uploads)}.png"

    monkeypatch.setattr(prov, "upload_image", _fake_upload)

    ref1 = _write_png(tmp_path / "r1.png")
    ref2 = _write_png(tmp_path / "r2.png")

    # 1. character.profile with 1 ref: 2752x1536, 8-step sigmas, seed 424242, [temp] upload
    wf1 = prov._build_workflow(
        StepSpec(
            step_id="q1",
            name="sheet1",
            step_type="character.profile",
            backend="comfyui",
            model_id="comfyui:qwen-image-2.1",
            prompt="emerald strategist",
            inputs={"refs": [str(ref1)]},
            params={"aspect": "16:9"},
        )
    )
    assert uploads == [(ref1.resolve(), "temp")]
    assert wf1["1"]["inputs"]["unet_name"] == QWEN21_DEFAULT_UNET
    assert wf1["2"]["inputs"]["clip_name"] == QWEN21_DEFAULT_CLIP
    assert wf1["3"]["inputs"]["vae_name"] == QWEN21_DEFAULT_VAE
    assert wf1["6"]["inputs"]["width"] == 2752 and wf1["6"]["inputs"]["height"] == 1536
    assert wf1["9"]["inputs"]["noise_seed"] == 424242
    assert wf1["5"]["inputs"]["resolution"] == 1024
    assert wf1["5"]["inputs"]["images.image_1"] == ["ref_1", 0]
    assert wf1["ref_1"]["inputs"]["image"] == "up_1.png [temp]"
    assert len(wf1["7"]["inputs"]["sigmas"].split(",")) == 9  # 8 steps

    # 2. Multi-ref with 2 refs & 1:1 aspect
    uploads.clear()
    wf2 = prov._build_workflow(
        StepSpec(
            step_id="q2",
            name="edit2",
            step_type="image.edit",
            backend="comfyui",
            model_id="comfyui:qwen-image-2.1",
            prompt="merge outfits",
            inputs={"image": str(ref1), "refs": [str(ref1), str(ref2)]},
            params={"aspect": "1:1", "seed": 77},
        )
    )
    assert len(uploads) == 2
    assert wf2["6"]["inputs"]["width"] == 2048 and wf2["6"]["inputs"]["height"] == 2048
    assert wf2["9"]["inputs"]["noise_seed"] == 77
    assert wf2["5"]["inputs"]["images.image_1"] == ["ref_1", 0]
    assert wf2["5"]["inputs"]["images.image_2"] == ["ref_2", 0]

    # 3. Pure T2I (0 refs) with custom width/height override: no LoadImage nodes added
    uploads.clear()
    wf3 = prov._build_workflow(
        StepSpec(
            step_id="q3",
            name="t2i",
            step_type="image.generate",
            backend="comfyui",
            model_id="comfyui:qwen-image-2.1",
            prompt="misty valley",
            params={"width": 1280, "height": 768},
        )
    )
    assert uploads == []
    assert "ref_1" not in wf3
    assert "images.image_1" not in wf3["5"]["inputs"]
    assert wf3["6"]["inputs"]["width"] == 1280 and wf3["6"]["inputs"]["height"] == 768


def test_comfyui_submit_and_poll_temp_preview_behavior(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    prov = ComfyUIProvider("http://127.0.0.1:8188")

    class _FakePostResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"prompt_id": "pid-qwen-1"}

    monkeypatch.setattr(httpx.Client, "post", lambda self, url, **kw: _FakePostResp())
    ref = prov.submit(
        StepSpec(
            step_id="s1",
            name="qwen_sheet",
            step_type="image.generate",
            backend="comfyui",
            model_id="comfyui:qwen-image-2.1",
            prompt="mountain temple",
        )
    )
    assert ref.ref_id == "pid-qwen-1"
    assert ref.metadata.get("allow_temp_outputs") is True

    monkeypatch.setattr(
        prov,
        "_get",
        lambda path, **kw: {
            "pid-qwen-1": {
                "status": {"completed": True},
                "outputs": {"13": {"images": [{"filename": "ComfyUI_temp_001.png", "type": "temp"}]}},
            }
        }
        if path == "/history/pid-qwen-1"
        else {},
    )
    done_status = prov.poll(ref)
    assert done_status.state == "done"
    assert done_status.outputs == [{"filename": "ComfyUI_temp_001.png", "type": "temp"}]

    # Without allow_temp_outputs=True, temp outputs remain rejected.
    strict_status = prov.poll(RemoteRef(backend="comfyui", ref_id="pid-qwen-1", metadata={}))
    assert strict_status.state == "failed"


class _FakeComfyProvider(Provider):
    name = "comfyui"

    def __init__(self, work_dir: Path) -> None:
        self.work_dir = work_dir
        self.submitted: list[StepSpec] = []

    def preflight(self) -> AccountStatus:
        return AccountStatus(backend=self.name, ready=True, detail="fake comfy ok")

    def submit(self, step: StepSpec) -> RemoteRef:
        self.submitted.append(step)
        out = self.work_dir / f"{step.step_id}_{step.name}.png"
        _write_png(out, size=(320, 180))
        return RemoteRef(backend=self.name, ref_id=step.step_id, metadata={"out": str(out)})

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        return None

    def poll(self, ref: RemoteRef) -> JobStatus:
        return JobStatus(state="done")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        return [Path(ref.metadata["out"])]


def test_mcp_and_cli_comfy_image_contracts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_comfy = _FakeComfyProvider(tmp_path / "comfy_work")

    def _fake_builder(root: Path, state: StateStore) -> Orchestrator:
        return Orchestrator(workspace_root=root, state_store=state, providers={"comfyui": fake_comfy})

    monkeypatch.setattr(mcp_server, "build_orchestrator", _fake_builder)
    server = mcp_server.create_mcp_server(tmp_path)

    async def _list() -> list[Any]:
        return await server.list_tools()

    assert "vf_comfy_image" in {t.name for t in anyio.run(_list)}

    async def _call(args: dict[str, Any]) -> dict[str, Any]:
        res = await server.call_tool("vf_comfy_image", args)
        blocks = res.content if hasattr(res, "content") else (res[0] if isinstance(res, tuple) else res)
        return json.loads(blocks[0].text)

    ref = _write_png(tmp_path / "portrait.png", size=(128, 128))
    out_jpg = tmp_path / "exports" / "sheet.jpg"
    payload = anyio.run(
        lambda: _call(
            {
                "prompt": "elder strategist in emerald robes",
                "aspect": "16:9",
                "reference_images": [str(ref)],
                "out_file": str(out_jpg),
                "character_profile": True,
                "seed": 123,
            }
        )
    )
    assert payload["model"] == "comfyui:qwen-image-2.1"
    assert payload["credits_spent"] == 0
    assert out_jpg.is_file()
    with Image.open(out_jpg) as im:
        assert im.format == "JPEG"
    assert fake_comfy.submitted[0].step_type == "character.profile"
    assert "turnaround" in fake_comfy.submitted[0].prompt.lower()
    assert fake_comfy.submitted[0].params["seed"] == 123

    # Validation rejections
    with pytest.raises(ToolError, match="Unsupported aspect ratio"):
        anyio.run(lambda: _call({"prompt": "x", "aspect": "21:9"}))
    with pytest.raises(ToolError, match="only supports 0-credit ComfyUI image models"):
        anyio.run(lambda: _call({"prompt": "x", "model": "flow:nano2"}))
    with pytest.raises(ToolError, match="Reference image not found"):
        anyio.run(lambda: _call({"prompt": "x", "reference_images": [str(tmp_path / "missing.png")]}))
    refs17 = [str(_write_png(tmp_path / "r17" / f"{i}.png")) for i in range(17)]
    with pytest.raises(ToolError, match="at most 16 reference images"):
        anyio.run(lambda: _call({"prompt": "x", "reference_images": refs17}))

    # CLI vf comfy-image --json works cleanly
    monkeypatch.setattr(cli, "build_orchestrator", _fake_builder)
    cli_res = CliRunner().invoke(
        cli.main,
        ["--workspace", str(tmp_path), "comfy-image", "--prompt", "snowy mountain", "--json"],
    )
    assert cli_res.exit_code == 0, cli_res.output
    cli_data = json.loads(cli_res.output)
    assert cli_data["model"] == "comfyui:qwen-image-2.1"
    assert Path(cli_data["files"][0]).is_file()
