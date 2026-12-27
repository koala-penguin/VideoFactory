"""Credit-safe DAG orchestrator with Cloud-First routing & automatic quota/policy fallback."""

from __future__ import annotations

import math
import random
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .browser_guard import GuardrailViolation, ProfileLock
from .manifest import (
    ProjectManifest,
    build_character_profile_prompt,
    build_character_video_prompt,
    extract_step_dependencies,
    resolve_step_chain,
    topo_sort_steps,
    validate_character_profile_rule,
)
from .models import ModelRegistry, ModelSpec
from .providers.base import ErrorClass, Provider, ProviderError, RemoteRef, StepSpec
from .providers.local_media import (
    assemble_video,
    generate_synthetic_image,
    generate_synthetic_video,
    verify_media,
)
from .state import INFLIGHT_STATES, AssetStore, StateStore, StepState, compute_step_id


@dataclass
class PlannedStep:
    name: str
    step_id: str
    step_type: str
    backend: str
    model_id: str
    cost_tier: str
    cost_class: str
    cached: bool
    provisional: bool
    dependencies: list[str]
    resolved_inputs: dict[str, Any]
    fallback_models: list[str] = field(default_factory=list)


BLOCKED_TERMINAL_STATES: frozenset[str] = frozenset(
    {
        StepState.NEEDS_HUMAN.value,
        StepState.QUOTA_BLOCKED.value,
        StepState.POLICY_BLOCKED.value,
        StepState.FAILED.value,
    }
)

FALLBACK_ELIGIBLE_ERRORS: frozenset[ErrorClass] = frozenset(
    {
        ErrorClass.QUOTA,
        ErrorClass.POLICY,
        ErrorClass.GUARDRAIL,
        ErrorClass.PRE_SUBMIT,
    }
)


# Called before each step with its name and the outputs of the steps finished so far.
ProgressCallback = Callable[[str, dict[str, list[Path]]], None]


def project_run_lock(root: Path, project: str) -> ProfileLock:
    """The lock that keeps one project from running twice in the same workspace."""
    return ProfileLock(Path(root) / ".locks" / f"run_{project}")


def _safe_is_file(val: str) -> bool:
    """Safely check if a string is an existing file without hitting WinError 206 on long text."""
    if not val or "\n" in val or "\r" in val or len(val) > 4096:
        return False
    try:
        return Path(val).is_file()
    except OSError:
        return False


