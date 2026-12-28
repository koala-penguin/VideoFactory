"""Google Flow provider wrapping the isolated .venv gflow-cli binary."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from ..models import ModelRegistry
from .base import AccountStatus, ErrorClass, JobStatus, ProviderError, RemoteRef, StepSpec
from .local_media import verify_media


def default_gflow_exe(workspace_root: Path | None = None) -> str:
    candidates: list[Path] = [Path(sys.executable).parent / "gflow.exe", Path(sys.executable).parent / "gflow"]
    if workspace_root is not None:
        candidates.extend(
            [
                Path(workspace_root) / ".venv" / "Scripts" / "gflow.exe",
                Path(workspace_root) / ".venv" / "bin" / "gflow",
            ]
        )
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return shutil.which("gflow") or "gflow"


_IMAGE_EXTS: tuple[str, ...] = (".png", ".jpg", ".jpeg", ".webp", ".jfif")
_VIDEO_EXTS: tuple[str, ...] = (".mp4", ".webm", ".mov")

FLOW_IMAGE_POOL_BY_MODEL: dict[str, str] = {
    "flow:nano3": "Nano Banana 3",
    "flow:nano2": "Nano Banana 2.1 & 2 Lite",
    "flow:nano2-lite": "Nano Banana 2.1 & 2 Lite",
    "flow:nano-pro": "Nano Banana Pro",
}
FLOW_ACTIVE_IMAGE_FALLBACK_MODELS: tuple[str, ...] = ("flow:nano3", "flow:nano2")


def sibling_flow_image_models(model_id: str) -> list[str]:
    """Return active 0-credit Flow image models that use a different daily quota pool."""
    blocked_pool = FLOW_IMAGE_POOL_BY_MODEL.get(model_id)
    return [
        cand
        for cand in FLOW_ACTIVE_IMAGE_FALLBACK_MODELS
        if cand != model_id and FLOW_IMAGE_POOL_BY_MODEL.get(cand) != blocked_pool
    ]


def format_flow_image_quota_hint(model_id: str, usage: dict[str, Any] | None = None) -> str:
    """Build actionable user guidance naming the blocked pool, reset time, and active 0-credit alternatives."""
    windows = [w for w in ((usage or {}).get("windows") or ()) if isinstance(w, dict)]
    by_pool = {str(w.get("pool")): w for w in windows if w.get("pool")}

    blocked_pool = FLOW_IMAGE_POOL_BY_MODEL.get(model_id)
    blocked_win = by_pool.get(blocked_pool) if blocked_pool else None
    blocked_details: list[str] = []
    if blocked_pool:
        blocked_details.append(f"{blocked_pool} pool")
    if blocked_win is not None:
        if blocked_win.get("images") is not None:
            blocked_details.append(f"{blocked_win['images']} used")
        if blocked_win.get("resets_at"):
            blocked_details.append(f"est. reset {blocked_win['resets_at']}")
    blocked_desc = f" ({', '.join(blocked_details)})" if blocked_details else ""

    alts = sibling_flow_image_models(model_id)
    alt_parts: list[str] = []
    for alt_id in alts:
        alt_pool = FLOW_IMAGE_POOL_BY_MODEL.get(alt_id, alt_id)
        alt_win = by_pool.get(alt_pool)
        alt_used = alt_win.get("images", 0) if alt_win else 0
        alt_parts.append(f"{alt_id} ({alt_pool}: {alt_used} used)")

    if alt_parts:
        return (
            f"Quota guidance: {model_id}{blocked_desc} hit its daily limit. "
            f"Separate 0-credit Flow pool(s) available: {', '.join(alt_parts)}. "
            "Switch model or pass allow_model_fallback=True (--allow-model-fallback)."
        )
    return (
        f"Quota guidance: {model_id}{blocked_desc} hit its daily limit. "
        "Wait for the 24h reset or retry with another image backend."
    )


def _parse_json_objects(text: str) -> list[dict[str, Any]]:
    """Decode one or more single/multi-line JSON objects emitted on gflow stdout/stderr."""
    objs: list[dict[str, Any]] = []
    if not text:
        return objs
    dec = json.JSONDecoder()
    idx = 0
    n = len(text)
    while idx < n:
        pos = text.find("{", idx)
        if pos < 0:
            break
        try:
            obj, end = dec.raw_decode(text, pos)
        except json.JSONDecodeError:
            idx = pos + 1
            continue
        if isinstance(obj, dict):
            objs.append(obj)
        idx = max(end, pos + 1)
    return objs


def _extract_gflow_local_paths(stdout: str) -> list[Path]:
    """Extract output file paths reported in gflow `-o json` payload (skipping log/warning lines)."""
    objs = _parse_json_objects(stdout)
    target: dict[str, Any] | None = None
    for obj in reversed(objs):
        if "status" in obj or "images" in obj or "videos" in obj or "video" in obj or "local_path" in obj:
            target = obj
            break
    if target is None and objs:
        target = objs[-1]
    if not target:
        return []

    raw_paths: list[str] = []
    for key in ("local_path", "out_file", "output_path"):
        val = target.get(key)
        if isinstance(val, str) and val.strip():
            raw_paths.append(val.strip())
    for list_key in ("images", "videos"):
        items = target.get(list_key)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    lp = item.get("local_path") or item.get("out_file") or item.get("path")
                    if isinstance(lp, str) and lp.strip():
                        raw_paths.append(lp.strip())
    vid_obj = target.get("video")
    if isinstance(vid_obj, dict):
        lp = vid_obj.get("local_path") or vid_obj.get("path")
        if isinstance(lp, str) and lp.strip():
            raw_paths.append(lp.strip())
    return [Path(p) for p in raw_paths]


def _resolve_output_path(requested: Path, *, is_video: bool, stdout: str = "") -> Path:
    """Locate the actual output file written by gflow regardless of JPEG/PNG/WebP/MP4 extension."""
    for p in _extract_gflow_local_paths(stdout):
        if p.is_file():
            return p
    if requested.is_file():
        return requested
    exts = _VIDEO_EXTS if is_video else _IMAGE_EXTS
    for ext in exts:
        cand = requested.with_suffix(ext)
        if cand.is_file():
            return cand
    return requested


def _is_warning_log_obj(obj: dict[str, Any]) -> bool:
    """Return True for structlog warning/info lines that are not error envelopes."""
    return (
        "event" in obj
        and "level" in obj
        and "problem" not in obj
        and "error_class" not in obj
        and "error" not in obj
        and "error_message" not in obj
        and obj.get("status") != "fail"
    )


def _strip_warning_lines(text: str) -> str:
    """Keep non-warning lines from stderr/stdout so structlog warnings don't mask real errors."""
    kept: list[str] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("{") and line.endswith("}"):
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict) and (
                    parsed.get("level") == "warning"
                    or parsed.get("event") == "client.context_cookie_seed_unavailable"
                    or _is_warning_log_obj(parsed)
                ):
                    continue
            except Exception:
                pass
        kept.append(raw_line)
    return "\n".join(kept).strip()


