"""Tests for StateStore (WAL, step_id, UNKNOWN_SUBMIT recovery, budgets) and AssetStore."""

from __future__ import annotations

from pathlib import Path

import pytest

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
from videofactory.state import AssetStore, StateStore, StepState, compute_step_id


def test_step_id_deterministic_and_input_sensitive() -> None:
    id1 = compute_step_id(
        step_type="video.generate",
        backend="flow",
        model_id="flow:omni-1.2",
        params={"duration": 8, "aspect": "16:9"},
        prompt_normalized="  A   tokyo   sunrise ",
        input_asset_hashes=["abc", "def"],
    )
    id2 = compute_step_id(
        step_type="video.generate",
        backend="flow",
        model_id="flow:omni-1.2",
        params={"aspect": "16:9", "duration": 8},
        prompt_normalized="A tokyo sunrise",
        input_asset_hashes=["def", "abc"],
    )
    id3 = compute_step_id(
        step_type="video.generate",
        backend="flow",
        model_id="flow:omni-1.2",
        params={"aspect": "16:9", "duration": 10},
        prompt_normalized="A tokyo sunrise",
        input_asset_hashes=["def", "abc"],
    )
    assert id1 == id2
    assert len(id1) == 16
    assert id1 != id3


def test_asset_store_atomic_ingest(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "assets")
    src = tmp_path / "sample.txt"
    src.write_text("hello video factory", encoding="utf-8")
    dest, digest = store.ingest_file(src, step_id="deadbeef12345678", backend="local", remote_ref="r1")
    assert dest.is_file()
    assert dest.read_text(encoding="utf-8") == "hello video factory"
    meta = dest.with_suffix(".txt.meta.json")
    assert meta.is_file()
    assert digest in meta.read_text(encoding="utf-8")


def test_budget_ledger_and_circuit_breaker(tmp_path: Path) -> None:
    db = StateStore(tmp_path / "state.sqlite")
    ok, _ = db.check_budget("flow", "acctA", max_attempts=2, max_credits=50.0, estimated_credits=25.0)
    assert ok
    db.record_spend("flow", "acctA", attempts_delta=2, credits_delta=50.0)
    ok2, msg = db.check_budget("flow", "acctA", max_attempts=2, max_credits=50.0, estimated_credits=25.0)
    assert not ok2
    assert "attempt cap" in msg.lower()

    # 0-credit Flow image passes credit check when attempt cap still has room
    ok_free, _ = db.check_budget("flow", "acctA", max_attempts=10, max_credits=50.0, estimated_credits=0.0)
    assert ok_free

    broken, _ = db.is_circuit_broken("chatgpt_web")
    assert not broken
    db.trip_circuit_breaker("chatgpt_web", "blocked test")
    broken2, reason = db.is_circuit_broken("chatgpt_web")
    assert broken2 and "blocked test" in (reason or "")
    assert db.reset_circuit_breaker("chatgpt_web") is True
    assert db.reset_circuit_breaker("nonexistent") is False
    assert not db.is_circuit_broken("chatgpt_web")[0]
    db.close()


class _FakeMeteredCrashProvider:
    name = "flow"

    def __init__(self, out_file: Path, *, reconcile_succeeds: bool) -> None:
        self.submit_calls = 0
        self.reconcile_calls = 0
        self.out_file = out_file
        self.reconcile_succeeds = reconcile_succeeds

    def preflight(self) -> AccountStatus:
        return AccountStatus(backend="flow", ready=True, detail="ok")

    def submit(self, step: StepSpec) -> RemoteRef:
        self.submit_calls += 1
        return RemoteRef(backend="flow", ref_id="remote-1", metadata={"out_file": str(self.out_file)})

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        self.reconcile_calls += 1
        if self.reconcile_succeeds:
            self.out_file.write_text("ok_reconciled", encoding="utf-8")
            return RemoteRef(backend="flow", ref_id="remote-1", metadata={"out_file": str(self.out_file)})
        return None

    def poll(self, ref: RemoteRef) -> JobStatus:
        return JobStatus(state="done")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        return [self.out_file]


