"""Unit tests for the vf_flow_image MCP tool."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image

import videofactory.mcp_server as mcp_server
from videofactory.providers.base import (
    AccountStatus,
    ErrorClass,
    JobStatus,
    Provider,
    ProviderError,
    RemoteRef,
    StepSpec,
)


def _write_png(path: Path, color: tuple[int, int, int] = (42, 128, 200)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 18), color=color).save(path, format="PNG")
    return path


class _FakeFlowImageProvider(Provider):
    name = "flow"

    def __init__(self, work_dir: Path, *, fail_quota: bool = False) -> None:
        self.work_dir = work_dir
        self.fail_quota = fail_quota
        self.submitted: list[StepSpec] = []

    def preflight(self) -> AccountStatus:
        return AccountStatus(backend=self.name, ready=True, detail="fake flow ok", credits=50.0)

    def submit(self, step: StepSpec) -> RemoteRef:
        self.submitted.append(step)
        if self.fail_quota:
            raise ProviderError(
                "Simulated Flow rate limit",
                error_class=ErrorClass.QUOTA,
                charged="no",
            )
        out = self.work_dir / f"{step.step_id}_{step.name}.png"
        _write_png(out)
        return RemoteRef(backend=self.name, ref_id=step.step_id, metadata={"out_file": str(out)})

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        return None

    def poll(self, ref: RemoteRef) -> JobStatus:
        return JobStatus(state="done")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        return [Path(ref.metadata["out_file"])]


class _SpyFallbackProvider(Provider):
    def __init__(self, backend_name: str) -> None:
        self.name = backend_name
        self.calls: list[StepSpec] = []

    def preflight(self) -> AccountStatus:
        return AccountStatus(backend=self.name, ready=True, detail="spy ready")

    def submit(self, step: StepSpec) -> RemoteRef:
        self.calls.append(step)
        raise AssertionError(f"Unexpected fallback call to {self.name}")

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        return None

    def poll(self, ref: RemoteRef) -> JobStatus:
        return JobStatus(state="done")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        return []


def _call_tool(server: Any, name: str, arguments: dict[str, Any]) -> Any:
    async def _run() -> Any:
        return await server.call_tool(name, arguments)

    return anyio.run(_run)


def _extract_json_text(result: Any) -> dict[str, Any]:
    if hasattr(result, "content"):
        content_blocks = result.content
    elif isinstance(result, tuple):
        content_blocks = result[0]
    else:
        content_blocks = result
    text = content_blocks[0].text
    return json.loads(text)


def _assert_tool_error(server: Any, arguments: dict[str, Any], expected_substr: str) -> None:
    with pytest.raises(ToolError) as exc_info:
        _call_tool(server, "vf_flow_image", arguments)
    assert expected_substr in str(exc_info.value), (
        f"Expected {expected_substr!r} in client-visible ToolError: {exc_info.value!r}"
    )


def test_vf_flow_image_tool_registered(tmp_path: Path) -> None:
    server = mcp_server.create_mcp_server(tmp_path)

    async def _list() -> list[Any]:
        return await server.list_tools()

    tools = anyio.run(_list)
    by_name = {t.name: t for t in tools}
    assert "vf_flow_image" in by_name
    props = by_name["vf_flow_image"].input_schema.get("properties", {})
    for expected in (
        "prompt",
        "model",
        "aspect",
        "reference_images",
        "out_file",
        "character_profile",
        "allow_fallback",
        "account",
    ):
        assert expected in props


def test_vf_flow_image_default_t2i_and_out_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_flow = _FakeFlowImageProvider(tmp_path / "flow_work")
    spies = {
        name: _SpyFallbackProvider(name)
        for name in ("comfyui", "chatgpt_web", "gemini_web", "muse_web", "notebooklm")
    }

    def _fake_factory(root: Path, state: Any, plugins: Any = None):
        def _build(backend: str, account: str) -> Provider:
            if backend == "flow":
                return fake_flow
            return spies[backend]

        return _build

    monkeypatch.setattr(mcp_server, "build_provider_factory", _fake_factory)
    server = mcp_server.create_mcp_server(tmp_path)
    out_dest = tmp_path / "exports" / "mountain.png"

    res = _call_tool(
        server,
        "vf_flow_image",
        {"prompt": "a misty mountain at dawn", "out_file": str(out_dest)},
    )
    payload = _extract_json_text(res)

    assert payload["model"] == "flow:nano2"
    assert payload["aspect"] == "16:9"
    assert payload["credits_spent"] == 0
    assert len(payload["files"]) == 1
    assert Path(payload["files"][0]).is_file()
    assert payload["out_file"] == str(out_dest)
    assert out_dest.is_file()

    assert len(fake_flow.submitted) == 1
    step = fake_flow.submitted[0]
    assert step.backend == "flow"
    assert step.model_id == "flow:nano2"
    assert step.step_type == "image.generate"
    assert step.cost_class == "free"
    assert step.params["aspect"] == "16:9"
    assert step.inputs == {}


def test_vf_flow_image_alias_refs_and_character_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_flow = _FakeFlowImageProvider(tmp_path / "flow_work")

    def _fake_factory(root: Path, state: Any, plugins: Any = None):
        return lambda backend, account: fake_flow

    monkeypatch.setattr(mcp_server, "build_provider_factory", _fake_factory)
    server = mcp_server.create_mcp_server(tmp_path)

    ref1 = _write_png(tmp_path / "refs" / "ref1.png", color=(200, 50, 50))
    ref2 = _write_png(tmp_path / "refs" / "ref2.png", color=(50, 200, 50))

    res = _call_tool(
        server,
        "vf_flow_image",
        {
            "prompt": "ancient Han general in green robe",
            "model": "nano2",
            "aspect": "16:9",
            "reference_images": [str(ref1), str(ref2)],
            "character_profile": True,
        },
    )
    payload = _extract_json_text(res)

    assert payload["model"] == "flow:nano2"
    assert len(fake_flow.submitted) == 1
    step = fake_flow.submitted[0]
    assert step.step_type == "character.profile"
    assert step.model_id == "flow:nano2"
    assert step.inputs["refs"] == [str(ref1.resolve()), str(ref2.resolve())]
    assert "fictional" in step.prompt.lower()
    assert "turnaround" in step.prompt.lower() or "4-panel" in step.prompt.lower() or "four" in step.prompt.lower()


def test_vf_flow_image_validation_rejections(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_flow = _FakeFlowImageProvider(tmp_path / "flow_work")
    monkeypatch.setattr(
        mcp_server, "build_provider_factory", lambda root, state, plugins=None: (lambda b, a: fake_flow)
    )
    server = mcp_server.create_mcp_server(tmp_path)

    # 1. Paid Flow video model rejected
    _assert_tool_error(
        server, {"prompt": "test", "model": "flow:omni-1.2"}, "0-credit Flow image models"
    )

    # 2. Non-Flow model rejected
    _assert_tool_error(
        server, {"prompt": "test", "model": "gemini_web:image"}, "0-credit Flow image models"
    )

    # 3. Unsupported aspect ratio rejected
    _assert_tool_error(
        server, {"prompt": "test", "aspect": "21:9"}, "Unsupported aspect ratio"
    )

    # 4. Missing reference image rejected
    _assert_tool_error(
        server,
        {"prompt": "test", "reference_images": [str(tmp_path / "does_not_exist.png")]},
        "Reference image not found",
    )

    # 5. Exceeding max_refs on flow:nano2-lite (max 3) rejected
    refs = [_write_png(tmp_path / f"r{i}.png") for i in range(4)]
    _assert_tool_error(
        server,
        {
            "prompt": "test",
            "model": "flow:nano2-lite",
            "reference_images": [str(p) for p in refs],
        },
        "at most 3 reference images",
    )

    # 6. character_profile on flow:nano2-lite rejected (unsupported task type)
    _assert_tool_error(
        server,
        {"prompt": "test", "model": "flow:nano2-lite", "character_profile": True},
        "does not support 'character.profile'",
    )

    assert fake_flow.submitted == []


def test_vf_flow_image_no_fallback_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_flow = _FakeFlowImageProvider(tmp_path / "flow_work", fail_quota=True)
    spies = {
        "chatgpt_web": _SpyFallbackProvider("chatgpt_web"),
        "gemini_web": _SpyFallbackProvider("gemini_web"),
        "muse_web": _SpyFallbackProvider("muse_web"),
        "comfyui": _SpyFallbackProvider("comfyui"),
        "notebooklm": _SpyFallbackProvider("notebooklm"),
    }

    def _fake_factory(root: Path, state: Any, plugins: Any = None):
        def _build(backend: str, account: str) -> Provider:
            if backend == "flow":
                return fake_flow
            return spies[backend]

        return _build

    monkeypatch.setattr(mcp_server, "build_provider_factory", _fake_factory)
    server = mcp_server.create_mcp_server(tmp_path)

    with pytest.raises(Exception):
        _call_tool(server, "vf_flow_image", {"prompt": "strict flow only"})

    assert len(fake_flow.submitted) == 1
    assert all(len(s.calls) == 0 for s in spies.values())


def test_vf_flow_image_allow_model_fallback_switches_flow_pool_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class _PoolQuotaFlowProvider(_FakeFlowImageProvider):
        def __init__(self, work_dir: Path, quota_models: set[str]) -> None:
            super().__init__(work_dir)
            self.quota_models = quota_models

        def image_usage(self) -> dict[str, Any]:
            return {"windows": [{"pool": "Nano Banana 3", "images": 75}]}

        def submit(self, step: StepSpec) -> RemoteRef:
            self.submitted.append(step)
            if step.model_id in self.quota_models:
                raise ProviderError(
                    f"{step.model_id} daily quota reached | Quota guidance: switch to flow:nano2",
                    error_class=ErrorClass.QUOTA,
                    charged="no",
                )
            out = self.work_dir / f"{step.step_id}_{step.name}.png"
            _write_png(out)
            return RemoteRef(backend=self.name, ref_id=step.step_id, metadata={"out_file": str(out)})

    fake_flow = _PoolQuotaFlowProvider(tmp_path / "flow_work", quota_models={"flow:nano3"})
    spies = {
        name: _SpyFallbackProvider(name)
        for name in ("chatgpt_web", "gemini_web", "muse_web", "comfyui", "notebooklm")
    }

    def _fake_factory(root: Path, state: Any, plugins: Any = None):
        def _build(backend: str, account: str) -> Provider:
            if backend == "flow":
                return fake_flow
            return spies[backend]

        return _build

    monkeypatch.setattr(mcp_server, "build_provider_factory", _fake_factory)
    server = mcp_server.create_mcp_server(tmp_path)

    res = _call_tool(
        server,
        "vf_flow_image",
        {
            "prompt": "ancient general portrait",
            "model": "flow:nano3",
            "allow_model_fallback": True,
        },
    )
    payload = _extract_json_text(res)
    assert payload["model"] == "flow:nano2"
    assert payload["requested_model"] == "flow:nano3"
    assert payload["fallback_from"] == "flow:nano3"
    assert [s.model_id for s in fake_flow.submitted] == ["flow:nano3", "flow:nano2"]
    assert all(len(s.calls) == 0 for s in spies.values())

    # If 12 reference images are passed, flow:nano2 (max_refs=10) is skipped cleanly and quota error surfaces.
    fake_flow.submitted.clear()
    refs_12 = [str(_write_png(tmp_path / "refs12" / f"r{i}.png")) for i in range(12)]
    _assert_tool_error(
        server,
        {
            "prompt": "12-ref composition",
            "model": "flow:nano3",
            "reference_images": refs_12,
            "allow_model_fallback": True,
        },
        "Quota guidance:",
    )
    assert [s.model_id for s in fake_flow.submitted] == ["flow:nano3"]

    # vf_doctor surfaces flow_image_usage windows at top level.
    doc_payload = _extract_json_text(_call_tool(server, "vf_doctor", {}))
    assert doc_payload["flow_image_usage"] == {"windows": [{"pool": "Nano Banana 3", "images": 75}]}