def _parse_gflow_error(
    returncode: int,
    stdout: str,
    stderr: str,
    *,
    cost_class: str,
) -> tuple[ErrorClass, str, str]:
    """Parse structured RFC 9457 Problem Details or fail JSON from gflow output."""
    payload: dict[str, Any] | None = None
    for blob in (stderr, stdout):
        for parsed in reversed(_parse_json_objects(blob or "")):
            if _is_warning_log_obj(parsed):
                continue
            if (
                "problem" in parsed
                or "error_class" in parsed
                or parsed.get("status") == "fail"
                or isinstance(parsed.get("error"), dict)
            ):
                payload = parsed
                break
        if payload is not None:
            break

    clean_parts = [p for p in (_strip_warning_lines(stderr), _strip_warning_lines(stdout)) if p]
    raw_text = "\n".join(clean_parts).strip() or (stderr or stdout or "").strip()
    combined_lower = f"{stderr}\n{stdout}".lower()

    err_name = ""
    title = ""
    detail = ""
    resets_at = ""
    problem_charged = ""
    if payload is not None:
        problem = payload.get("problem") if isinstance(payload.get("problem"), dict) else {}
        err_obj = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        err_name = str(
            payload.get("error_class")
            or err_obj.get("class")
            or payload.get("generation_status")
            or ""
        )
        title = str(problem.get("title") or err_obj.get("title") or "")
        detail = str(
            problem.get("detail")
            or err_obj.get("detail")
            or payload.get("error_message")
            or ""
        )
        resets_at = str(
            problem.get("resets_at")
            or err_obj.get("resets_at")
            or payload.get("resets_at")
            or ""
        ).strip()
        if not detail and isinstance(payload.get("failure_reasons"), list):
            reasons = [str(r).strip() for r in payload["failure_reasons"] if str(r).strip()]
            if reasons:
                detail = "; ".join(reasons)
        problem_charged = str(
            problem.get("charged")
            or err_obj.get("charged")
            or payload.get("charged")
            or ""
        ).strip().lower()

    if problem_charged in ("no", "maybe", "yes"):
        charged = problem_charged
    elif payload is not None and payload.get("credits_spent") in (0, 0.0):
        charged = "no"
    elif returncode == 2 or "charged: no" in combined_lower:
        charged = "no"
    elif (
        "charged: yes" in combined_lower
        or "charged: maybe" in combined_lower
        or cost_class == "metered"
    ):
        charged = "maybe"
    else:
        charged = "no"

    detail_lower = f"{title}\n{detail}".lower()
    is_quota = (
        err_name in ("RateLimitError", "InsufficientCreditsError", "CreditCapExceededError", "ModelQuotaReachedError")
        or returncode in (4, 37, 40, 45, 47)
        or any(
            tok in detail_lower
            for tok in (
                "quota_reached",
                "daily_quota",
                "model quota",
                "daily limit for this model",
            )
        )
        or (
            not err_name
            and any(
                tok in combined_lower
                for tok in (
                    "insufficient credits",
                    "out of credits",
                    "credit cap exceeded",
                    "quota exceeded",
                    "quota reached",
                    "rate limit",
                )
            )
        )
    )
    is_policy = (
        err_name == "ContentPolicyError"
        or returncode in (5, 41)
        or any(
            tok in detail_lower
            for tok in (
                "public_error_",
                "prominent_people",
                "content policy",
                "safety filter",
                "filter_failed",
            )
        )
    )
    if is_quota:
        err_cls = ErrorClass.QUOTA
    elif is_policy:
        err_cls = ErrorClass.POLICY
    elif charged == "no" or returncode == 2:
        err_cls = ErrorClass.PRE_SUBMIT
    else:
        err_cls = ErrorClass.POST_SUBMIT

    if payload is not None:
        label = err_name or title or "error"
        msg = detail or title or raw_text
        summary = f"gflow exited {returncode} ({label}): {msg}"[:1000]
    else:
        summary = f"gflow exited {returncode}: {raw_text[:500]}"
    if is_quota and resets_at and resets_at not in summary:
        summary = f"{summary} (estimated reset: {resets_at})"[:1000]
    return err_cls, charged, summary