def test_unknown_submit_reconciles_without_resubmitting(tmp_path: Path) -> None:
    db = StateStore(tmp_path / "state.sqlite")
    manifest = ProjectManifest(
        name="proj1",
        steps=[
            StepManifest(
                name="shot1",
                type="video.generate",
                backend="flow",
                model="flow:omni-1.2",
                prompt="test shot",
            )
        ],
    )
    sid = compute_step_id(
        step_type="video.generate",
        backend="flow",
        model_id="flow:omni-1.2",
        params={},
        prompt_normalized="test shot",
        input_asset_hashes=[],
    )
    db.upsert_step(
        step_id=sid,
        project="proj1",
        name="shot1",
        step_type="video.generate",
        backend="flow",
        model_id="flow:omni-1.2",
        cost_class="metered",
    )
    db.record_submit_intent(sid, metered=True)

    out_txt = tmp_path / "shot1.txt"
    prov_fail = _FakeMeteredCrashProvider(out_txt, reconcile_succeeds=False)
    orch_fail = Orchestrator(
        workspace_root=tmp_path, state_store=db, providers={"flow": prov_fail}
    )
    with pytest.raises(ProviderError) as exc_info:
        orch_fail.run(manifest)
    assert exc_info.value.charged == "maybe"
    assert prov_fail.reconcile_calls == 1
    assert prov_fail.submit_calls == 0
    assert db.get_step(sid)["state"] == StepState.NEEDS_HUMAN.value

    db.transition_state(sid, StepState.SUBMITTED)
    prov_ok = _FakeMeteredCrashProvider(out_txt, reconcile_succeeds=True)
    orch_ok = Orchestrator(
        workspace_root=tmp_path, state_store=db, providers={"flow": prov_ok}
    )
    outputs = orch_ok.run(manifest)
    assert prov_ok.reconcile_calls == 1
    assert prov_ok.submit_calls == 0
    assert db.get_step(sid)["state"] == StepState.DONE.value
    assert outputs["shot1"][0].is_file()
    db.close()


