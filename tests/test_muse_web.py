"""Tests for MuseWebProvider (auth, rate-limit cooldown, error classification, browser launch, MCP/CLI, fallback)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import anyio
import pytest
from click.testing import CliRunner
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image

import videofactory.cli as cli
import videofactory.mcp_server as mcp_server
import videofactory.providers.muse_web as muse_web
from videofactory.manifest import ProjectManifest, StepManifest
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
from videofactory.providers.muse_web import (
    MuseWebProvider,
    SIGNED_IN_MARKER,
    active_cooldown_remaining,
    classify_muse_error_text,
    parse_retry_after_seconds,
    record_rate_limit,
    record_submit_timestamp,
    load_rate_state,
)
from videofactory.state import StateStore


def _write_png(path: Path, size: tuple[int, int] = (256, 256), color: tuple[int, int, int] = (20, 120, 200)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color=color).save(path, format="PNG")
    return path


def test_preflight_missing_and_ready_with_cooldown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(muse_web, "resolve_browser_executable", lambda _: (r"C:\Chrome\chrome.exe", "chrome"))
    prof = tmp_path / "profiles" / "muse_web-default"
    prov = MuseWebProvider(profile_path=prof, work_dir=tmp_path / "out")

    st_no_login = prov.preflight()
    assert st_no_login.ready is False
    assert "vf login muse" in st_no_login.detail

    cookies_file = prof / "Default" / "Network" / "Cookies"
    cookies_file.parent.mkdir(parents=True, exist_ok=True)
    cookies_file.write_bytes(b"sqlite")
    (prof / SIGNED_IN_MARKER).write_text('{"signed_in": true}', encoding="utf-8")

    st_ready = prov.preflight()
    assert st_ready.ready is True
    assert "cooldown" not in st_ready.detail.lower()

    record_rate_limit(prof, cooldown_seconds=900, reason="HTTP 429 Too Many Requests", kind="rate_limit", now=1000.0)
    monkeypatch.setattr(muse_web.time, "time", lambda: 1120.0)
    st_cd = prov.preflight()
    assert st_cd.ready is True
    assert "cooldown 13m" in st_cd.detail
    assert st_cd.extra["cooldown_reason"] == "HTTP 429 Too Many Requests"
    assert st_cd.extra["remaining_s"] == pytest.approx(780.0, abs=0.5)


def test_rate_limit_helpers_and_classification(tmp_path: Path) -> None:
    assert parse_retry_after_seconds("Please try again in 15 minutes.") == 900
    assert parse_retry_after_seconds("Limit resets after 2 hours") == 7200
    assert parse_retry_after_seconds("Wait 45 seconds before retrying") == 45
    assert parse_retry_after_seconds("No timing info") is None

    prof = tmp_path / "prof"
    record_rate_limit(prof, cooldown_seconds=120, reason="rate_limit", kind="rate_limit", now=5000.0)
    rem, reason = active_cooldown_remaining(prof, now=5030.0)
    assert rem == pytest.approx(90.0)
    assert reason == "rate_limit"
    assert active_cooldown_remaining(prof, now=5200.0) == (0.0, None)

    record_submit_timestamp(prof, now=6000.0)
    assert load_rate_state(prof)["last_submit_at"] == 6000.0

    assert classify_muse_error_text("You have reached your weekly limit; try again in 2 hours") == (
        ErrorClass.QUOTA,
        "weekly_limit",
        7200,
    )
    assert classify_muse_error_text("Too many requests, try again in 10 minutes") == (
        ErrorClass.QUOTA,
        "rate_limit",
        600,
    )
    assert classify_muse_error_text("This action needs your approval before continuing.") == (
        ErrorClass.GUARDRAIL,
        "approval_gate",
        None,
    )
    assert classify_muse_error_text("I can't generate that image because it violates our guidelines.") == (
        ErrorClass.POLICY,
        "policy",
        None,
    )
    assert classify_muse_error_text("Here is your finished character sheet!") is None


def test_submit_fails_fast_during_cooldown_without_launching_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prof = tmp_path / "prof"
    record_rate_limit(prof, cooldown_seconds=600, reason="weekly_limit")
    prov = MuseWebProvider(profile_path=prof, work_dir=tmp_path / "out")

    launched: list[Any] = []
    monkeypatch.setattr(prov, "_managed_cdp_browser", lambda *a, **kw: launched.append((a, kw)))

    step = StepSpec(
        step_id="s-cd",
        name="muse_img",
        step_type="image.generate",
        backend="muse_web",
        model_id="muse_web:image",
        prompt="a bamboo forest",
    )
    with pytest.raises(ProviderError) as exc_info:
        prov.submit(step)
    assert exc_info.value.error_class == ErrorClass.QUOTA
    assert exc_info.value.charged == "no"
    assert "cooldown" in str(exc_info.value).lower()
    assert launched == []


def test_managed_cdp_browser_window_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(muse_web, "resolve_browser_executable", lambda _: (r"C:\Chrome\chrome.exe", "chrome"))
    monkeypatch.setattr(muse_web, "_port_open", lambda _: True)
    monkeypatch.setattr(muse_web, "_kill_process_tree", lambda _: None)

    launches: list[tuple[list[str], dict[str, Any]]] = []

    class _FakeProc:
        pid = 9999
        returncode: int | None = None

        def poll(self) -> int | None:
            return None

    def _fake_popen(args: list[str], **kwargs: Any) -> _FakeProc:
        launches.append((list(args), dict(kwargs)))
        return _FakeProc()

    monkeypatch.setattr(subprocess, "Popen", _fake_popen)
    prov = MuseWebProvider(profile_path=tmp_path / "prof", work_dir=tmp_path / "out")

    with prov._managed_cdp_browser(tmp_path / "prof", window_mode="minimized"):
        pass
    min_args, min_kw = launches[-1]
    assert "--disable-session-crashed-bubble" in min_args
    assert "--hide-crash-restore-bubble" in min_args
    assert "--start-minimized" in min_args
    assert "--window-position=-32000,-32000" in min_args
    assert "--window-size=1280,900" in min_args
    assert "--headless=new" not in min_args
    if os.name == "nt":
        assert min_kw["startupinfo"].wShowWindow == 7

    with prov._managed_cdp_browser(tmp_path / "prof", window_mode="headless"):
        pass
    hl_args, hl_kw = launches[-1]
    assert "--headless=new" in hl_args
    assert "--start-minimized" not in hl_args
    assert "startupinfo" not in hl_kw

    with prov._managed_cdp_browser(tmp_path / "prof", window_mode="visible"):
        pass
    vis_args, vis_kw = launches[-1]
    assert "--disable-session-crashed-bubble" in vis_args
    assert "--hide-crash-restore-bubble" in vis_args
    assert "--headless=new" not in vis_args
    assert "--start-minimized" not in vis_args
    assert "startupinfo" not in vis_kw


class _FakeMuseProvider(Provider):
    name = "muse_web"

    def __init__(self, work_dir: Path, *, fail_quota: bool = False) -> None:
        self.work_dir = work_dir
        self.fail_quota = fail_quota
        self.submitted: list[StepSpec] = []

    def preflight(self) -> AccountStatus:
        return AccountStatus(backend=self.name, ready=True, detail="fake muse ok")

    def submit(self, step: StepSpec) -> RemoteRef:
        self.submitted.append(step)
        if self.fail_quota:
            raise ProviderError("Muse Web cooldown active", error_class=ErrorClass.QUOTA, charged="no")
        out = self.work_dir / f"{step.step_id}_{step.name}_0.png"
        _write_png(out)
        return RemoteRef(backend=self.name, ref_id=step.step_id, metadata={"saved_paths": [str(out)]})

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        return None

    def poll(self, ref: RemoteRef) -> JobStatus:
        return JobStatus(state="done")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        return [Path(p) for p in ref.metadata["saved_paths"]]


class _StubErrProvider(Provider):
    def __init__(self, name: str, *, work_dir: Path, error: ProviderError | None = None) -> None:
        self.name = name
        self.work_dir = work_dir
        self.error = error
        self.calls: list[str] = []

    def preflight(self) -> AccountStatus:
        return AccountStatus(backend=self.name, ready=True, detail="ok")

    def submit(self, step: StepSpec) -> RemoteRef:
        self.calls.append(step.model_id)
        if self.error is not None:
            raise self.error
        out = self.work_dir / f"{self.name}_{step.step_id}.png"
        _write_png(out)
        return RemoteRef(backend=self.name, ref_id=step.step_id, metadata={"out": str(out)})

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        return None

    def poll(self, ref: RemoteRef) -> JobStatus:
        return JobStatus(state="done")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        return [Path(ref.metadata["out"])]


def test_mcp_and_cli_muse_image_contracts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_muse = _FakeMuseProvider(tmp_path / "muse_out")

    def _fake_builder(root: Path, state: StateStore) -> Orchestrator:
        return Orchestrator(workspace_root=root, state_store=state, providers={"muse_web": fake_muse})

    monkeypatch.setattr(mcp_server, "build_orchestrator", _fake_builder)
    server = mcp_server.create_mcp_server(tmp_path)

    async def _list() -> list[Any]:
        return await server.list_tools()

    tool_names = {t.name for t in anyio.run(_list)}
    assert "vf_muse_image" in tool_names

    ref = _write_png(tmp_path / "portrait.png", size=(128, 128))
    out_dest = tmp_path / "copied" / "sheet.png"

    async def _call(args: dict[str, Any]) -> dict[str, Any]:
        res = await server.call_tool("vf_muse_image", args)
        blocks = res.content if hasattr(res, "content") else (res[0] if isinstance(res, tuple) else res)
        return json.loads(blocks[0].text)

    payload = anyio.run(
        lambda: _call(
            {
                "prompt": "elder strategist in green robes",
                "aspect": "16:9",
                "reference_images": [str(ref)],
                "out_file": str(out_dest),
                "character_profile": True,
            }
        )
    )
    assert payload["model"] == "muse_web:image"
    assert payload["credits_spent"] == 0
    assert out_dest.is_file()
    assert fake_muse.submitted[0].step_type == "character.profile"
    assert "turnaround" in fake_muse.submitted[0].prompt.lower()

    # Invalid aspect raises ToolError
    with pytest.raises(ToolError) as exc_info:
        anyio.run(lambda: _call({"prompt": "test", "aspect": "21:9"}))
    assert "Unsupported aspect ratio" in str(exc_info.value)

    # CLI vf muse-image --json works end-to-end against mocked orchestrator
    monkeypatch.setattr(cli, "build_orchestrator", _fake_builder)
    cli_res = CliRunner().invoke(
        cli.main,
        ["--workspace", str(tmp_path), "muse-image", "--prompt", "snowy pass", "--aspect", "16:9", "--json"],
    )
    assert cli_res.exit_code == 0, cli_res.output
    cli_data = json.loads(cli_res.output)
    assert cli_data["model"] == "muse_web:image" and Path(cli_data["files"][0]).is_file()


def test_orchestrator_fallback_to_and_from_muse_web(tmp_path: Path) -> None:
    db = StateStore(tmp_path / "state.sqlite")
    flow = _StubErrProvider("flow", work_dir=tmp_path, error=ProviderError("flow quota", error_class=ErrorClass.QUOTA, charged="no"))
    chatgpt = _StubErrProvider("chatgpt_web", work_dir=tmp_path, error=ProviderError("gpt quota", error_class=ErrorClass.QUOTA, charged="no"))
    gemini = _StubErrProvider("gemini_web", work_dir=tmp_path, error=ProviderError("gemini pre", error_class=ErrorClass.PRE_SUBMIT, charged="no"))
    muse = _FakeMuseProvider(tmp_path / "muse_work")
    comfy = _StubErrProvider("comfyui", work_dir=tmp_path)

    orch = Orchestrator(
        workspace_root=tmp_path,
        state_store=db,
        providers={"flow": flow, "chatgpt_web": chatgpt, "gemini_web": gemini, "muse_web": muse, "comfyui": comfy},
    )
    m1 = ProjectManifest(
        name="p_reach_muse",
        steps=[StepManifest(name="sheet", type="character.profile", backend="auto", prompt="jade phoenix")],
    )
    out1 = orch.run(m1)
    assert out1["sheet"][0].is_file()
    assert len(muse.submitted) == 1
    assert comfy.calls == []

    # When muse_web is in cooldown (QUOTA), Orchestrator skips/falls back to comfyui cleanly.
    muse_cd = _FakeMuseProvider(tmp_path / "muse_work2", fail_quota=True)
    orch2 = Orchestrator(
        workspace_root=tmp_path,
        state_store=db,
        providers={"flow": flow, "chatgpt_web": chatgpt, "gemini_web": gemini, "muse_web": muse_cd, "comfyui": comfy},
    )
    m2 = ProjectManifest(
        name="p_past_muse",
        steps=[StepManifest(name="sheet2", type="image.generate", backend="auto", prompt="mountain pass")],
    )
    out2 = orch2.run(m2)
    assert out2["sheet2"][0].is_file()
    assert len(muse_cd.submitted) == 1
    assert comfy.calls == ["comfyui:flux2-klein-9b"]
    db.close()


def test_harvest_lightbox_images_saves_full_res_before_closing_dialog(tmp_path: Path) -> None:
    import base64
    import io

    buf = io.BytesIO()
    Image.new("RGB", (1024, 576), color=(15, 95, 65)).save(buf, format="PNG")
    data_uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    events: list[str] = []

    class _FakeBtn:
        async def scroll_into_view_if_needed(self, timeout: int = 0) -> None:
            events.append("scroll")

        async def click(self, timeout: int = 0, force: bool = False) -> None:
            events.append("open_click")

        async def is_visible(self) -> bool:
            return True

    class _FakeCloseBtn:
        async def count(self) -> int:
            return 1

        async def is_visible(self) -> bool:
            return True

        async def click(self, timeout: int = 0) -> None:
            events.append("close_click")

        @property
        def first(self) -> Any:
            return self

    open_btn = _FakeBtn()
    close_btn = _FakeCloseBtn()

    class _FakeLoc:
        def __init__(self, items: list[Any]) -> None:
            self._items = items

        async def count(self) -> int:
            return len(self._items)

        def nth(self, idx: int) -> Any:
            return self._items[idx]

        @property
        def first(self) -> Any:
            return self._items[0]

    class _FakePage:
        def locator(self, selector: str) -> Any:
            if "Close" in selector:
                return close_btn
            if "Open generated image" in selector:
                return _FakeLoc([open_btn])
            return _FakeLoc([])

        async def evaluate(self, script: str) -> dict[str, Any]:
            events.append("dialog_eval")
            return {"src": data_uri, "w": 1024, "h": 576}

        async def wait_for_timeout(self, ms: int) -> None:
            events.append("wait")

    prov = MuseWebProvider(profile_path=tmp_path / "prof", work_dir=tmp_path / "out")
    saved = anyio.run(
        lambda: prov._harvest_lightbox_images(
            context=None,
            page=_FakePage(),
            assistant_ids=["msg-1"],
            baseline_imgs=set(),
            fallback_media=[{"kind": "image", "src": "blob:https://muse.ai/thumb", "w": 498, "h": 278}],
            stem="step_1",
        )
    )
    assert len(saved) == 1
    assert saved[0].is_file()
    with Image.open(saved[0]) as im:
        assert im.size == (1024, 576)
    # Full-res download happened strictly before closing the lightbox dialog.
    assert events.index("open_click") < events.index("dialog_eval") < events.index("close_click")


def test_run_muse_image_transcodes_webp_to_png_out_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from videofactory.muse_image import run_muse_image

    class _WebpFakeMuse(_FakeMuseProvider):
        def submit(self, step: StepSpec) -> RemoteRef:
            out = self.work_dir / f"{step.step_id}_{step.name}_0.webp"
            out.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (256, 144), color=(50, 110, 90)).save(out, format="WEBP")
            return RemoteRef(backend=self.name, ref_id=step.step_id, metadata={"saved_paths": [str(out)]})

    fake = _WebpFakeMuse(tmp_path / "muse_out")
    out_png = tmp_path / "final" / "sheet.png"
    res = run_muse_image(
        tmp_path,
        prompt="strategist portrait",
        out_file=str(out_png),
        orchestrator_builder=lambda root, state: Orchestrator(
            workspace_root=root, state_store=state, providers={"muse_web": fake}
        ),
    )
    assert res["out_file"] == str(out_png)
    with Image.open(out_png) as im:
        assert im.format == "PNG"
        assert im.size == (256, 144)
