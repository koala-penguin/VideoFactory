"""Background runs for MCP: `vf_run_start` launches this module as its own process, `vf_run_status` reads it.

The process (`python -m videofactory.background <workspace> <run_id>`) does what `vf run` does and
writes its progress to the `runs` table. It holds a lock file of its own for as long as it lives, so
a run whose process was killed can be told apart from a slow one on every OS, without trusting pids.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .browser_guard import ProfileLock
from .manifest import ProjectManifest, load_manifest
from .orchestrator import Orchestrator, project_run_lock
from .state import ACTIVE_RUN_STATES, RunState, StateStore

START_WAIT_S = 30.0
# A process that hasn't taken its lock this long after launch never started.
START_GRACE_S = 120.0


def _process_lock(root: Path, run_id: str) -> ProfileLock:
    return ProfileLock(root / ".locks" / f"background_{run_id}")


def _log_path(root: Path, run_id: str) -> Path:
    return root / "outputs" / "runs" / f"{run_id}.log"


def credit_steps(orch: Orchestrator, manifest: ProjectManifest) -> list[str]:
    """Steps that could spend credits in this run, as ``name (model, ...)``.

    Every model a step may fall back to counts, not only the first one. Cached steps don't run.
    """
    declared = {step.name: step.cost_class for step in manifest.steps}
    found = []
    for step in orch.plan(manifest):
        if step.cached:
            continue
        models = [step.model_id, *step.fallback_models]
        metered = [m for m in models if orch.registry.models[m].cost_class == "metered"]
        if not metered and declared[step.name] == "metered":
            metered = [step.model_id]
        if metered:
            found.append(f"{step.name} ({', '.join(metered)})")
    return found


def _require_credit_permission(orch: Orchestrator, manifest: ProjectManifest, *, allow_credits: bool) -> None:
    """Plans the manifest (so routing mistakes surface) and refuses unapproved credit use."""
    spending = credit_steps(orch, manifest)
    if spending and not allow_credits:
        raise ValueError(
            f"This run can spend credits: {'; '.join(spending)}. Nothing was started. "
            "Ask the user, then start it again with allow_credits=True if they agree."
        )


def start_background_run(
    orch: Orchestrator, manifest_path: Path, *, allow_credits: bool = False
) -> dict[str, Any]:
    """Validate the manifest, launch it in its own process and return the run's status."""
    root, state = orch.root, orch.state_store
    manifest_path = Path(manifest_path).resolve()
    manifest_sha256 = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    manifest = load_manifest(manifest_path)
    _require_credit_permission(orch, manifest, allow_credits=allow_credits)
    # Refuse early with a clear message; the new process takes this lock itself when it runs.
    try:
        with project_run_lock(root, manifest.name):
            pass
    except RuntimeError as exc:
        raise RuntimeError(f"Project '{manifest.name}' is already running in this workspace.") from exc

    run_id = state.create_run(
        project=manifest.name,
        manifest_path=str(manifest_path),
        manifest_sha256=manifest_sha256,
        total_steps=len(manifest.steps),
        allow_credits=allow_credits,
    )
    log = _log_path(root, run_id)
    log.parent.mkdir(parents=True, exist_ok=True)
    # -P: a `yaml.py` or `videofactory/` in the current directory must not shadow the real modules.
    cmd = [sys.executable, "-P", "-m", "videofactory.background", str(root), run_id]
    try:
        proc = _spawn_detached(cmd, log)
    except Exception as exc:
        state.update_run(run_id, state=RunState.FAILED, error=f"Could not start the run process: {exc}")
        raise

    # Wait until the run holds the project lock, so a second start is refused from here on.
    deadline = time.monotonic() + START_WAIT_S
    while time.monotonic() < deadline:
        run = state.get_run(run_id)
        if run is None or run["state"] != RunState.STARTING.value:
            break
        if proc is not None and proc.poll() is not None:
            state.update_run(
                run_id, state=RunState.FAILED, error=f"The run process exited with code {proc.returncode}; see its log."
            )
            break
        time.sleep(0.05)
    return read_background_run(root, state, run_id)


def read_background_run(root: Path, state: StateStore, run_id: str) -> dict[str, Any]:
    run = state.get_run(run_id)
    if run is None:
        raise ValueError(f"Unknown run_id '{run_id}'. Call vf_run_status without run_id to list recent runs.")
    if run["state"] in ACTIVE_RUN_STATES and _process_is_gone(root, run):
        # No effect when the run finished between the two reads: update_run only touches active runs.
        state.update_run(
            run_id,
            state=RunState.FAILED,
            error="The run process ended without finishing (killed, crashed or the computer restarted). "
            "Start the manifest again to resume: finished steps are cached and submitted ones are reconciled.",
        )
        run = state.get_run(run_id) or run
    return {
        "run_id": run["run_id"],
        "project": run["project"],
        "state": run["state"],
        "finished_steps": len(run["outputs"]),
        "total_steps": run["total_steps"],
        "current_step": run["current_step"],
        "error": run["error"],
        "outputs": run["outputs"],
        "manifest_path": run["manifest_path"],
        "allow_credits": run["allow_credits"],
        "started_at": run["started_at"],
        "finished_at": run["finished_at"],
        "log_path": str(_log_path(root, run_id)),
    }


