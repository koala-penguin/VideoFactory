"""Tests for vf flow-image CLI, seed caching, and the ComfyUI Flow->MiniMax-H3 GUI workflow."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from PIL import Image

import videofactory.mcp_server as mcp_server
from videofactory.cli import main as cli_main
from videofactory.providers.base import AccountStatus, JobStatus, Provider, RemoteRef, StepSpec

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_REPO_DIR = WORKSPACE_ROOT / "workflows"
_ENV_COMFY_DIR = os.environ.get("VF_COMFYUI_WORKFLOWS_DIR", "").strip()
WORKFLOWS_COMFY_DIR = Path(_ENV_COMFY_DIR) if _ENV_COMFY_DIR else None
ALL_GUI_WORKFLOWS = (
    "VideoFactory_Flow_RefSheet_to_MiniMax_H3_8Step.json",
    "VideoFactory_Flow_RefSheet_to_MiniMax_H3_FL2VA_4Step.json",
    "VideoFactory_Flow_RefSheet_to_MiniMax_H3_Ref2VA_8Step.json",
    "VideoFactory_Flow_RefSheet_to_MiniMax_H3_Singularity_Ref2VA.json",
    "VideoFactory_Flow_RefSheet_to_LTX25_I2V_2Stage.json",
)
CUSTOM_NODE_REPO = WORKSPACE_ROOT / "comfyui_nodes" / "comfyui-videofactory-flow"


def _write_png(path: Path, color: tuple[int, int, int] = (80, 140, 200)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 18), color=color).save(path, format="PNG")
    return path


class _FakeFlowProvider(Provider):
    name = "flow"

    def __init__(self, work_dir: Path) -> None:
        self.work_dir = work_dir
        self.submitted: list[StepSpec] = []

    def preflight(self) -> AccountStatus:
        return AccountStatus(backend=self.name, ready=True, detail="fake ok", credits=50.0)

    def submit(self, step: StepSpec) -> RemoteRef:
        self.submitted.append(step)
        out = self.work_dir / f"{step.step_id}_{len(self.submitted)}.png"
        _write_png(out, color=(30 * len(self.submitted) % 255, 120, 180))
        return RemoteRef(backend=self.name, ref_id=step.step_id, metadata={"out_file": str(out)})

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        return None

    def poll(self, ref: RemoteRef) -> JobStatus:
        return JobStatus(state="done")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        return [Path(ref.metadata["out_file"])]


class _DummyProvider(Provider):
    def __init__(self, name: str) -> None:
        self.name = name

    def preflight(self) -> AccountStatus:
        return AccountStatus(backend=self.name, ready=True, detail="dummy")

    def submit(self, step: StepSpec) -> RemoteRef:
        raise AssertionError(f"Unexpected submit on {self.name}")

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        return None

    def poll(self, ref: RemoteRef) -> JobStatus:
        return JobStatus(state="done")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        return []


def test_cli_flow_image_json_and_seed_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_flow = _FakeFlowProvider(tmp_path / "flow_work")

    def _fake_factory(root: Path, state: Any, plugins: Any = None):
        def _build(backend: str, account: str) -> Provider:
            if backend == "flow":
                return fake_flow
            return _DummyProvider(backend)

        return _build

    monkeypatch.setattr(mcp_server, "build_provider_factory", _fake_factory)
    ref_img = _write_png(tmp_path / "ref.png")
    runner = CliRunner()

    # First run with seed=0
    r1 = runner.invoke(
        cli_main,
        [
            "--workspace",
            str(tmp_path),
            "flow-image",
            "--prompt",
            "Han dynasty general",
            "--model",
            "flow:nano-pro",
            "--aspect",
            "16:9",
            "--character-profile",
            "--ref",
            str(ref_img),
            "--seed",
            "0",
            "--json",
        ],
    )
    assert r1.exit_code == 0, r1.output
    d1 = json.loads(r1.output)
    assert d1["model"] == "flow:nano-pro"
    assert d1["credits_spent"] == 0
    assert Path(d1["files"][0]).is_file()
    assert len(fake_flow.submitted) == 1
    assert fake_flow.submitted[0].step_type == "character.profile"

    # Repeat with seed=0 -> hits VideoFactory SHA-256 ledger cache (no second submit)
    r2 = runner.invoke(
        cli_main,
        [
            "--workspace",
            str(tmp_path),
            "flow-image",
            "--prompt",
            "Han dynasty general",
            "--model",
            "flow:nano-pro",
            "--aspect",
            "16:9",
            "--character-profile",
            "--ref",
            str(ref_img),
            "--seed",
            "0",
            "--json",
        ],
    )
    assert r2.exit_code == 0, r2.output
    assert len(fake_flow.submitted) == 1

    # Run with seed=1 -> distinct step_id triggers fresh Flow generation
    r3 = runner.invoke(
        cli_main,
        [
            "--workspace",
            str(tmp_path),
            "flow-image",
            "--prompt",
            "Han dynasty general",
            "--model",
            "flow:nano-pro",
            "--aspect",
            "16:9",
            "--character-profile",
            "--ref",
            str(ref_img),
            "--seed",
            "1",
            "--json",
        ],
    )
    assert r3.exit_code == 0, r3.output
    assert len(fake_flow.submitted) == 2

    # Run with explicit --project -> forwarded to step.params["project"]
    r4 = runner.invoke(
        cli_main,
        [
            "--workspace",
            str(tmp_path),
            "flow-image",
            "--prompt",
            "Han dynasty general",
            "--model",
            "flow:nano2",
            "--project",
            "proj-test-123",
            "--json",
        ],
    )
    assert r4.exit_code == 0, r4.output
    assert fake_flow.submitted[-1].params["project"] == "proj-test-123"


@pytest.mark.parametrize("wf_name", ALL_GUI_WORKFLOWS)
def test_gui_workflow_structure_and_links(wf_name: str) -> None:
    wf_repo = WORKFLOWS_REPO_DIR / wf_name
    assert wf_repo.is_file(), f"Missing {wf_repo}"
    wf = json.loads(wf_repo.read_text(encoding="utf-8"))

    # Optionally verify installed ComfyUI copy when VF_COMFYUI_WORKFLOWS_DIR is set
    if WORKFLOWS_COMFY_DIR is not None and WORKFLOWS_COMFY_DIR.is_dir():
        wf_comfy = WORKFLOWS_COMFY_DIR / wf_name
        assert wf_comfy.is_file(), f"Missing ComfyUI copy {wf_comfy}"

    nodes = wf["nodes"]
    links = wf["links"]
    node_by_id = {n["id"]: n for n in nodes}
    assert len(node_by_id) == len(nodes), "Duplicate node IDs"

    # Verify key nodes exist
    types = [n["type"] for n in nodes]
    assert types.count("VideoFactoryFlowImage") == 2
    assert types.count("MarkdownNote") >= 2
    assert 98 in node_by_id and node_by_id[98]["type"] == "MarkdownNote"
    assert "warm ochre" in node_by_id[98]["widgets_values"][0]
    assert "slate-grey" in node_by_id[98]["widgets_values"][0]
    assert "VHS_VideoCombine" in types
    if "LTX25" in wf_name:
        assert "UNETLoader" in types
        assert "LTXVImgToVideoInplace" in types
        assert "LTXVLatentUpsampler" in types
        assert "LTXVAudioVAEDecode" in types
    elif "Ref2VA" in wf_name:
        assert "MiniMaxH3ReferenceToVideo" in types
        assert "DiffusionModelLoaderKJ" in types
    else:
        assert "MiniMaxH3ImageToVideo" in types
        assert "DiffusionModelLoaderKJ" in types

    # Stage 1 must have character_profile=True, Stage 2 character_profile=False
    flow_nodes = sorted((n for n in nodes if n["type"] == "VideoFactoryFlowImage"), key=lambda x: x["id"])
    assert flow_nodes[0]["widgets_values"][3] is True
    assert flow_nodes[1]["widgets_values"][3] is False

    # Validate every link points to valid origin/target nodes & matching types
    link_ids = set()
    for link in links:
        lid, src_id, src_slot, dst_id, dst_slot, ltype = link
        assert lid not in link_ids
        link_ids.add(lid)
        src = node_by_id[src_id]
        dst = node_by_id[dst_id]
        assert 0 <= src_slot < len(src["outputs"])
        assert 0 <= dst_slot < len(dst["inputs"])
        assert src["outputs"][src_slot]["type"] == ltype
        assert dst["inputs"][dst_slot]["type"] == ltype
        assert lid in src["outputs"][src_slot]["links"]
        assert dst["inputs"][dst_slot]["link"] == lid

    # Verify custom node source exists in repo
    assert (CUSTOM_NODE_REPO / "__init__.py").is_file()
    assert (CUSTOM_NODE_REPO / "nodes.py").is_file()