class Orchestrator:
    """Executes VideoFactory manifests with write-ahead intents, fallback chains, and budget caps."""

    def __init__(
        self,
        *,
        workspace_root: Path,
        state_store: StateStore | None = None,
        asset_store: AssetStore | None = None,
        registry: ModelRegistry | None = None,
        providers: dict[str, Provider] | None = None,
        provider_factory: Callable[[str, str], Provider] | None = None,
        jitter_range: tuple[float, float] = (0.0, 0.0),
    ) -> None:
        self.root = Path(workspace_root)
        self.state_store = state_store or StateStore(self.root / "state.sqlite")
        self.asset_store = asset_store or AssetStore(self.root / "assets")
        self.registry = registry or ModelRegistry()
        self.providers: dict[str, Provider] = dict(providers or {})
        self.provider_factory = provider_factory
        self.jitter_range = jitter_range
        self._comfy_lock = threading.Lock()
        self._browser_locks: dict[str, threading.Lock] = {}

    def _lane_lock(self, key: str) -> threading.Lock:
        if key not in self._browser_locks:
            self._browser_locks[key] = threading.Lock()
        return self._browser_locks[key]

    def _get_provider(self, backend: str, account: str) -> Provider:
        if self.provider_factory is not None:
            return self.provider_factory(backend, account)
        prov = self.providers.get(backend)
        if prov is None:
            raise ProviderError(
                f"No provider registered for backend '{backend}'",
                error_class=ErrorClass.PRE_SUBMIT,
                charged="no",
            )
        return prov

    @staticmethod
    def _resolve_inputs(
        raw_inputs: dict[str, Any],
        step_outputs: dict[str, list[Path]],
        *,
        allow_unresolved: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any], bool]:
        """Resolve step:<name>[.<idx>] references and return (resolved, hashes, has_unresolved)."""
        has_unresolved = False

        def _walk(val: Any) -> tuple[Any, Any]:
            nonlocal has_unresolved
            if isinstance(val, str) and val.startswith("step:"):
                ref = val[5:]
                if "." in ref:
                    sname, idx_str = ref.split(".", 1)
                    try:
                        idx = int(idx_str)
                    except ValueError as exc:
                        raise ProviderError(
                            f"Invalid step reference index in '{val}'",
                            error_class=ErrorClass.PRE_SUBMIT,
                        ) from exc
                else:
                    sname, idx = ref, 0
                paths = step_outputs.get(sname) or []
                if idx < 0 or idx >= len(paths):
                    if allow_unresolved:
                        has_unresolved = True
                        return val, val
                    raise ProviderError(
                        f"Unresolved step input reference '{val}'",
                        error_class=ErrorClass.PRE_SUBMIT,
                    )
                p = paths[idx]
                h = AssetStore.sha256_file(p) if _safe_is_file(str(p)) else str(p)
                return str(p), h
            if isinstance(val, list):
                res_list, hash_list = [], []
                for v in val:
                    rv, hv = _walk(v)
                    res_list.append(rv)
                    hash_list.append(hv)
                return res_list, hash_list
            if isinstance(val, dict):
                res_dict, hash_dict = {}, {}
                for k, v in val.items():
                    rv, hv = _walk(v)
                    res_dict[k] = rv
                    hash_dict[k] = hv
                return res_dict, hash_dict
            if isinstance(val, str) and _safe_is_file(val):
                return val, AssetStore.sha256_file(Path(val))
            return val, val

        resolved, structured_hashes = _walk(raw_inputs)
        return resolved, structured_hashes, has_unresolved

    def plan(self, manifest: ProjectManifest) -> list[PlannedStep]:
        validate_character_profile_rule(manifest)
        ordered = topo_sort_steps(manifest.steps)
        step_outputs: dict[str, list[Path]] = {}
        planned: list[PlannedStep] = []
        mode = manifest.effective_routing_mode

        for step in ordered:
            chain = resolve_step_chain(step, self.registry, routing_mode=mode)
            resolved_inputs, input_hashes, provisional = self._resolve_inputs(
                step.inputs, step_outputs, allow_unresolved=True
            )

            chosen = chain[0]
            chosen_sid = compute_step_id(
                step_type=step.type,
                backend=chosen.backend,
                model_id=chosen.id,
                params=step.params,
                prompt_normalized=step.prompt,
                input_asset_hashes=input_hashes,
            )
            cached = False
            if not provisional:
                for cand in chain:
                    cand_sid = compute_step_id(
                        step_type=step.type,
                        backend=cand.backend,
                        model_id=cand.id,
                        params=step.params,
                        prompt_normalized=step.prompt,
                        input_asset_hashes=input_hashes,
                    )
                    row = self.state_store.get_step(cand_sid)
                    if (
                        row
                        and row["state"] == StepState.DONE.value
                        and row["output_paths"]
                        and all(_safe_is_file(p) for p in row["output_paths"])
                    ):
                        chosen = cand
                        chosen_sid = cand_sid
                        cached = True
                        step_outputs[step.name] = [Path(p) for p in row["output_paths"]]
                        break

            cost_class = step.cost_class or chosen.cost_class
            planned.append(
                PlannedStep(
                    name=step.name,
                    step_id=chosen_sid,
                    step_type=step.type,
                    backend=chosen.backend,
                    model_id=chosen.id,
                    cost_tier=chosen.cost_tier,
                    cost_class=cost_class,
                    cached=cached,
                    provisional=provisional,
                    dependencies=extract_step_dependencies(step),
                    resolved_inputs=resolved_inputs,
                    fallback_models=[m.id for m in chain if m.id != chosen.id],
                )
            )
        return planned

    @staticmethod
    def _serialize_remote_ref(backend: str, step_id: str, raw_ref: str | None) -> str | None:
        if not raw_ref:
            return None
        try:
            RemoteRef.deserialize(raw_ref)
            return raw_ref
        except Exception:
            return RemoteRef(backend=backend, ref_id=step_id, url=raw_ref).serialize()

    def _refund_unspent(
        self,
        *,
        step_id: str,
        backend: str,
        account: str,
        metered: bool,
        est_credits: float,
    ) -> None:
        if metered:
            self.state_store.decrement_paid_attempts(step_id)
        self.state_store.refund_spend(
            backend, account, attempts_delta=1, credits_delta=est_credits
        )

    def _classify_and_record_error(
        self,
        *,
        step_id: str,
        backend: str,
        account: str,
        metered: bool,
        est_credits: float = 0.0,
        post_submit: bool = False,
        exc: Exception,
    ) -> ProviderError:
        if isinstance(exc, ProviderError):
            err = exc
        elif isinstance(exc, GuardrailViolation):
            err = ProviderError(str(exc), error_class=ErrorClass.GUARDRAIL, charged="no")
        elif isinstance(exc, TimeoutError):
            err = ProviderError(
                str(exc),
                error_class=ErrorClass.POST_SUBMIT,
                charged="maybe" if metered else "no",
            )
        else:
            err = ProviderError(
                f"{type(exc).__name__}: {exc}",
                error_class=ErrorClass.POST_SUBMIT,
                charged="maybe" if metered else "no",
            )

        serialized_ref = self._serialize_remote_ref(backend, step_id, err.remote_ref)
        may_charge = metered or err.charged in ("yes", "maybe")

        if not post_submit and err.error_class == ErrorClass.PRE_SUBMIT and err.charged == "no":
            self._refund_unspent(
                step_id=step_id, backend=backend, account=account, metered=metered, est_credits=est_credits
            )
            self.state_store.transition_state(
                step_id, StepState.RETRYABLE, error={"message": str(err)}
            )
        elif not post_submit and err.error_class == ErrorClass.PRE_SUBMIT:
            self.state_store.transition_state(
                step_id,
                StepState.UNKNOWN_SUBMIT,
                remote_ref=serialized_ref,
                error={"message": str(err), "charged": err.charged},
            )
        elif err.error_class == ErrorClass.QUOTA:
            if not post_submit and err.charged == "no":
                self._refund_unspent(
                    step_id=step_id, backend=backend, account=account, metered=metered, est_credits=est_credits
                )
            self.state_store.transition_state(
                step_id, StepState.QUOTA_BLOCKED, error={"message": str(err)}
            )
        elif err.error_class == ErrorClass.POLICY:
            if not post_submit and err.charged == "no":
                self._refund_unspent(
                    step_id=step_id, backend=backend, account=account, metered=metered, est_credits=est_credits
                )
            self.state_store.transition_state(
                step_id, StepState.POLICY_BLOCKED, error={"message": str(err)}
            )
        elif err.error_class == ErrorClass.GUARDRAIL:
            if not post_submit and err.charged == "no":
                self._refund_unspent(
                    step_id=step_id, backend=backend, account=account, metered=metered, est_credits=est_credits
                )
            self.state_store.transition_state(
                step_id, StepState.FAILED, error={"message": str(err)}
            )
        else:
            target_state = (
                StepState.UNKNOWN_SUBMIT
                if (may_charge or post_submit)
                else StepState.FAILED
            )
            self.state_store.transition_state(
                step_id,
                target_state,
                remote_ref=serialized_ref,
                error={"message": str(err), "charged": err.charged},
            )
        return err

    def run(
        self, manifest: ProjectManifest, *, on_progress: ProgressCallback | None = None
    ) -> dict[str, list[Path]]:
        validate_character_profile_rule(manifest)
        with project_run_lock(self.root, manifest.name):
            return self._run_locked(manifest, on_progress)

    def _run_locked(
        self, manifest: ProjectManifest, on_progress: ProgressCallback | None = None
    ) -> dict[str, list[Path]]:
        self.state_store.recover_inflight_to_unknown(manifest.name)
        ordered = topo_sort_steps(manifest.steps)
        step_outputs: dict[str, list[Path]] = {}
        mode = manifest.effective_routing_mode

        for step in ordered:
            if on_progress is not None:
                on_progress(step.name, step_outputs)
            chain = resolve_step_chain(step, self.registry, routing_mode=mode)
            resolved_inputs, input_hashes, _ = self._resolve_inputs(
                step.inputs, step_outputs, allow_unresolved=False
            )

            # Pre-flight sweep across all candidates: check in-flight/UNKNOWN_SUBMIT first, then DONE cache hits.
            cand_sids: list[tuple[ModelSpec, str, dict[str, Any] | None]] = []
            reconcile_target: tuple[ModelSpec, str, dict[str, Any]] | None = None
            cached_outputs: list[Path] | None = None

            for cand in chain:
                sid = compute_step_id(
                    step_type=step.type,
                    backend=cand.backend,
                    model_id=cand.id,
                    params=step.params,
                    prompt_normalized=step.prompt,
                    input_asset_hashes=input_hashes,
                )
                row = self.state_store.get_step(sid)
                if row and row["state"] in INFLIGHT_STATES:
                    self.state_store.transition_state(sid, StepState.UNKNOWN_SUBMIT)
                    row = self.state_store.get_step(sid)
                cand_sids.append((cand, sid, row))
                if row and row["state"] == StepState.UNKNOWN_SUBMIT.value and reconcile_target is None:
                    reconcile_target = (cand, sid, row)
                if (
                    cached_outputs is None
                    and row
                    and row["state"] == StepState.DONE.value
                    and row["output_paths"]
                    and all(_safe_is_file(p) for p in row["output_paths"])
                ):
                    cached_outputs = [Path(p) for p in row["output_paths"]]

            if reconcile_target is not None:
                rec_spec, rec_sid, rec_row = reconcile_target
                out_paths = self._reconcile_and_finish(
                    manifest=manifest,
                    step=step,
                    spec=rec_spec,
                    sid=rec_sid,
                    row=rec_row,
                    resolved_inputs=resolved_inputs,
                )
                step_outputs[step.name] = out_paths
                continue

            if cached_outputs is not None:
                step_outputs[step.name] = cached_outputs
                continue

            # Execute ordered candidate chain with automatic quota/policy fallback.
            skipped_backends: set[str] = set()
            last_error: ProviderError | None = None
            succeeded = False

            for idx, (spec, sid, existing_row) in enumerate(cand_sids):
                has_more = any(
                    c.backend not in skipped_backends
                    for c, _, _ in cand_sids[idx + 1 :]
                )
                if spec.backend in skipped_backends:
                    continue

                cost_class = step.cost_class or spec.cost_class
                metered = cost_class == "metered"
                est_credits = (
                    float(step.params.get("estimated_credits", step.params.get("max_credits", 25.0)))
                    if metered
                    else 0.0
                )

                # Local built-in steps (FFmpeg assemble / synthetic offline media)
                if spec.backend == "local":
                    self.state_store.upsert_step(
                        step_id=sid,
                        project=manifest.name,
                        name=step.name,
                        step_type=step.type,
                        backend=spec.backend,
                        model_id=spec.id,
                        cost_class=cost_class,
                    )
                    step_spec = StepSpec(
                        step_id=sid,
                        name=step.name,
                        step_type=step.type,
                        backend=spec.backend,
                        model_id=spec.id,
                        prompt=step.prompt,
                        inputs=resolved_inputs,
                        params=step.params,
                        cost_class=cost_class,
                        account=manifest.account,
                        allow_retiring=step.allow_retiring,
                    )
                    try:
                        out_files = self._run_local_step(step_spec)
                        stored_paths, stored_hashes = self._store_and_verify(
                            out_files, step_id=sid, backend="local", remote_ref=None
                        )
                        self.state_store.transition_state(
                            sid, StepState.DONE, output_paths=stored_paths, asset_hashes=stored_hashes
                        )
                        step_outputs[step.name] = [Path(p) for p in stored_paths]
                        succeeded = True
                        break
                    except Exception as exc:
                        raise self._classify_and_record_error(
                            step_id=sid,
                            backend="local",
                            account=manifest.account,
                            metered=False,
                            post_submit=False,
                            exc=exc,
                        ) from exc

                # Check provider availability
                try:
                    provider = self._get_provider(spec.backend, manifest.account)
                except ProviderError as exc:
                    last_error = exc
                    if has_more:
                        skipped_backends.add(spec.backend)
                        continue
                    raise

                # Check circuit breaker
                broken, reason = self.state_store.is_circuit_broken(spec.backend)
                if broken:
                    last_error = ProviderError(
                        f"Backend '{spec.backend}' circuit breaker is DISABLED: {reason}",
                        error_class=ErrorClass.GUARDRAIL,
                        charged="no",
                    )
                    skipped_backends.add(spec.backend)
                    if has_more:
                        continue
                    raise last_error

                # Check previously recorded terminal/blocked states on this candidate
                if existing_row and existing_row["state"] in BLOCKED_TERMINAL_STATES:
                    err_msg = (existing_row.get("error") or {}).get("message", "manual intervention required")
                    if (
                        existing_row["state"] in (StepState.QUOTA_BLOCKED.value, StepState.POLICY_BLOCKED.value)
                        and has_more
                    ):
                        last_error = ProviderError(
                            f"Candidate '{spec.id}' previously blocked ({existing_row['state']}: {err_msg})",
                            error_class=ErrorClass.QUOTA
                            if existing_row["state"] == StepState.QUOTA_BLOCKED.value
                            else ErrorClass.POLICY,
                            charged="no",
                        )
                        if existing_row["state"] == StepState.POLICY_BLOCKED.value:
                            skipped_backends.add(spec.backend)
                        continue
                    raise ProviderError(
                        f"Step '{step.name}' ({sid}) is in {existing_row['state']} ({err_msg}); "
                        f"refusing automatic resubmit (use `vf reset-step {sid}` after resolving).",
                        error_class=ErrorClass.POST_SUBMIT,
                        charged="no",
                    )

                row = self.state_store.upsert_step(
                    step_id=sid,
                    project=manifest.name,
                    name=step.name,
                    step_type=step.type,
                    backend=spec.backend,
                    model_id=spec.id,
                    cost_class=cost_class,
                )

                if metered and int(row["paid_attempts"]) >= step.max_paid_attempts:
                    last_error = ProviderError(
                        f"Step '{step.name}' ({spec.id}) reached max_paid_attempts ({step.max_paid_attempts}).",
                        error_class=ErrorClass.QUOTA,
                        charged="no",
                    )
                    if has_more:
                        continue
                    self.state_store.transition_state(
                        sid,
                        StepState.NEEDS_HUMAN,
                        error={"message": f"Reached max_paid_attempts={step.max_paid_attempts}"},
                    )
                    raise last_error

                effective_prompt = self._effective_step_prompt(step)
                effective_params = (
                    {"aspect": "16:9", **step.params}
                    if step.type == "character.profile"
                    else step.params
                )
                step_spec = StepSpec(
                    step_id=sid,
                    name=step.name,
                    step_type=step.type,
                    backend=spec.backend,
                    model_id=spec.id,
                    prompt=effective_prompt,
                    inputs=resolved_inputs,
                    params=effective_params,
                    cost_class=cost_class,
                    account=manifest.account,
                    allow_retiring=step.allow_retiring,
                )

                lane_lock = (
                    self._comfy_lock
                    if spec.backend == "comfyui"
                    else self._lane_lock(f"{spec.backend}:{manifest.account}")
                )
                budget_cfg = manifest.daily_budgets.get(spec.backend)

                if self.jitter_range[1] > 0 and spec.backend in ("flow", "gemini_web", "chatgpt_web"):
                    time.sleep(random.uniform(*self.jitter_range))

                try:
                    with lane_lock:
                        if budget_cfg:
                            ok, msg = self.state_store.reserve_budget(
                                spec.backend,
                                manifest.account,
                                max_attempts=budget_cfg.max_attempts,
                                max_credits=budget_cfg.max_credits,
                                estimated_credits=est_credits,
                                metered=metered,
                            )
                            if not ok:
                                self.state_store.transition_state(
                                    sid, StepState.QUOTA_BLOCKED, error={"message": msg}
                                )
                                raise ProviderError(msg, error_class=ErrorClass.QUOTA, charged="no")
                        else:
                            self.state_store.record_spend(
                                spec.backend,
                                manifest.account,
                                attempts_delta=1,
                                credits_delta=est_credits,
                            )
                        self.state_store.record_submit_intent(sid, metered=metered)
                        try:
                            ref = provider.submit(step_spec)
                        except Exception as exc:
                            raise self._classify_and_record_error(
                                step_id=sid,
                                backend=spec.backend,
                                account=manifest.account,
                                metered=metered,
                                est_credits=est_credits,
                                post_submit=False,
                                exc=exc,
                            ) from exc
                        self.state_store.transition_state(
                            sid, StepState.SUBMITTED, remote_ref=ref.serialize()
                        )
                except ProviderError as err:
                    last_error = err
                    if err.error_class in (ErrorClass.POLICY, ErrorClass.GUARDRAIL):
                        skipped_backends.add(spec.backend)
                    remaining = any(
                        c.backend not in skipped_backends
                        for c, _, _ in cand_sids[idx + 1 :]
                    )
                    can_fallback = (
                        remaining
                        and err.charged == "no"
                        and err.error_class in FALLBACK_ELIGIBLE_ERRORS
                    )
                    if can_fallback:
                        continue
                    raise

                # Once submit() succeeded, poll -> download -> verify -> DONE (never falls back)
                step_outputs[step.name] = self._poll_download_verify(
                    manifest=manifest,
                    step=step,
                    spec=spec,
                    sid=sid,
                    provider=provider,
                    ref=ref,
                    metered=metered,
                    est_credits=est_credits,
                )
                succeeded = True
                break

            if not succeeded:
                if last_error is not None:
                    raise last_error
                raise ProviderError(
                    f"All routing candidates exhausted for step '{step.name}'",
                    error_class=ErrorClass.QUOTA,
                    charged="no",
                )

        return step_outputs

    @staticmethod
    def _effective_step_prompt(step: Any) -> str:
        """Apply turnaround framing and explicit fictional declaration to character steps."""
        if step.type == "character.profile":
            return build_character_profile_prompt(step.prompt)
        has_char = step.has_character or bool(step.params.get("has_character"))
        if has_char and step.type in ("video.generate", "video.hero"):
            return build_character_video_prompt(step.prompt)
        return step.prompt

    def _reconcile_and_finish(
        self,
        *,
        manifest: ProjectManifest,
        step: Any,
        spec: ModelSpec,
        sid: str,
        row: dict[str, Any],
        resolved_inputs: dict[str, Any],
    ) -> list[Path]:
        cost_class = step.cost_class or spec.cost_class
        metered = cost_class == "metered"
        est_credits = (
            float(step.params.get("estimated_credits", step.params.get("max_credits", 25.0)))
            if metered
            else 0.0
        )
        provider = self._get_provider(spec.backend, manifest.account)
        step_spec = StepSpec(
            step_id=sid,
            name=step.name,
            step_type=step.type,
            backend=spec.backend,
            model_id=spec.id,
            prompt=self._effective_step_prompt(step),
            inputs=resolved_inputs,
            params=step.params,
            cost_class=cost_class,
            account=manifest.account,
            allow_retiring=step.allow_retiring,
        )
        lane_lock = (
            self._comfy_lock
            if spec.backend == "comfyui"
            else self._lane_lock(f"{spec.backend}:{manifest.account}")
        )
        with lane_lock:
            try:
                prev_ref = (
                    RemoteRef.deserialize(row["remote_ref"]) if row.get("remote_ref") else None
                )
                reconciled = provider.reconcile(step_spec, prev_ref)
            except Exception as exc:
                self.state_store.transition_state(
                    sid, StepState.NEEDS_HUMAN, error={"message": f"Reconcile failed: {exc}"}
                )
                raise ProviderError(
                    f"Step '{step.name}' ({sid}) reconciliation failed: {exc}",
                    error_class=ErrorClass.POST_SUBMIT,
                    charged="maybe",
                ) from exc

            if reconciled is None:
                self.state_store.transition_state(
                    sid,
                    StepState.NEEDS_HUMAN,
                    error={"message": "Crash during submit; reconciliation returned None."},
                )
                raise ProviderError(
                    f"Step '{step.name}' ({sid}) requires human reconciliation (UNKNOWN_SUBMIT).",
                    error_class=ErrorClass.POST_SUBMIT,
                    charged="maybe",
                )
            ref = reconciled
            self.state_store.transition_state(
                sid, StepState.SUBMITTED, remote_ref=ref.serialize()
            )

        return self._poll_download_verify(
            manifest=manifest,
            step=step,
            spec=spec,
            sid=sid,
            provider=provider,
            ref=ref,
            metered=metered,
            est_credits=est_credits,
        )

    def _poll_download_verify(
        self,
        *,
        manifest: ProjectManifest,
        step: Any,
        spec: ModelSpec,
        sid: str,
        provider: Provider,
        ref: RemoteRef,
        metered: bool,
        est_credits: float,
    ) -> list[Path]:
        try:
            self.state_store.transition_state(sid, StepState.RUNNING)
            timeout_s = int(step.params.get("poll_timeout_s", 600))
            deadline = time.monotonic() + timeout_s
            while True:
                status = provider.poll(ref)
                if status.state == "done":
                    break
                if status.state == "failed":
                    raise ProviderError(
                        f"Step '{step.name}' failed: {status.detail}",
                        error_class=ErrorClass.POST_SUBMIT,
                        charged="maybe" if metered else "no",
                        remote_ref=ref.url,
                    )
                if time.monotonic() > deadline:
                    raise ProviderError(
                        f"Timed out polling step '{step.name}'",
                        error_class=ErrorClass.POST_SUBMIT,
                        charged="maybe" if metered else "no",
                        remote_ref=ref.url,
                    )
                time.sleep(2.0)

            self.state_store.transition_state(sid, StepState.DOWNLOADING)
            dl_dir = self.root / "outputs" / manifest.name / step.name
            raw_files = provider.download(ref, dl_dir)

            self.state_store.transition_state(sid, StepState.VERIFYING)
            stored_paths, stored_hashes = self._store_and_verify(
                raw_files, step_id=sid, backend=spec.backend, remote_ref=ref.ref_id
            )
            self.state_store.transition_state(
                sid,
                StepState.DONE,
                output_paths=stored_paths,
                asset_hashes=stored_hashes,
            )
            return [Path(p) for p in stored_paths]
        except Exception as exc:
            raise self._classify_and_record_error(
                step_id=sid,
                backend=spec.backend,
                account=manifest.account,
                metered=metered,
                est_credits=est_credits,
                post_submit=True,
                exc=exc,
            ) from exc

    def _store_and_verify(
        self,
        raw_files: list[Path],
        *,
        step_id: str,
        backend: str,
        remote_ref: str | None,
    ) -> tuple[list[str], list[str]]:
        stored_paths: list[str] = []
        stored_hashes: list[str] = []
        for fpath in raw_files:
            verify_media(fpath)
            stored, digest = self.asset_store.ingest_file(
                fpath, step_id=step_id, backend=backend, remote_ref=remote_ref
            )
            stored_paths.append(str(stored))
            stored_hashes.append(digest)
        return stored_paths, stored_hashes

    def _run_local_step(self, step: StepSpec) -> list[Path]:
        out_dir = self.root / "outputs" / "local"
        out_dir.mkdir(parents=True, exist_ok=True)
        if step.step_type == "video.assemble":
            clips_raw = step.inputs.get("clips") or []
            clips = [Path(c) for c in clips_raw]
            vo = Path(step.inputs["voiceover"]) if step.inputs.get("voiceover") else None
            bgm = Path(step.inputs["music"]) if step.inputs.get("music") else None
            out = out_dir / f"{step.step_id}_{step.name}.mp4"
            assemble_video(
                clips,
                out,
                voiceover_path=vo,
                music_path=bgm,
                music_volume=float(step.params.get("music_volume", 0.18)),
                width=int(step.params.get("width", 1920)),
                height=int(step.params.get("height", 1080)),
                fps=int(step.params.get("fps", 30)),
            )
            return [out]
        if step.step_type == "video.synthetic":
            out = out_dir / f"{step.step_id}_{step.name}.mp4"
            p = step.params
            generate_synthetic_video(
                out,
                pattern=str(p.get("pattern", "testsrc2")),
                duration=p.get("duration", 3.0),
                width=p.get("width", 1280),
                height=p.get("height", 720),
                fps=p.get("fps", 30),
                tone_hz=p.get("tone_hz", 440.0),
                color=str(p.get("color", "black")),
            )
            return [out]
        if step.step_type == "image.synthetic":
            out = out_dir / f"{step.step_id}_{step.name}.png"
            p = step.params
            generate_synthetic_image(
                out,
                width=p.get("width", 1280),
                height=p.get("height", 720),
                color_a=str(p.get("color_a", "#1B2A4A")),
                color_b=str(p.get("color_b", "#F2A65A")),
                direction=str(p.get("direction", "horizontal")),
            )
            return [out]
        if step.step_type == "video.subtitle":
            return self._run_subtitle_step(step, out_dir)
        raise ProviderError(
            f"Unsupported local step_type '{step.step_type}'",
            error_class=ErrorClass.PRE_SUBMIT,
        )

    @staticmethod
    def _run_subtitle_step(step: StepSpec, out_dir: Path) -> list[Path]:
        """Burn subtitles into ``inputs.video``; returns the MP4 and a sidecar SRT of the cues.

        Subtitles come from ``inputs.subtitles`` (an .srt/.ass/.vtt file, a .csv/.tsv dialogue sheet
        whose text column ``params.sheet_column`` / ``sheet_column_top`` can pick, or a ``step:``
        output) or from an inline ``params.script`` written like a ``vf subtitle build`` script
        (one line per subtitle, ``#`` comments, ``@at`` and ``@title`` directives), never both. An
        optional second language (``inputs.subtitles_top`` or ``params.script_top``) is shown
        top-centre. ``params.mode: soft`` adds selectable MKV tracks (``params.lang``/``lang_top``)
        instead of burning. ``params.rewrap`` (``true`` or ``max_width``/``max_lines``) re-breaks lines
        that are too wide with :func:`~videofactory.subtitles.rewrap_cues`, and ``params.fix`` (``true``
        or ``gap``/``min_duration``/``max_cps``/``min_gap``) runs
        :func:`~videofactory.subtitles.fix_cues` on each language first. ``params.lint`` (``true``
        or a mapping of ``vf subtitle check`` limits) stops the step before FFmpeg when the cues
        overlap or break a limit.
        """
        from .subtitle_burn import BurnError, burn_subtitles, iso639_2, mux_subtitles
        from .subtitles import (
            SHEET_SUFFIXES,
            SubtitleError,
            fix_cues,
            lint_cues,
            merge_dual,
            parse_script,
            parse_sheet,
            read_subtitles,
            rewrap_cues,
            write_subtitles,
        )

        p = step.params

        def _bad(msg: str) -> ProviderError:
            return ProviderError(
                f"Step '{step.name}': {msg}", error_class=ErrorClass.PRE_SUBMIT, charged="no"
            )

        video = step.inputs.get("video")
        if not isinstance(video, str) or not video:
            raise _bad("inputs.video must name a video file or step output")
        timing_keys = ("cps", "min_duration", "max_duration", "gap", "max_width", "max_lines")
        for key in ("start", "title_duration", "cps", "min_duration", "max_duration", "gap"):
            val = p.get(key)
            if val is not None and (
                isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val)
            ):
                raise _bad(f"params.{key} must be a number of seconds" if key != "cps" else "params.cps must be a number")
        for key in ("max_width", "max_lines"):
            val = p.get(key)
            if val is not None and (isinstance(val, bool) or not isinstance(val, int)):
                raise _bad(f"params.{key} must be a whole number")

        def _load(subs_key: str, script_key: str, label: str, *, required: bool) -> list[Any] | None:
            subs_in = step.inputs.get(subs_key)
            script = p.get(script_key)
            if subs_in is None and script is None and not required:
                return None
            if (subs_in is None) == (script is None):
                raise _bad(f"give exactly one of inputs.{subs_key} or params.{script_key}")
            try:
                if script is not None:
                    if not isinstance(script, str):
                        raise _bad(f"params.{script_key} must be text")
                    timing = {k: p[k] for k in timing_keys if k in p}
                    return parse_script(
                        script,
                        start=float(p.get("start", 0.0)),
                        title_duration=float(p.get("title_duration", 3.0)),
                        **timing,
                    )
                suffix = Path(subs_in).suffix.lower() if isinstance(subs_in, str) else ""
                if suffix in SHEET_SUFFIXES:
                    timing = {k: p[k] for k in timing_keys if k in p}
                    column_key = "sheet_column" if subs_key == "subtitles" else "sheet_column_top"
                    column = p.get(column_key, "text")
                    if not isinstance(column, str):
                        raise _bad(f"params.{column_key} must be a column name, e.g. translation")
                    return parse_sheet(
                        Path(subs_in).read_text(encoding="utf-8-sig"),
                        SHEET_SUFFIXES[suffix],
                        column,
                        start=float(p.get("start", 0.0)),
                        title_duration=float(p.get("title_duration", 3.0)),
                        **timing,
                    )
                if suffix not in (".srt", ".ass", ".vtt"):
                    raise _bad(f"inputs.{subs_key} must be an .srt, .ass or .vtt file, or a .csv/.tsv dialogue sheet")
                return read_subtitles(Path(subs_in))
            except (SubtitleError, TypeError, ValueError, OSError) as exc:
                if isinstance(exc, ProviderError):
                    raise
                raise _bad(f"bad {label}: {exc}") from exc

        cues = _load("subtitles", "script", "subtitles", required=True) or []
        if not cues:
            raise _bad("no subtitle lines")
        primary = cues
        top = _load("subtitles_top", "script_top", "second-language subtitles", required=False)
        if top is not None and not top:
            raise _bad("no subtitle lines in the second language")
        rewrap = p.get("rewrap", False)
        if rewrap is not False and rewrap is not None:
            if rewrap is True:
                rewrap = {}
            if not isinstance(rewrap, dict) or set(rewrap) - {"max_width", "max_lines"} or any(
                isinstance(v, bool) or not isinstance(v, int) for v in rewrap.values()
            ):
                raise _bad("params.rewrap must be true or a mapping of max_width and max_lines (whole numbers)")
            try:
                primary = rewrap_cues(primary, **rewrap)
                top = None if top is None else rewrap_cues(top, **rewrap)
            except SubtitleError as exc:
                raise _bad(f"bad params.rewrap: {exc}") from exc
            cues = primary
        fix = p.get("fix", False)
        if fix is not False and fix is not None:
            if fix is True:
                fix = {}
            if not isinstance(fix, dict) or set(fix) - {"gap", "min_duration", "max_cps", "min_gap"}:
                raise _bad("params.fix must be true or a mapping of gap, min_duration, max_cps and min_gap")
            limits = {k: (v if k == "gap" or v != 0 else None) for k, v in fix.items()}
            try:
                primary = fix_cues(primary, **limits)[0]
                top = None if top is None else fix_cues(top, **limits)[0]
            except (SubtitleError, TypeError) as exc:
                raise _bad(f"bad params.fix: {exc}") from exc
            cues = primary
        if top is not None:
            cues = merge_dual(primary, top)
        mode = p.get("mode", "burn")
        if mode not in ("burn", "soft"):
            raise _bad("params.mode must be 'burn' or 'soft'")
        langs: list[str] = []
        if mode == "soft":
            wanted = [("lang", True), ("lang_top", top is not None)]
            for key, needed in wanted:
                if not needed:
                    continue
                value = p.get(key)
                if not isinstance(value, str):
                    raise _bad(f"params.{key} is needed for soft subtitles (e.g. ko, en, jpn)")
                try:
                    langs.append(iso639_2(value))
                except BurnError as exc:
                    raise _bad(f"params.{key}: {exc}") from exc
        lint = p.get("lint", False)
        if lint is not False and lint is not None:
            if lint is True:
                lint = {}
            if not isinstance(lint, dict):
                raise _bad("params.lint must be true or a mapping of limits")
            # Lint each language on its own, so cue numbers match that language's script or file.
            tracks = [(primary, None)] if top is None else [
                (primary, p.get("lang") if isinstance(p.get("lang"), str) else "bottom"),
                (top, p.get("lang_top") if isinstance(p.get("lang_top"), str) else "top"),
            ]
            problems: list[str] = []
            try:
                for track, label in tracks:
                    found = lint_cues(track, **lint)
                    problems += found if label is None else [f"{label}: {problem}" for problem in found]
            except (SubtitleError, TypeError) as exc:
                raise _bad(f"bad params.lint: {exc}") from exc
            if problems:
                shown = "; ".join(problems[:5]) + (f" (+{len(problems) - 5} more)" if len(problems) > 5 else "")
                raise _bad(f"subtitles fail the lint check: {shown}")
        font_size = p.get("font_size")
        crf = p.get("crf", 18)
        for key, val in (("font_size", font_size), ("crf", crf)):
            if val is not None and (isinstance(val, bool) or not isinstance(val, int)):
                raise _bad(f"params.{key} must be a whole number")
        if font_size is not None and font_size <= 0:
            raise _bad("params.font_size must be positive")

        stem = f"{step.step_id}_{step.name}"
        srt = out_dir / f"{stem}.srt"
        write_subtitles(cues, srt)
        if mode == "soft":
            track_files = [out_dir / f"{stem}.track0.ass"]
            write_subtitles(primary, track_files[0])
            if top is not None:
                track_files.append(out_dir / f"{stem}.track1.ass")
                write_subtitles(top, track_files[1])
            out = out_dir / f"{stem}.mkv"
            try:
                mux_subtitles(Path(video), list(zip(track_files, langs, strict=True)), out)
            except BurnError as exc:
                raise _bad(str(exc)) from exc
            finally:
                for f in track_files:
                    f.unlink(missing_ok=True)
            return [out, srt]
        ass = out_dir / f"{stem}.ass"
        write_subtitles(cues, ass)
        out = out_dir / f"{stem}.mp4"
        try:
            burn_subtitles(
                Path(video),
                ass,
                out,
                font=str(p.get("font", "Arial")),
                font_size=font_size,
                crf=crf,
                preset=str(p.get("preset", "medium")),
            )
        except BurnError as exc:
            raise _bad(str(exc)) from exc
        finally:
            ass.unlink(missing_ok=True)
        return [out, srt]