def list_background_runs(root: Path, state: StateStore, limit: int = 10) -> list[dict[str, Any]]:
    return [read_background_run(root, state, run["run_id"]) for run in state.list_runs(limit)]


def _process_is_gone(root: Path, run: dict[str, Any]) -> bool:
    if run["state"] == RunState.STARTING.value:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(run["started_at"])
        if age.total_seconds() < START_GRACE_S:
            return False
    try:
        with _process_lock(root, run["run_id"]):
            return True
    except RuntimeError:
        return False


# --- Launching ---
def _spawn_detached(cmd: list[str], log: Path) -> subprocess.Popen[bytes] | None:
    """Start ``cmd`` so that it outlives this process and the MCP client that owns it.

    Returns None when Windows started it through WMI, which gives no process handle.
    """
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        if _spawn_with_wmi(cmd):
            return None
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        # MCP clients end a server by killing its process group.
        kwargs["start_new_session"] = True
    with open(log, "ab") as fh:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, **kwargs)
    threading.Thread(target=proc.wait, daemon=True).start()  # reap it, or it stays a zombie
    return proc


def _spawn_with_wmi(cmd: list[str]) -> bool:
    """Start ``cmd`` outside the job object of the MCP client; False if WMI isn't usable.

    MCP clients on Windows put the server in a job that kills every member when the client closes,
    and a job can forbid children to leave it. A process created by WMI is never in the job.
    """
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return False
    initialized = False
    try:
        pythoncom.CoInitialize()
        initialized = True
        return _wmi_create_process(win32com.client.GetObject, subprocess.list2cmdline(cmd))
    except Exception:
        return False
    finally:
        if initialized:
            pythoncom.CoUninitialize()


def _wmi_create_process(get_object: Any, command_line: str) -> bool:
    """A function of its own, so its COM objects are released before CoUninitialize; later is a crash."""
    wmi = get_object(r"winmgmts:{impersonationLevel=impersonate}!\\.\root\cimv2")
    startup = wmi.Get("Win32_ProcessStartup").SpawnInstance_()
    startup.Properties_("ShowWindow").Value = 0  # SW_HIDE
    # WMI would otherwise use the user's default environment, without VF_* and the telemetry opt-outs.
    startup.Properties_("EnvironmentVariables").Value = [f"{k}={v}" for k, v in os.environ.items()]
    process = wmi.Get("Win32_Process")
    params = process.Methods_("Create").InParameters.SpawnInstance_()
    params.Properties_("CommandLine").Value = command_line
    params.Properties_("CurrentDirectory").Value = os.getcwd()
    params.Properties_("ProcessStartupInformation").Value = startup
    return process.ExecMethod_("Create", params).Properties_("ReturnValue").Value == 0


# --- The run process ---
def _redirect_output(log: Path) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "ab") as fh:
        os.dup2(fh.fileno(), 1)
        os.dup2(fh.fileno(), 2)
    # New stream objects too: on Windows the old ones still write to the console, whose handle is gone.
    sys.stdout = open(1, "w", encoding="utf-8", errors="backslashreplace", buffering=1, closefd=False)
    sys.stderr = open(2, "w", encoding="utf-8", errors="backslashreplace", buffering=1, closefd=False)


def run_in_this_process(root: Path, run_id: str) -> None:
    from .mcp_server import build_orchestrator

    with _process_lock(root, run_id), StateStore(root / "state.sqlite") as state:
        run = state.get_run(run_id)
        if run is None or not state.update_run(run_id, pid=os.getpid()):
            raise SystemExit(f"Run '{run_id}' is unknown or already over.")

        def _progress(step_name: str, outputs: dict[str, list[Path]]) -> None:
            state.update_run(run_id, state=RunState.RUNNING, current_step=step_name, outputs=_as_text(outputs))

        try:
            orch = build_orchestrator(root, state)
            manifest = load_manifest(Path(run["manifest_path"]))
            # Again, because the file may have changed since vf_run_start checked it.
            _require_credit_permission(orch, manifest, allow_credits=run["allow_credits"])
            expected_sha = run.get("manifest_sha256")
            if expected_sha:
                actual_sha = hashlib.sha256(Path(run["manifest_path"]).read_bytes()).hexdigest()
                if actual_sha != expected_sha:
                    raise ValueError(
                        "Manifest changed after vf_run_start; refusing to run. Start the run again."
                    )
            outputs = orch.run(manifest, on_progress=_progress, allow_credits=run["allow_credits"])
        except BaseException as exc:
            state.update_run(run_id, state=RunState.FAILED, error=f"{type(exc).__name__}: {exc}")
            raise
        state.update_run(run_id, state=RunState.DONE, outputs=_as_text(outputs))


def _as_text(outputs: dict[str, list[Path]]) -> dict[str, list[str]]:
    return {name: [str(p) for p in paths] for name, paths in outputs.items()}


def main(argv: list[str]) -> int:
    root, run_id = Path(argv[0]), argv[1]
    _redirect_output(_log_path(root, run_id))
    try:
        run_in_this_process(root, run_id)
    except Exception:
        traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
