"""Google NotebookLM / Gemini Notebook provider wrapping isolated .venv-nlm nlm.exe."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .base import AccountStatus, ErrorClass, JobStatus, ProviderError, RemoteRef, StepSpec


def default_nlm_exe(workspace_root: Path | None = None) -> str:
    env_exe = os.environ.get("VF_NLM_EXE")
    if env_exe and Path(env_exe).is_file():
        return env_exe
    candidates: list[Path] = []
    if workspace_root is not None:
        candidates.extend(
            [
                Path(workspace_root) / ".venv-nlm" / "Scripts" / "nlm.exe",
                Path(workspace_root) / ".venv-nlm" / "bin" / "nlm",
            ]
        )
    venv_parent = Path(sys.executable).parent.parent.parent
    candidates.extend(
        [
            venv_parent / ".venv-nlm" / "Scripts" / "nlm.exe",
            venv_parent / ".venv-nlm" / "bin" / "nlm",
        ]
    )
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return shutil.which("nlm") or "nlm"


STUDIO_SPEC: dict[str, tuple[str, str, str]] = {
    # step_type: (create_subcmd, download_subcmd, file_ext)
    "audio.overview": ("audio", "audio", ".m4a"),
    "video.overview": ("video", "video", ".mp4"),
    "slides.generate": ("slides", "slide-deck", ".pdf"),
    "infographic.generate": ("infographic", "infographic", ".png"),
}


class NotebookLMProvider:
    """Wrapper around jacob-bd/gemini-notebook-mcp-cli (`nlm`) for research, audio/video overviews, slides."""

    name = "notebooklm"

    def __init__(
        self,
        nlm_exe: Path | str | None = None,
        work_dir: Path | None = None,
        workspace_root: Path | None = None,
    ) -> None:
        self.nlm_exe = str(nlm_exe) if nlm_exe else default_nlm_exe(workspace_root)
        self.work_dir = Path(work_dir) if work_dir else Path("outputs/notebooklm")
        self.work_dir.mkdir(parents=True, exist_ok=True)

    def _run(
        self,
        args: list[str],
        *,
        timeout: int = 300,
        error_class_on_timeout: ErrorClass = ErrorClass.POST_SUBMIT,
    ) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "PYTHONUTF8": "1"}
        try:
            return subprocess.run(
                [self.nlm_exe, *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ProviderError(
                f"nlm command timed out after {timeout}s ({' '.join(args[:3])})",
                error_class=error_class_on_timeout,
            ) from exc

    def _exe_exists(self) -> bool:
        return Path(self.nlm_exe).is_file() or shutil.which(self.nlm_exe) is not None

    def preflight(self) -> AccountStatus:
        if not self._exe_exists():
            return AccountStatus(
                backend=self.name,
                ready=False,
                detail=f"nlm executable not found at {self.nlm_exe}",
            )
        try:
            res = self._run(
                ["notebook", "list", "--json"],
                timeout=30,
                error_class_on_timeout=ErrorClass.PRE_SUBMIT,
            )
        except ProviderError as exc:
            return AccountStatus(backend=self.name, ready=False, detail=str(exc))
        if res.returncode != 0:
            return AccountStatus(
                backend=self.name,
                ready=False,
                detail=f"NotebookLM not authenticated. Run: vf login notebooklm",
            )
        return AccountStatus(backend=self.name, ready=True, detail="NotebookLM session active")

    def submit(self, step: StepSpec) -> RemoteRef:
        if step.step_type != "research.script" and step.step_type not in STUDIO_SPEC:
            raise ProviderError(
                f"Unsupported NotebookLM step_type '{step.step_type}'",
                error_class=ErrorClass.PRE_SUBMIT,
            )

        notebook_id = step.params.get("notebook_id")
        if not notebook_id:
            created = self._run(
                ["notebook", "create", step.name, "--json"],
                timeout=60,
                error_class_on_timeout=ErrorClass.PRE_SUBMIT,
            )
            if created.returncode != 0:
                raise ProviderError(
                    f"nlm notebook create failed: {created.stderr or created.stdout}",
                    error_class=ErrorClass.PRE_SUBMIT,
                )
            try:
                data = json.loads(created.stdout)
                notebook_id = data.get("id") or data.get("notebook_id")
            except Exception as exc:
                raise ProviderError(
                    f"Failed to parse nlm notebook create JSON: {created.stdout[:300]}",
                    error_class=ErrorClass.PRE_SUBMIT,
                ) from exc
            if not notebook_id:
                raise ProviderError(
                    f"nlm notebook create returned no notebook_id: {created.stdout[:300]}",
                    error_class=ErrorClass.PRE_SUBMIT,
                )

        for url in step.inputs.get("urls", []):
            src_res = self._run(
                ["source", "add", str(notebook_id), "--url", str(url), "--wait"],
                timeout=180,
                error_class_on_timeout=ErrorClass.PRE_SUBMIT,
            )
            if src_res.returncode != 0:
                raise ProviderError(
                    f"nlm source add (--url) failed: {src_res.stderr or src_res.stdout}",
                    error_class=ErrorClass.PRE_SUBMIT,
                )
        for txt in step.inputs.get("texts", []):
            src_res = self._run(
                ["source", "add", str(notebook_id), "--text", str(txt), "--wait"],
                timeout=180,
                error_class_on_timeout=ErrorClass.PRE_SUBMIT,
            )
            if src_res.returncode != 0:
                raise ProviderError(
                    f"nlm source add (--text) failed: {src_res.stderr or src_res.stdout}",
                    error_class=ErrorClass.PRE_SUBMIT,
                )

        out_base = self.work_dir / f"{step.step_id}_{step.name}"
        if step.step_type == "research.script":
            res = self._run(["notebook", "query", str(notebook_id), step.prompt, "--json"], timeout=180)
            if res.returncode != 0:
                raise ProviderError(
                    f"nlm notebook query failed: {res.stderr or res.stdout}",
                    error_class=ErrorClass.POST_SUBMIT,
                )
            txt_file = out_base.with_suffix(".txt")
            txt_file.write_text(res.stdout, encoding="utf-8")
            return RemoteRef(
                backend=self.name,
                ref_id=str(notebook_id),
                metadata={"step_type": step.step_type, "out_file": str(txt_file)},
            )

        create_sub, dl_sub, ext = STUDIO_SPEC[step.step_type]
        cmd = [create_sub, "create", str(notebook_id), "--confirm", "--json"]
        if step.prompt:
            cmd.extend(["--focus", step.prompt])
        res = self._run(cmd, timeout=120)
        if res.returncode != 0:
            raise ProviderError(
                f"nlm {create_sub} create failed: {res.stderr or res.stdout}",
                error_class=ErrorClass.POST_SUBMIT,
            )
        artifact_id = None
        if res.stdout.strip():
            try:
                cdata = json.loads(res.stdout)
                artifact_id = cdata.get("artifact_id") or cdata.get("id")
            except Exception:
                pass
        return RemoteRef(
            backend=self.name,
            ref_id=str(notebook_id),
            metadata={
                "step_type": step.step_type,
                "artifact_id": artifact_id,
                "dl_sub": dl_sub,
                "out_file": str(out_base.with_suffix(ext)),
            },
        )

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        return prev_ref

    def poll(self, ref: RemoteRef) -> JobStatus:
        step_type = ref.metadata.get("step_type", "")
        if step_type == "research.script":
            out_file = ref.metadata.get("out_file")
            if out_file and Path(out_file).is_file():
                return JobStatus(state="done", detail="ready", outputs=[{"path": out_file}])
            return JobStatus(state="failed", detail="NotebookLM query output missing")

        cmd = ["studio", "status", ref.ref_id, "--json", "--mcp-compatible"]
        artifact_id = ref.metadata.get("artifact_id")
        if artifact_id:
            cmd.extend(["--artifact-id", str(artifact_id)])
        res = self._run(cmd, timeout=30, error_class_on_timeout=ErrorClass.POST_SUBMIT)
        if res.returncode != 0:
            return JobStatus(state="failed", detail=f"nlm studio status failed: {res.stderr or res.stdout}")
        try:
            payload: Any = json.loads(res.stdout)
        except Exception as exc:
            return JobStatus(state="failed", detail=f"Invalid JSON from nlm studio status: {exc}")

        artifacts: list[dict[str, Any]]
        if isinstance(payload, dict) and "artifacts" in payload:
            artifacts = list(payload.get("artifacts") or [])
        elif isinstance(payload, list):
            artifacts = payload
        elif isinstance(payload, dict):
            artifacts = [payload]
        else:
            artifacts = []

        target = None
        if artifact_id:
            for item in artifacts:
                if str(item.get("artifact_id") or item.get("id")) == str(artifact_id):
                    target = item
                    break
        elif artifacts:
            target = artifacts[0]

        if not target:
            return JobStatus(state="running", detail="waiting for studio artifact")
        status_str = str(target.get("status", "")).lower()
        if status_str in ("completed", "ready", "done"):
            return JobStatus(state="done", detail=status_str)
        if status_str in ("failed", "error"):
            return JobStatus(state="failed", detail=json.dumps(target))
        return JobStatus(state="running", detail=status_str or "in_progress")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        out_file = ref.metadata.get("out_file")
        if not out_file:
            raise ProviderError("Missing NotebookLM out_file metadata", error_class=ErrorClass.POST_SUBMIT)
        out_path = Path(out_file)
        if ref.metadata.get("step_type") == "research.script":
            if not out_path.is_file():
                raise ProviderError("NotebookLM query file missing", error_class=ErrorClass.POST_SUBMIT)
            return [out_path]

        dl_sub = str(ref.metadata.get("dl_sub", "audio"))
        cmd = ["download", dl_sub, ref.ref_id, "--output", str(out_path), "--no-progress"]
        if ref.metadata.get("artifact_id"):
            cmd.extend(["--id", str(ref.metadata["artifact_id"])])
        dl = self._run(cmd, timeout=300)
        if dl.returncode != 0 or not out_path.is_file():
            raise ProviderError(
                f"nlm download {dl_sub} failed: {dl.stderr or dl.stdout}",
                error_class=ErrorClass.POST_SUBMIT,
            )
        return [out_path]