def test_audit_regressions_credit_safety_budget_and_validation(tmp_path: Path) -> None:
    db = StateStore(tmp_path / "state.sqlite")

    # Manifest unsafe name rejection
    with pytest.raises(ValueError, match="Invalid step name"):
        StepManifest(name="../escape", type="image.generate")
    with pytest.raises(ValueError, match="Invalid step name"):
        StepManifest(name="bad:name", type="image.generate")

    # Ordered dict inputs distinguish swapped keys and reordered clips
    h_a = compute_step_id(
        step_type="video.assemble",
        backend="local",
        model_id="local:ffmpeg-assemble",
        params={},
        prompt_normalized="",
        input_asset_hashes={"clips": ["111", "222"], "voiceover": "333"},
    )
    h_b = compute_step_id(
        step_type="video.assemble",
        backend="local",
        model_id="local:ffmpeg-assemble",
        params={},
        prompt_normalized="",
        input_asset_hashes={"clips": ["222", "111"], "voiceover": "333"},
    )
    assert h_a != h_b

    # max_credits param enforces Flow daily credit cap even without estimated_credits
    db.record_spend("flow", "acctC", attempts_delta=1, credits_delta=45.0)
    flow_manifest = ProjectManifest(
        name="p_cap",
        account="acctC",
        daily_budgets={"flow": DailyBudgetConfig(max_attempts=10, max_credits=60.0)},
        steps=[
            StepManifest(
                name="shot_cap",
                type="video.generate",
                backend="flow",
                model="flow:omni-1.2",
                prompt="cap check",
                params={"max_credits": 25},
            )
        ],
    )
    orch_cap = Orchestrator(workspace_root=tmp_path, state_store=db, providers={"flow": _FakeMeteredCrashProvider(tmp_path / "x.txt", reconcile_succeeds=False)})
    with pytest.raises(ProviderError) as cap_exc:
        orch_cap.run(flow_manifest)
    assert cap_exc.value.error_class == ErrorClass.QUOTA

    # PRE_SUBMIT refunds paid_attempts & budget_ledger; post-submit PRE_SUBMIT in poll() does NOT become RETRYABLE
    class _PreThenPollErrProvider:
        name = "flow"
        phase = "pre"

        def preflight(self) -> AccountStatus:
            return AccountStatus(backend="flow", ready=True, detail="ok")

        def submit(self, step: StepSpec) -> RemoteRef:
            if self.phase == "pre":
                raise ProviderError("not logged in", error_class=ErrorClass.PRE_SUBMIT, charged="no")
            return RemoteRef(backend="flow", ref_id="r2")

        def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
            return None

        def poll(self, ref: RemoteRef) -> JobStatus:
            raise ProviderError("http hiccup", error_class=ErrorClass.PRE_SUBMIT, charged="no")

        def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
            return []

    p_refund = _PreThenPollErrProvider()
    m_refund = ProjectManifest(
        name="p_ref",
        account="acct_refund",
        daily_budgets={"flow": DailyBudgetConfig(max_attempts=5, max_credits=100.0)},
        steps=[
            StepManifest(
                name="s_ref",
                type="video.generate",
                backend="flow",
                model="flow:veo-lite",
                prompt="refund check",
                params={"max_credits": 20},
            )
        ],
    )
    orch_ref = Orchestrator(workspace_root=tmp_path, state_store=db, providers={"flow": p_refund})
    with pytest.raises(ProviderError):
        orch_ref.run(m_refund)
    att, cred = db.get_budget_usage("flow", "acct_refund")
    assert att == 0 and cred == 0.0
    row_after_pre = db.list_steps("p_ref")[0]
    assert row_after_pre["paid_attempts"] == 0
    assert row_after_pre["state"] == StepState.RETRYABLE.value

    # Now submit succeeds, poll() raises PRE_SUBMIT -> must transition to UNKNOWN_SUBMIT (not RETRYABLE)
    p_refund.phase = "poll_err"
    with pytest.raises(ProviderError):
        orch_ref.run(m_refund)
    row_after_poll = db.list_steps("p_ref")[0]
    assert row_after_poll["state"] == StepState.UNKNOWN_SUBMIT.value

    # reset_step unblocks a FAILED step cleanly
    db.transition_state(row_after_poll["step_id"], StepState.FAILED)
    assert db.reset_step(row_after_poll["step_id"], reset_paid_attempts=True) is True
    assert db.get_step(row_after_poll["step_id"])["state"] == StepState.PENDING.value

    # Long (>260 char) text in inputs["texts"] must NOT crash with WinError 206 on Windows
    long_text = "x" * 400
    resolved, hashes, unres = orch_ref._resolve_inputs({"texts": [long_text]}, {}, allow_unresolved=False)
    assert resolved["texts"][0] == long_text and unres is False
    assert hashes["texts"][0] == long_text

    # ProfileLock works on Windows (5-arg pywin32 LockFileEx) and rejects concurrent contention fast
    from videofactory.browser_guard import ProfileLock

    lock_dir = tmp_path / "lock_test"
    with ProfileLock(lock_dir):
        with pytest.raises(RuntimeError, match="already held"):
            ProfileLock(lock_dir).acquire()

    # PRE_SUBMIT with charged="maybe" transitions to UNKNOWN_SUBMIT (not RETRYABLE)
    class _PreMaybeProvider(_PreThenPollErrProvider):
        def submit(self, step: StepSpec) -> RemoteRef:
            raise ProviderError("ambiguous pre-submit", error_class=ErrorClass.PRE_SUBMIT, charged="maybe")

    m_amb = ProjectManifest(
        name="p_amb",
        steps=[StepManifest(name="s_amb", type="video.generate", backend="flow", model="flow:veo-lite", prompt="amb")],
    )
    orch_amb = Orchestrator(workspace_root=tmp_path, state_store=db, providers={"flow": _PreMaybeProvider()})
    with pytest.raises(ProviderError):
        orch_amb.run(m_amb)
    assert db.list_steps("p_amb")[0]["state"] == StepState.UNKNOWN_SUBMIT.value
    db.close()
