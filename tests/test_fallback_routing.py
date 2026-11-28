"""Tests for Cloud-First automatic quota/policy fallback and credit-safety invariants."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from videofactory.manifest import DailyBudgetConfig, ProjectManifest, StepManifest
from videofactory.orchestrator import Orchestrator
from videofactory.providers.base import (
    AccountStatus,
    ErrorClass,
    JobStatus,
    ProviderError,
    RemoteRef,
    StepSpec,
)
from videofactory.state import StateStore, StepState, compute_step_id


class _StubProvider:
    def __init__(
        self,
        name: str,
        *,
        out_dir: Path,
        error: ProviderError | None = None,
        is_video: bool = False,
        reconcile_ok: bool = False,
    ) -> None:
        self.name = name
        self.out_dir = out_dir
        self.error = error
        self.is_video = is_video
        self.reconcile_ok = reconcile_ok
        self.submit_calls: list[str] = []
        self.reconcile_calls: int = 0

    def preflight(self) -> AccountStatus:
        return AccountStatus(backend=self.name, ready=True, detail="ok")

    def submit(self, step: StepSpec) -> RemoteRef:
        self.submit_calls.append(step.model_id)
        if self.error is not None:
            raise self.error
        out_file = self.out_dir / f"{self.name}_{step.step_id}.png"
        out_file.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (64, 64), color=(30, 180, 90)).save(out_file)
        return RemoteRef(backend=self.name, ref_id=f"ref-{self.name}", metadata={"out_file": str(out_file)})

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        self.reconcile_calls += 1
        if self.reconcile_ok:
            out_file = self.out_dir / f"{self.name}_{step.step_id}_rec.png"
            out_file.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (64, 64), color=(10, 20, 200)).save(out_file)
            return RemoteRef(backend=self.name, ref_id="rec-1", metadata={"out_file": str(out_file)})
        return None

    def poll(self, ref: RemoteRef) -> JobStatus:
        return JobStatus(state="done")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        return [Path(ref.metadata["out_file"])]


def test_cloud_to_cloud_fallback_on_quota_refunds_primary(tmp_path: Path) -> None:
    db = StateStore(tmp_path / "state.sqlite")
    flow = _StubProvider(
        "flow",
        out_dir=tmp_path,
        error=ProviderError("daily image quota hit", error_class=ErrorClass.QUOTA, charged="no"),
    )
    chatgpt = _StubProvider("chatgpt_web", out_dir=tmp_path)
    gemini = _StubProvider("gemini_web", out_dir=tmp_path)
    comfy = _StubProvider("comfyui", out_dir=tmp_path)

    orch = Orchestrator(
        workspace_root=tmp_path,
        state_store=db,
        providers={"flow": flow, "chatgpt_web": chatgpt, "gemini_web": gemini, "comfyui": comfy},
    )
    manifest = ProjectManifest(
        name="p_cloud2cloud",
        steps=[StepManifest(name="img1", type="image.generate", backend="auto", prompt="a neon fox")],
    )
    outputs = orch.run(manifest)
    assert outputs["img1"][0].is_file()
    assert flow.submit_calls == ["flow:nano2"]
    assert chatgpt.submit_calls == ["chatgpt_web:image"]
    assert gemini.submit_calls == []
    assert comfy.submit_calls == []
    # Refunded pre-submit spend on flow when charged="no"
    assert db.get_budget_usage("flow", "default") == (0, 0.0)
    db.close()


def test_cloud_to_cloud_to_comfyui_fallback_on_policy_and_quota(tmp_path: Path) -> None:
    db = StateStore(tmp_path / "state.sqlite")
    # Policy block on flow skips BOTH flow:omni-1.2 AND sibling flow:veo-lite!
    flow = _StubProvider(
        "flow",
        out_dir=tmp_path,
        error=ProviderError("policy false positive", error_class=ErrorClass.POLICY, charged="no"),
    )
    gemini = _StubProvider(
        "gemini_web",
        out_dir=tmp_path,
        error=ProviderError("daily veo quota reached", error_class=ErrorClass.QUOTA, charged="no"),
    )
    comfy = _StubProvider("comfyui", out_dir=tmp_path)

    orch = Orchestrator(
        workspace_root=tmp_path,
        state_store=db,
        providers={"flow": flow, "gemini_web": gemini, "comfyui": comfy},
    )
    manifest = ProjectManifest(
        name="p_to_comfy",
        steps=[StepManifest(name="vid1", type="video.generate", backend="auto", prompt="ocean waves")],
    )
    outputs = orch.run(manifest)
    assert outputs["vid1"][0].is_file()
    assert flow.submit_calls == ["flow:omni-1.2"]  # flow:veo-lite skipped cleanly on backend POLICY
    assert gemini.submit_calls == ["gemini_web:video"]
    assert comfy.submit_calls == ["comfyui:ltx-2.5"]

    # Second run skips already-blocked flow/gemini and hits cached comfyui output with 0 submits
    outputs2 = orch.run(manifest)
    assert outputs2["vid1"][0] == outputs["vid1"][0]
    assert len(comfy.submit_calls) == 1
    db.close()


def test_guardrail_breaker_and_budget_cap_trigger_fallback(tmp_path: Path) -> None:
    db = StateStore(tmp_path / "state.sqlite")
    # Pre-trip chatgpt_web circuit breaker and exhaust flow credit cap
    db.trip_circuit_breaker("chatgpt_web", "work header seen")
    db.record_spend("flow", "default", attempts_delta=1, credits_delta=50.0)

    flow = _StubProvider("flow", out_dir=tmp_path)
    chatgpt = _StubProvider("chatgpt_web", out_dir=tmp_path)
    gemini = _StubProvider("gemini_web", out_dir=tmp_path)

    orch = Orchestrator(
        workspace_root=tmp_path,
        state_store=db,
        providers={"flow": flow, "chatgpt_web": chatgpt, "gemini_web": gemini},
    )
    manifest = ProjectManifest(
        name="p_guard_budget",
        daily_budgets={"flow": DailyBudgetConfig(max_attempts=1, max_credits=50.0)},
        steps=[StepManifest(name="img2", type="image.generate", backend="auto", prompt="sunset")],
    )
    outputs = orch.run(manifest)
    assert outputs["img2"][0].is_file()
    assert flow.submit_calls == []
    assert chatgpt.submit_calls == []
    assert gemini.submit_calls == ["gemini_web:image"]
    db.close()


def test_never_fallback_on_maybe_charged_or_inflight_intent(tmp_path: Path) -> None:
    db = StateStore(tmp_path / "state.sqlite")
    flow = _StubProvider(
        "flow",
        out_dir=tmp_path,
        error=ProviderError("timed out after submit", error_class=ErrorClass.POST_SUBMIT, charged="maybe"),
    )
    gemini = _StubProvider("gemini_web", out_dir=tmp_path)
    comfy = _StubProvider("comfyui", out_dir=tmp_path)

    orch = Orchestrator(
        workspace_root=tmp_path,
        state_store=db,
        providers={"flow": flow, "gemini_web": gemini, "comfyui": comfy},
    )
    manifest = ProjectManifest(
        name="p_nofallback",
        steps=[StepManifest(name="vid2", type="video.generate", backend="auto", prompt="mountain flight")],
    )
    with pytest.raises(ProviderError) as exc:
        orch.run(manifest)
    assert exc.value.charged == "maybe"
    assert flow.submit_calls == ["flow:omni-1.2"]
    assert gemini.submit_calls == []
    assert comfy.submit_calls == []

    # Resuming reconciles candidate #1 (UNKNOWN_SUBMIT) and does NOT fall back to candidate #2
    flow.reconcile_ok = True
    outputs = orch.run(manifest)
    assert flow.reconcile_calls == 1
    assert gemini.submit_calls == []
    assert outputs["vid2"][0].is_file()
    db.close()


def test_late_cache_hit_on_fallback_candidate_and_pinned_no_fallback(tmp_path: Path) -> None:
    db = StateStore(tmp_path / "state.sqlite")
    flow = _StubProvider(
        "flow",
        out_dir=tmp_path,
        error=ProviderError("quota", error_class=ErrorClass.QUOTA, charged="no"),
    )
    gemini = _StubProvider("gemini_web", out_dir=tmp_path)

    # Pinned model with default allow_fallback=None must NOT fall back
    orch = Orchestrator(
        workspace_root=tmp_path,
        state_store=db,
        providers={"flow": flow, "gemini_web": gemini},
    )
    m_pinned = ProjectManifest(
        name="p_pinned",
        steps=[StepManifest(name="v_pin", type="video.generate", model="flow:omni-1.2", prompt="city")],
    )
    with pytest.raises(ProviderError) as exc:
        orch.run(m_pinned)
    assert exc.value.error_class == ErrorClass.QUOTA
    assert gemini.submit_calls == []

    # Late cache hit on candidate #3 (gemini_web:image) skips flow & chatgpt_web completely
    cached_file = tmp_path / "cached_gemini.png"
    Image.new("RGB", (32, 32), color=(255, 0, 0)).save(cached_file)
    sid_gemini = compute_step_id(
        step_type="image.generate",
        backend="gemini_web",
        model_id="gemini_web:image",
        params={},
        prompt_normalized="cached flower",
        input_asset_hashes=[],
    )
    db.upsert_step(
        step_id=sid_gemini,
        project="p_late_cache",
        name="img_cache",
        step_type="image.generate",
        backend="gemini_web",
        model_id="gemini_web:image",
        cost_class="free",
    )
    db.transition_state(sid_gemini, StepState.DONE, output_paths=[str(cached_file)])

    flow.submit_calls.clear()
    m_cache = ProjectManifest(
        name="p_late_cache",
        steps=[StepManifest(name="img_cache", type="image.generate", backend="auto", prompt="cached flower")],
    )
    planned = orch.plan(m_cache)
    assert planned[0].cached is True
    assert planned[0].model_id == "gemini_web:image"

    out = orch.run(m_cache)
    assert out["img_cache"][0] == cached_file
    assert flow.submit_calls == []
    db.close()
