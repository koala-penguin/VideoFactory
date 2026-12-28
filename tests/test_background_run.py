"""Background runs over MCP: `vf_run_start` / `vf_run_status` (offline, no logins, no credits)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import sys
import time
from pathlib import Path

import pytest

from videofactory import background
from videofactory.background import (
    credit_steps,
    list_background_runs,
    read_background_run,
    run_in_this_process,
    start_background_run,
)
from videofactory.manifest import load_manifest
from videofactory.mcp_server import build_orchestrator, create_mcp_server
from videofactory.orchestrator import project_run_lock
from videofactory.providers.base import ErrorClass, ProviderError
from videofactory.state import RunState, StateStore, StepState

ROOT = Path(__file__).resolve().parents[1]
HELLO_OFFLINE = ROOT / "examples" / "hello_offline.yaml"

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="FFmpeg/ffprobe not on PATH",
)

CREDIT_MANIFEST = """
name: paid
steps:
  - {name: clip, type: video.generate, prompt: a quiet harbour at dawn}
"""


@pytest.fixture
def state(tmp_path: Path):
    with StateStore(tmp_path / "state.sqlite") as store:
        yield store


@pytest.fixture
def no_launch(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record launches instead of starting a process, and don't wait for it."""
    launched: list[list[str]] = []
    monkeypatch.setattr(background, "_spawn_detached", lambda cmd, log: launched.append(cmd))
    monkeypatch.setattr(background, "START_WAIT_S", 0.0)
    return launched


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _clips(name: str, *durations: int) -> str:
    steps = "\n".join(
        f"  - {{name: clip{i}, type: video.synthetic, params: {{duration: {d}, width: 1280, height: 720}}}}"
        for i, d in enumerate(durations)
    )
    return f"name: {name}\nsteps:\n{steps}\n"