def _parse_credits_payload(stdout: str) -> tuple[dict[str, Any] | None, float | None]:
    """Extract the credit payload and numeric balance from `gflow credits user -o json`."""
    objs = [obj for obj in _parse_json_objects(stdout) if not _is_warning_log_obj(obj)]
    if not objs:
        return None, None
    cdata: dict[str, Any] | None = None
    for obj in reversed(objs):
        if any(k in obj for k in ("credits", "balance", "authenticated", "status")):
            cdata = obj
            break
    if cdata is None:
        cdata = objs[-1]
    raw_cred = cdata.get("credits")
    if raw_cred is None:
        raw_cred = cdata.get("balance")
    credits_val: float | None = None
    if raw_cred is not None:
        try:
            credits_val = float(raw_cred)
        except (TypeError, ValueError):
            credits_val = None
    return cdata, credits_val


def _extract_preflight_reason(stdout: str, stderr: str) -> str:
    """Extract a concise diagnostic reason from failed `gflow auth status` output."""
    for blob in (stderr, stdout):
        for parsed in reversed(_parse_json_objects(blob or "")):
            if _is_warning_log_obj(parsed):
                continue
            if (
                "problem" in parsed
                or "error_class" in parsed
                or isinstance(parsed.get("error"), dict)
                or parsed.get("status") == "fail"
            ):
                problem = parsed.get("problem") if isinstance(parsed.get("problem"), dict) else {}
                err_obj = parsed.get("error") if isinstance(parsed.get("error"), dict) else {}
                err_name = str(
                    parsed.get("error_class")
                    or err_obj.get("class")
                    or parsed.get("generation_status")
                    or ""
                ).strip()
                title = str(problem.get("title") or err_obj.get("title") or "").strip()
                detail = str(
                    problem.get("detail")
                    or err_obj.get("detail")
                    or parsed.get("error_message")
                    or parsed.get("detail")
                    or ""
                ).strip()
                msg = detail or title
                if err_name and msg:
                    return f"{err_name}: {msg}"[:260]
                if err_name or msg:
                    return (err_name or msg)[:260]

    meaningful: list[str] = []
    for blob in (stderr, stdout):
        in_path_field = False
        for raw_line in _strip_warning_lines(blob or "").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            low = line.lower()
            if low.startswith(("profile:", "cookies_path:")):
                in_path_field = True
                continue
            if low.startswith(("exists:", "cookies_present:", "browser_engine:", "probing flow session")):
                in_path_field = False
                continue
            if in_path_field:
                is_path_cont = (
                    (len(line) >= 3 and line[1:3] == ":\\")
                    or line.startswith(("/", "\\"))
                    or ("\\" in line and " " not in line)
                    or (" " not in line and not line.endswith("."))
                )
                if is_path_cont:
                    continue
                in_path_field = False
            meaningful.append(line)
    compact = " ".join(" ".join(meaningful).split())
    return compact[:260]