def _wait_until_over(root: Path, state: StateStore, run_id: str, timeout_s: float = 180.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        run = read_background_run(root, state, run_id)
        if run["state"] in ("DONE", "FAILED"):
            return run
        time.sleep(0.2)
    raise AssertionError(f"run did not finish in {timeout_s}s: {run}")


@needs_ffmpeg
def test_hello_offline_runs_in_the_background(tmp_path: Path, state: StateStore) -> None:
    started = start_background_run(build_orchestrator(tmp_path, state), HELLO_OFFLINE)
    assert started["state"] in ("RUNNING", "DONE"), started
    assert started["total_steps"] == 4

    done = _wait_until_over(tmp_path, state, started["run_id"])
    assert done["state"] == "DONE", done
    assert (done["finished_steps"], done["current_step"], done["error"]) == (4, None, None)
    assert set(done["outputs"]) == {"title_card", "color_bars", "motion_pattern", "final_cut"}
    assert all(Path(p).is_file() for paths in done["outputs"].values() for p in paths)
    assert done["finished_at"] >= done["started_at"]
    row = state.get_run(started["run_id"])
    assert row is not None and row["pid"] != os.getpid()


@needs_ffmpeg
def test_run_outlives_the_mcp_client(tmp_path: Path, state: StateStore) -> None:
    """A real stdio client starts a render and closes; on Windows that also kills the server's job."""
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    manifest = _write(tmp_path / "long.yaml", _clips("long", 60, 60))
    code = "from videofactory.cli import main; main()"
    params = StdioServerParameters(
        command=sys.executable, args=["-c", code, "--workspace", str(tmp_path), "mcp"], env=dict(os.environ)
    )

    async def _start_and_close() -> tuple[dict, str]:
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                res = await session.call_tool("vf_run_start", {"manifest_path": str(manifest)})
                assert not res.is_error, res.content[0].text
                run = json.loads(res.content[0].text)
                again = await session.call_tool("vf_run_start", {"manifest_path": str(manifest)})
                assert again.is_error
                return run, again.content[0].text

    run, refusal = asyncio.run(_start_and_close())
    assert run["state"] == "RUNNING", run
    assert (run["finished_steps"], run["total_steps"], run["current_step"]) == (0, 2, "clip0")
    assert "already running" in refusal

    # The client and its server are gone, the render isn't.
    after_close = read_background_run(tmp_path, state, run["run_id"])
    assert after_close["state"] == "RUNNING", after_close
    if os.name != "nt":
        # A client that has to kill the server kills its whole process group, so the run must have its own.
        pid = state.get_run(run["run_id"])["pid"]
        assert os.getpgid(pid) == pid
    done = _wait_until_over(tmp_path, state, run["run_id"])
    assert done["state"] == "DONE", done
    assert done["finished_steps"] == 2
    assert len(state.list_runs()) == 1, "a refused start must not leave a run behind"


@needs_ffmpeg
def test_failed_step_is_reported_with_the_finished_ones(tmp_path: Path, state: StateStore) -> None:
    manifest = _write(
        tmp_path / "bad.yaml",
        "name: bad\nsteps:\n"
        "  - {name: card, type: image.synthetic}\n"
        "  - {name: broken, type: video.synthetic, params: {duration: 0}}\n",
    )
    started = start_background_run(build_orchestrator(tmp_path, state), manifest)
    over = _wait_until_over(tmp_path, state, started["run_id"])
    assert (over["state"], over["finished_steps"], over["current_step"]) == ("FAILED", 1, "broken")
    assert over["error"].startswith("ProviderError:") and "duration" in over["error"]
    assert list(over["outputs"]) == ["card"]
    assert "ProviderError" in Path(over["log_path"]).read_text(encoding="utf-8", errors="replace")


@needs_ffmpeg
def test_killed_run_is_reported_as_failed(tmp_path: Path, state: StateStore) -> None:
    manifest = _write(tmp_path / "killed.yaml", _clips("killed", 30))
    run_id = start_background_run(build_orchestrator(tmp_path, state), manifest)["run_id"]
    row = state.get_run(run_id)
    assert row is not None and row["state"] == "RUNNING"
    os.kill(row["pid"], getattr(signal, "SIGKILL", signal.SIGTERM))
    over = _wait_until_over(tmp_path, state, run_id, timeout_s=20)
    assert over["state"] == "FAILED"
    assert "ended without finishing" in over["error"]


def test_start_is_refused_while_the_project_runs_elsewhere(
    tmp_path: Path, state: StateStore, no_launch: list
) -> None:
    orch = build_orchestrator(tmp_path, state)
    with project_run_lock(tmp_path, "hello_offline"):
        with pytest.raises(RuntimeError, match="'hello_offline' is already running"):
            start_background_run(orch, HELLO_OFFLINE)
    assert not no_launch and not state.list_runs()


def test_credit_step_needs_explicit_permission(tmp_path: Path, state: StateStore, no_launch: list) -> None:
    manifest = _write(tmp_path / "paid.yaml", CREDIT_MANIFEST)
    orch = build_orchestrator(tmp_path, state)
    with pytest.raises(ValueError, match=r"clip \(flow:.*allow_credits=True"):
        start_background_run(orch, manifest)
    assert not no_launch and not state.list_runs() and not state.list_steps() and not state.list_budgets()

    run = start_background_run(orch, manifest, allow_credits=True)
    assert run["allow_credits"] is True
    assert len(no_launch) == 1 and no_launch[0][-1] == run["run_id"]

    # The permission is for that run only.
    with pytest.raises(ValueError, match="allow_credits=True"):
        start_background_run(orch, manifest)


def test_budget_does_not_replace_permission(tmp_path: Path, state: StateStore, no_launch: list) -> None:
    budget = "daily_budgets: {flow: {max_attempts: 5, max_credits: 80}}\n"
    manifest = _write(tmp_path / "paid.yaml", CREDIT_MANIFEST + budget)
    with pytest.raises(ValueError, match="allow_credits=True"):
        start_background_run(build_orchestrator(tmp_path, state), manifest)
    assert not no_launch


@pytest.mark.parametrize(
    "step, spends",
    [
        ("type: image.generate, prompt: x", False),
        ("type: image.synthetic", False),
        ("type: video.generate, prompt: x, model: 'flow:veo-lite', allow_fallback: false", True),
        # A manifest can't talk its way past the check by calling a metered model free.
        ("type: video.generate, prompt: x, model: 'flow:veo-lite', cost_class: free", True),
        # Free first choice, metered fallback.
        ("type: video.generate, prompt: x, model: 'comfyui:ltx-2.5', allow_fallback: true", True),
        ("type: video.generate, prompt: x, model: 'comfyui:ltx-2.5', allow_fallback: false", False),
        ("type: image.generate, prompt: x, cost_class: metered", True),
    ],
)
def test_credit_steps(tmp_path: Path, state: StateStore, step: str, spends: bool) -> None:
    manifest = load_manifest(_write(tmp_path / "m.yaml", f"name: m\nsteps:\n  - {{name: s, {step}}}\n"))
    assert bool(credit_steps(build_orchestrator(tmp_path, state), manifest)) is spends


def test_cached_credit_step_needs_no_permission(tmp_path: Path, state: StateStore) -> None:
    manifest = load_manifest(_write(tmp_path / "paid.yaml", CREDIT_MANIFEST))
    orch = build_orchestrator(tmp_path, state)
    planned = orch.plan(manifest)[0]
    state.upsert_step(
        step_id=planned.step_id, project="paid", name="clip", step_type="video.generate",
        backend=planned.backend, model_id=planned.model_id, cost_class="metered",
    )
    clip = _write(tmp_path / "clip.mp4", "x")
    state.transition_state(planned.step_id, StepState.DONE, output_paths=[str(clip)])
    assert credit_steps(orch, manifest) == []


def test_run_process_checks_credits_again(tmp_path: Path, state: StateStore, no_launch: list) -> None:
    """The manifest is edited to a paid one after vf_run_start approved the free one."""
    manifest = _write(tmp_path / "m.yaml", "name: m\nsteps:\n  - {name: card, type: image.synthetic}\n")
    run_id = start_background_run(build_orchestrator(tmp_path, state), manifest)["run_id"]
    _write(manifest, CREDIT_MANIFEST)
    with pytest.raises(ValueError, match="allow_credits=True"):
        run_in_this_process(tmp_path, run_id)
    assert read_background_run(tmp_path, state, run_id)["state"] == "FAILED"
    assert not state.list_steps() and not state.list_budgets()


def test_process_that_never_started_is_reported(
    tmp_path: Path, state: StateStore, no_launch: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = start_background_run(build_orchestrator(tmp_path, state), HELLO_OFFLINE)["run_id"]
    assert read_background_run(tmp_path, state, run_id)["state"] == "STARTING"
    monkeypatch.setattr(background, "START_GRACE_S", 0.0)
    assert read_background_run(tmp_path, state, run_id)["state"] == "FAILED"


def test_finished_run_is_never_changed(state: StateStore) -> None:
    run_id = state.create_run(project="p", manifest_path="p.yaml", total_steps=1)
    assert state.update_run(run_id, state=RunState.DONE, outputs={"a": ["a.mp4"]})
    assert not state.update_run(run_id, state=RunState.FAILED, error="late")
    run = state.get_run(run_id)
    assert run is not None and (run["state"], run["error"], run["outputs"]) == ("DONE", None, {"a": ["a.mp4"]})


def test_status_lists_newest_runs_and_names_unknown_ids(tmp_path: Path, state: StateStore) -> None:
    ids = [state.create_run(project=f"p{i}", manifest_path="p.yaml", total_steps=1) for i in range(12)]
    assert [r["run_id"] for r in list_background_runs(tmp_path, state)] == ids[:1:-1]
    with pytest.raises(ValueError, match="Unknown run_id 'nope'"):
        read_background_run(tmp_path, state, "nope")


def test_detached_process_keeps_environment_and_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VF_TEST_VALUE", "한글 = 값")
    monkeypatch.chdir(tmp_path)
    script = _write(
        tmp_path / "with space.py",
        "import os, pathlib\n"
        "tmp = pathlib.Path('out.tmp')\n"
        "tmp.write_text(os.environ['VF_TEST_VALUE'] + '|' + os.getcwd(), encoding='utf-8')\n"
        "tmp.replace('out.txt')\n",
    )
    background._spawn_detached([sys.executable, str(script)], tmp_path / "log.txt")
    out = tmp_path / "out.txt"
    deadline = time.monotonic() + 30
    while not out.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    value, cwd = out.read_text(encoding="utf-8").split("|")
    assert value == "한글 = 값"
    assert Path(cwd).samefile(tmp_path)


def test_docs_list_every_mcp_tool(tmp_path: Path) -> None:
    tools = {t.name for t in asyncio.run(create_mcp_server(tmp_path).list_tools())}
    guide = (ROOT / "docs" / "MULTI_AGENT_AND_COMFYUI.md").read_text(encoding="utf-8")
    assert set(re.findall(r"^\| `(vf_\w+)` \|", guide, re.M)) == tools
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"all {len(tools)} MCP tools" in readme


def test_mid_run_cache_invalidation_cannot_spend_credits(
    tmp_path: Path, state: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    img = _write(tmp_path / "k1.png", "v1")
    manifest_file = _write(
        tmp_path / "m.yaml",
        f"name: m\nsteps:\n"
        f"  - {{name: card, type: image.synthetic}}\n"
        f"  - {{name: clip, type: video.generate, model: 'flow:veo-lite', allow_fallback: false, "
        f"inputs: {{image: {img.as_posix()}}}, prompt: quiet sea}}\n",
    )
    manifest = load_manifest(manifest_file)
    orch = build_orchestrator(tmp_path, state)
    clip_plan = [s for s in orch.plan(manifest) if s.name == "clip"][0]
    state.upsert_step(
        step_id=clip_plan.step_id,
        project="m",
        name="clip",
        step_type="video.generate",
        backend=clip_plan.backend,
        model_id=clip_plan.model_id,
        cost_class="metered",
    )
    cached_mp4 = _write(tmp_path / "cached.mp4", "x")
    state.transition_state(clip_plan.step_id, StepState.DONE, output_paths=[str(cached_mp4)])
    assert credit_steps(orch, manifest) == []

    submitted: list[str] = []
    orig_get_provider = orch._get_provider

    def spy_get_provider(backend: str, account: str):
        submitted.append(backend)
        return orig_get_provider(backend, account)

    monkeypatch.setattr(orch, "_get_provider", spy_get_provider)

    def mutate_on_card(step_name: str, _outputs: dict[str, list[Path]]) -> None:
        if step_name == "card":
            img.write_text("v2", encoding="utf-8")

    with pytest.raises(ProviderError) as exc_info:
        orch.run(manifest, on_progress=mutate_on_card, allow_credits=False)
    assert exc_info.value.error_class == ErrorClass.PRE_SUBMIT
    assert exc_info.value.charged == "no"
    assert submitted == []
    assert not state.list_budgets()


def test_manifest_change_under_allow_credits_is_refused(
    tmp_path: Path, state: StateStore, no_launch: list
) -> None:
    manifest = _write(tmp_path / "paid.yaml", CREDIT_MANIFEST)
    run_id = start_background_run(build_orchestrator(tmp_path, state), manifest, allow_credits=True)["run_id"]
    _write(
        manifest,
        "name: paid\nsteps:\n"
        "  - {name: clip1, type: video.generate, prompt: a quiet harbour at dawn}\n"
        "  - {name: clip2, type: video.generate, prompt: another paid shot}\n",
    )
    with pytest.raises(ValueError, match="Manifest changed"):
        run_in_this_process(tmp_path, run_id)
    assert read_background_run(tmp_path, state, run_id)["state"] == "FAILED"
    assert not state.list_steps() and not state.list_budgets()