class FlowProvider:
    """Credit-safe wrapper around isolated gflow-cli (--json, --out-file, --max-credits)."""

    name = "flow"

    def __init__(
        self,
        gflow_exe: str | None = None,
        registry: ModelRegistry | None = None,
        work_dir: Path | None = None,
    ) -> None:
        self.gflow_exe = gflow_exe or default_gflow_exe()
        self.registry = registry or ModelRegistry()
        self.work_dir = Path(work_dir) if work_dir else Path("outputs/flow")
        self.work_dir.mkdir(parents=True, exist_ok=True)

    def _run(
        self,
        args: list[str],
        *,
        timeout: int = 300,
        error_class_on_timeout: ErrorClass = ErrorClass.POST_SUBMIT,
        charged_on_timeout: str = "no",
    ) -> subprocess.CompletedProcess[str]:
        cmd = [self.gflow_exe, *args]
        env = {
            **os.environ,
            "PYTHONUTF8": "1",
            "GFLOW_CLI_TELEMETRY": "0",
            "GFLOW_CLI_UPDATE_CHECK": "0",
            "DO_NOT_TRACK": "1",
        }
        try:
            return subprocess.run(
                cmd,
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
                f"gflow command timed out after {timeout}s ({' '.join(args[:3])})",
                error_class=error_class_on_timeout,
                charged=charged_on_timeout,
            ) from exc

    def _exe_exists(self) -> bool:
        return Path(self.gflow_exe).is_file() or shutil.which(self.gflow_exe) is not None

    def _fetch_credits(self, *, timeout: int = 30) -> tuple[subprocess.CompletedProcess[str] | None, dict[str, Any] | None, float | None]:
        try:
            cred_res = self._run(
                ["credits", "user", "-o", "json"],
                timeout=timeout,
                error_class_on_timeout=ErrorClass.PRE_SUBMIT,
            )
        except Exception:
            return None, None, None
        if cred_res.returncode != 0 or not (cred_res.stdout or "").strip():
            return cred_res, None, None
        cdata, credits_val = _parse_credits_payload(cred_res.stdout)
        return cred_res, cdata, credits_val

    def preflight(self) -> AccountStatus:
        if not self._exe_exists():
            return AccountStatus(
                backend=self.name,
                ready=False,
                detail=f"gflow executable not found at {self.gflow_exe}",
            )
        try:
            # Verified against gflow-cli 0.107.0+: `auth status` takes no -o flag and may probe Flow.
            res = self._run(
                ["auth", "status"],
                timeout=90,
                error_class_on_timeout=ErrorClass.PRE_SUBMIT,
            )
        except ProviderError as exc:
            return AccountStatus(backend=self.name, ready=False, detail=str(exc))

        if res.returncode == 0:
            _cred_res, _cdata, credits_val = self._fetch_credits(timeout=30)
            return AccountStatus(
                backend=self.name,
                ready=True,
                detail="Google Flow session active",
                credits=credits_val,
            )

        combined_lower = f"{res.stdout}\n{res.stderr}".lower()
        no_cookies = any(
            tok in combined_lower
            for tok in ("cookies_present: false", "exists: false", "has no session")
        )
        if not no_cookies:
            cred_res, cdata, credits_val = self._fetch_credits(timeout=60)
            fallback_ok = (
                cred_res is not None
                and cred_res.returncode == 0
                and cdata is not None
                and (
                    cdata.get("authenticated") is True
                    or (
                        cdata.get("status") == "ok"
                        and cdata.get("authenticated") is not False
                        and credits_val is not None
                    )
                )
            )
            if fallback_ok:
                return AccountStatus(
                    backend=self.name,
                    ready=True,
                    detail="Google Flow session active",
                    credits=credits_val,
                )

        reason = _extract_preflight_reason(res.stdout, res.stderr)
        reason_lower = reason.lower()
        is_auth_failure = no_cookies or any(
            tok in reason_lower
            for tok in (
                "no sign-in",
                "not to the flow app",
                "not signed in",
                "has no session",
                "expired",
                "revoked",
                "auth login",
            )
        )
        if is_auth_failure:
            detail = (
                f"Not signed in to Google Flow ({reason}). Run: vf login flow"
                if reason
                else "Not signed in to Google Flow. Run: vf login flow"
            )
        elif reason:
            detail = f"Google Flow check failed (exit {res.returncode}): {reason}"
        else:
            detail = "Not signed in to Google Flow. Run: vf login flow"
        return AccountStatus(
            backend=self.name,
            ready=False,
            detail=detail,
        )

    def image_usage(self, account: str = "default") -> dict[str, Any]:
        """Read 24-hour Flow image usage windows from gflow's local catalog (best-effort)."""
        if not self._exe_exists():
            return {"windows": []}
        args = ["data", "usage", "-o", "json"]
        if account and account != "default":
            args.extend(["--profile", account])
        try:
            res = self._run(
                args,
                timeout=15,
                error_class_on_timeout=ErrorClass.PRE_SUBMIT,
            )
        except Exception:
            return {"windows": []}
        if res.returncode != 0 or not (res.stdout or "").strip():
            return {"windows": []}
        for obj in reversed(_parse_json_objects(res.stdout)):
            if not _is_warning_log_obj(obj) and isinstance(obj.get("windows"), list):
                return obj
        return {"windows": []}

    def _latest_project_id(self, profile_args: list[str] | None = None) -> str | None:
        """Return the most recent existing Flow project ID (used as fallback if new-project UI drifts)."""
        try:
            res = self._run(
                ["project", "list", "-o", "json", *(profile_args or [])],
                timeout=30,
                error_class_on_timeout=ErrorClass.PRE_SUBMIT,
            )
        except Exception:
            return None
        if res.returncode != 0 or not (res.stdout or "").strip():
            return None
        objs = _parse_json_objects(res.stdout)
        for obj in reversed(objs):
            projects = obj.get("projects")
            if isinstance(projects, list):
                for item in projects:
                    if isinstance(item, dict) and item.get("project_id"):
                        return str(item["project_id"])
        return None

    def submit(self, step: StepSpec) -> RemoteRef:
        spec = self.registry.validate(step.model_id, allow_retiring=step.allow_retiring)
        out_ext = ".mp4" if step.step_type.startswith("video.") else ".png"
        out_file = self.work_dir / f"{step.step_id}_{step.name}{out_ext}"
        aspect = str(step.params.get("aspect", "16:9"))
        cli_model = spec.cli_model or step.model_id
        profile_args = ["--profile", step.account] if step.account and step.account != "default" else []

        if step.step_type in ("image.generate", "image.edit", "character.profile"):
            has_refs = bool(step.inputs.get("image") or step.inputs.get("refs"))
            subcmd = "i2i" if has_refs else "t2i"
            args = [
                "image",
                subcmd,
                step.prompt,
                "--model",
                cli_model,
                "--aspect",
                aspect,
                "--out-file",
                str(out_file),
                "-o",
                "json",
                *profile_args,
            ]
            if step.inputs.get("image"):
                args.extend(["--ref", str(step.inputs["image"])])
            for extra_ref in step.inputs.get("refs", []):
                args.extend(["--ref", str(extra_ref)])
        elif step.step_type in ("video.generate", "video.hero"):
            max_credits = str(step.params.get("max_credits", 25))
            if step.inputs.get("image"):
                args = [
                    "video",
                    "i2v",
                    step.prompt,
                    "--initial-frame",
                    str(step.inputs["image"]),
                    "--model",
                    cli_model,
                    "--aspect",
                    aspect,
                    "--max-credits",
                    max_credits,
                    "--out-file",
                    str(out_file),
                    "-o",
                    "json",
                    *profile_args,
                ]
                if step.inputs.get("end_image"):
                    args.extend(["--end-frame", str(step.inputs["end_image"])])
            elif step.inputs.get("refs"):
                args = [
                    "video",
                    "r2v",
                    step.prompt,
                    "--model",
                    cli_model,
                    "--aspect",
                    aspect,
                    "--max-credits",
                    max_credits,
                    "--out-file",
                    str(out_file),
                    "-o",
                    "json",
                    *profile_args,
                ]
                for ref in step.inputs["refs"]:
                    args.extend(["--ref", str(ref)])
            else:
                args = [
                    "video",
                    "t2v",
                    step.prompt,
                    "--model",
                    cli_model,
                    "--aspect",
                    aspect,
                    "--max-credits",
                    max_credits,
                    "--out-file",
                    str(out_file),
                    "-o",
                    "json",
                    *profile_args,
                ]
            if step.params.get("duration"):
                args.extend(["--duration", str(step.params["duration"])])
        else:
            raise ProviderError(
                f"Unsupported Flow step_type '{step.step_type}'",
                error_class=ErrorClass.PRE_SUBMIT,
                charged="no",
            )

        if step.params.get("project"):
            args.extend(["--project", str(step.params["project"])])

        proc = self._run(
            args,
            timeout=600,
            error_class_on_timeout=ErrorClass.POST_SUBMIT,
            charged_on_timeout="maybe" if step.cost_class == "metered" else "no",
        )
        if proc.returncode != 0:
            combined = f"{proc.stdout or ''}\n{proc.stderr or ''}"
            if (
                step.step_type in ("image.generate", "image.edit", "character.profile")
                and "--project" not in args
                and (proc.returncode == 23 or "UiSelectorDriftError" in combined)
                and "new-project button" in combined
            ):
                fallback_pid = self._latest_project_id(profile_args)
                if fallback_pid:
                    proc = self._run(
                        [*args, "--project", fallback_pid],
                        timeout=600,
                        error_class_on_timeout=ErrorClass.POST_SUBMIT,
                        charged_on_timeout="maybe" if step.cost_class == "metered" else "no",
                    )
        if proc.returncode != 0:
            err_cls, charged, summary = _parse_gflow_error(
                proc.returncode,
                proc.stdout,
                proc.stderr,
                cost_class=step.cost_class,
            )
            if err_cls == ErrorClass.QUOTA and step.step_type in (
                "image.generate",
                "image.edit",
                "character.profile",
            ):
                try:
                    usage = self.image_usage(step.account)
                except Exception:
                    usage = None
                hint = format_flow_image_quota_hint(spec.id, usage)
                if hint not in summary:
                    summary = f"{summary} | {hint}"
            raise ProviderError(
                summary,
                error_class=err_cls,
                charged=charged,
            )

        is_video = step.step_type.startswith("video.")
        resolved_out = _resolve_output_path(out_file, is_video=is_video, stdout=proc.stdout)
        meta: dict[str, Any] = {"out_file": str(resolved_out)}
        objs = _parse_json_objects(proc.stdout)
        if objs:
            resp_obj = next(
                (
                    o
                    for o in reversed(objs)
                    if "status" in o or "images" in o or "videos" in o or "video" in o
                ),
                objs[-1],
            )
            meta["response"] = resp_obj
        elif proc.stdout.strip():
            meta["raw_stdout"] = proc.stdout.strip()[:1000]
        return RemoteRef(backend=self.name, ref_id=step.step_id, metadata=meta)

    def _candidate_out_file(self, step: StepSpec) -> Path:
        ext = ".mp4" if step.step_type.startswith("video.") else ".png"
        return self.work_dir / f"{step.step_id}_{step.name}{ext}"

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        is_video = step.step_type.startswith("video.")
        cand = self._candidate_out_file(step)
        if prev_ref and prev_ref.metadata.get("out_file"):
            cand = Path(prev_ref.metadata["out_file"])
        cand = _resolve_output_path(cand, is_video=is_video)
        if cand.is_file():
            try:
                verify_media(cand)
                return RemoteRef(backend=self.name, ref_id=step.step_id, metadata={"out_file": str(cand)})
            except ProviderError:
                pass
        sync_res = self._run(["data", "sync", "--names"], timeout=60)
        cand = _resolve_output_path(cand, is_video=is_video)
        if sync_res.returncode == 0 and cand.is_file():
            try:
                verify_media(cand)
                return RemoteRef(backend=self.name, ref_id=step.step_id, metadata={"out_file": str(cand)})
            except ProviderError:
                return None
        return None

    def poll(self, ref: RemoteRef) -> JobStatus:
        out_file = ref.metadata.get("out_file")
        if out_file:
            p = _resolve_output_path(
                Path(out_file), is_video=Path(out_file).suffix.lower() in _VIDEO_EXTS
            )
            if p.is_file():
                ref.metadata["out_file"] = str(p)
                return JobStatus(state="done", detail="downloaded", outputs=[{"path": str(p)}])
        return JobStatus(state="failed", detail="Expected gflow output file missing")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        out_file = ref.metadata.get("out_file")
        p = (
            _resolve_output_path(
                Path(out_file), is_video=Path(out_file).suffix.lower() in _VIDEO_EXTS
            )
            if out_file
            else None
        )
        if not p or not p.is_file():
            raise ProviderError(
                f"gflow output missing at {out_file}. Run `gflow data sync --names` before retrying.",
                error_class=ErrorClass.POST_SUBMIT,
                charged="maybe",
            )
        ref.metadata["out_file"] = str(p)
        return [p]
