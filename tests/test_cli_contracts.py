"""CLI contract tests against installed isolated gflow.exe and nlm.exe + provider unit tests."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from videofactory.providers.base import ErrorClass, ProviderError, RemoteRef, StepSpec
from videofactory.providers.flow import FlowProvider, default_gflow_exe
from videofactory.providers.notebooklm import NotebookLMProvider, default_nlm_exe

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent


def test_real_gflow_cli_contract() -> None:
    gflow = default_gflow_exe(WORKSPACE_ROOT)
    if not Path(gflow).is_file() and not shutil.which(gflow):
        pytest.skip("Optional gflow CLI not installed in this environment")

    auth_help = subprocess.run(
        [gflow, "auth", "status", "--help"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout
    assert "--output" not in auth_help and "-o" not in auth_help

    i2i_help = subprocess.run(
        [gflow, "image", "i2i", "--help"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout
    assert "--ref" in i2i_help and "--out-file" in i2i_help

    t2v_help = subprocess.run(
        [gflow, "video", "t2v", "--help"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout
    assert "--max-credits" in t2v_help and "--out-file" in t2v_help


def test_real_nlm_cli_contract() -> None:
    nlm = default_nlm_exe(WORKSPACE_ROOT)
    if not Path(nlm).is_file() and not shutil.which(nlm):
        pytest.skip("Optional nlm CLI not installed in this environment")

    for sub in ("audio", "video", "slides", "infographic"):
        h = subprocess.run(
            [nlm, sub, "create", "--help"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", check=True,
        ).stdout
        assert "--confirm" in h and "--json" in h and "--focus" in h

    st_help = subprocess.run(
        [nlm, "studio", "status", "--help"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout
    assert "--artifact-id" in st_help and "--mcp-compatible" in st_help

    dl_help = subprocess.run(
        [nlm, "download", "slide-deck", "--help"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout
    assert "--id" in dl_help and "--output" in dl_help and "--no-progress" in dl_help


def test_flow_provider_flags_zero_credits_and_reconcile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[tuple[list[str], dict]] = []

    def _fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        if cmd[1:3] == ["auth", "status"]:
            assert "-o" not in cmd
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")
        if cmd[1:3] == ["credits", "user"]:
            return subprocess.CompletedProcess(cmd, 0, stdout='{"credits": 0}', stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout='{"status": "ok"}', stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    fake_gflow = tmp_path / "gflow"
    fake_gflow.write_text("stub", encoding="utf-8")
    prov = FlowProvider(gflow_exe=str(fake_gflow), work_dir=tmp_path)
    st = prov.preflight()
    assert st.ready is True
    assert st.credits == 0.0  # 0 credits must not collapse to None

    # Verify i2i is chosen when refs are provided without inputs["image"]
    step = StepSpec(
        step_id="s1",
        name="ref_img",
        step_type="image.generate",
        backend="flow",
        model_id="flow:nano2",
        prompt="a castle",
        inputs={"refs": ["ref1.png"]},
    )
    prov.submit(step)
    sub_cmd, sub_kwargs = calls[-1]
    assert sub_cmd[1:3] == ["image", "i2i"]
    assert "--ref" in sub_cmd
    assert sub_kwargs["stdin"] is subprocess.DEVNULL
    assert sub_kwargs["encoding"] == "utf-8"
    assert sub_kwargs["env"]["PYTHONUTF8"] == "1"

    # Reconcile returns None when file doesn't exist even after data sync
    assert prov.reconcile(step, RemoteRef(backend="flow", ref_id="s1")) is None


def test_notebooklm_provider_submit_poll_download(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def _fake_run(cmd, **kwargs):
        assert kwargs["stdin"] is subprocess.DEVNULL
        assert kwargs["encoding"] == "utf-8"
        if cmd[1:3] == ["notebook", "create"]:
            return subprocess.CompletedProcess(cmd, 0, stdout='{"id": "nb-123"}', stderr="")
        if cmd[1:3] == ["source", "add"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="bad url")
        if cmd[1:3] == ["slides", "create"]:
            return subprocess.CompletedProcess(cmd, 0, stdout='{"artifact_id": "art-9"}', stderr="")
        if cmd[1:3] == ["studio", "status"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout='{"artifacts": [{"artifact_id": "art-9", "status": "completed"}]}', stderr=""
            )
        if cmd[1:3] == ["download", "slide-deck"]:
            out_idx = cmd.index("--output") + 1
            Path(cmd[out_idx]).write_bytes(b"%PDF-1.4\n%%EOF\n")
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    prov = NotebookLMProvider(nlm_exe=default_nlm_exe(WORKSPACE_ROOT), work_dir=tmp_path)

    # source add failure raises PRE_SUBMIT
    with pytest.raises(ProviderError) as exc:
        prov.submit(
            StepSpec(
                step_id="n1", name="slides1", step_type="slides.generate",
                backend="notebooklm", model_id="notebooklm:slides",
                inputs={"urls": ["https://example.com"]},
            )
        )
    assert exc.value.error_class == ErrorClass.PRE_SUBMIT

    # Successful slides create -> poll -> download
    ref = prov.submit(
        StepSpec(
            step_id="n2", name="slides2", step_type="slides.generate",
            backend="notebooklm", model_id="notebooklm:slides",
            prompt="summarize architecture", params={"notebook_id": "nb-123"},
        )
    )
    assert ref.metadata["artifact_id"] == "art-9"
    assert prov.poll(ref).state == "done"
    files = prov.download(ref, tmp_path)
    assert files[0].suffix == ".pdf"
    assert files[0].read_bytes().startswith(b"%PDF-")


def test_flow_rfc9457_json_error_classification() -> None:
    from videofactory.providers.flow import _parse_gflow_error

    # Preceding structlog warning + exit 23 UiSelectorDriftError with charged="no"
    drift_stderr = "\n".join(
        [
            '{"event": "client.context_cookie_seed_unavailable", "level": "warning"}',
            json.dumps(
                {
                    "error_class": "UiSelectorDriftError",
                    "problem": {
                        "title": "Flow UI selector drift",
                        "detail": "migrated host: new-project button did not take click",
                        "charged": "no",
                        "next_action": "retry",
                    },
                }
            ),
        ]
    )
    err_cls, charged, summary = _parse_gflow_error(23, "", drift_stderr, cost_class="free")
    assert err_cls == ErrorClass.PRE_SUBMIT
    assert charged == "no"
    assert "UiSelectorDriftError" in summary

    # ContentPolicyError (exit 5) -> ErrorClass.POLICY, charged="no"
    policy_stderr = json.dumps(
        {
            "error_class": "ContentPolicyError",
            "problem": {
                "title": "Content policy violation",
                "detail": "Prompt blocked by safety filter",
                "charged": "no",
            },
        }
    )
    err_cls, charged, _ = _parse_gflow_error(5, "", policy_stderr, cost_class="metered")
    assert err_cls == ErrorClass.POLICY
    assert charged == "no"

    # InsufficientCreditsError (exit 37) -> ErrorClass.QUOTA, charged="no"
    quota_stderr = json.dumps(
        {
            "error_class": "InsufficientCreditsError",
            "problem": {
                "title": "Insufficient credits",
                "detail": "Need 25 credits",
                "charged": "no",
            },
        }
    )
    err_cls, charged, _ = _parse_gflow_error(37, "", quota_stderr, cost_class="metered")
    assert err_cls == ErrorClass.QUOTA
    assert charged == "no"

    # TransportTimeoutError (exit 9) with charged="maybe" on metered step -> POST_SUBMIT, no fallback
    timeout_stderr = json.dumps(
        {
            "error_class": "TransportTimeoutError",
            "problem": {
                "title": "Timed out",
                "detail": "Timed out after submit",
                "charged": "maybe",
            },
        }
    )
    err_cls, charged, _ = _parse_gflow_error(9, "", timeout_stderr, cost_class="metered")
    assert err_cls == ErrorClass.POST_SUBMIT
    assert charged == "maybe"


def test_flow_smart_extension_resolution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from PIL import Image

    prov = FlowProvider(gflow_exe=default_gflow_exe(WORKSPACE_ROOT), work_dir=tmp_path)
    step = StepSpec(
        step_id="c1",
        name="hero_sheet",
        step_type="character.profile",
        backend="flow",
        model_id="flow:nano-pro",
        prompt="studio turnaround sheet of a silver fox",
        params={"aspect": "16:9"},
    )
    requested_png = tmp_path / "c1_hero_sheet.png"
    actual_jpg = tmp_path / "c1_hero_sheet.jpg"

    def _fake_run(cmd, **_kwargs):
        # gflow saves JPEG bytes as .jpg even when --out-file requested .png
        out_idx = cmd.index("--out-file") + 1
        assert cmd[out_idx] == str(requested_png)
        Image.new("RGB", (32, 18), color=(240, 240, 240)).save(actual_jpg, format="JPEG")
        stdout = (
            '{"event": "migrated.agent_mode_exited", "level": "warning"}\n'
            + json.dumps(
                {
                    "status": "ok",
                    "command": "image t2i",
                    "images": [{"local_path": str(actual_jpg)}],
                },
                indent=2,
            )
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    ref = prov.submit(step)
    assert ref.metadata["out_file"] == str(actual_jpg)
    assert ref.metadata["response"]["status"] == "ok"
    assert prov.poll(ref).state == "done"
    assert prov.download(ref, tmp_path) == [actual_jpg]

    # reconcile also discovers actual_jpg when prev_ref pointed to requested_png
    stale_ref = RemoteRef(backend="flow", ref_id="c1", metadata={"out_file": str(requested_png)})
    reconciled = prov.reconcile(step, stale_ref)
    assert reconciled is not None
    assert reconciled.metadata["out_file"] == str(actual_jpg)


def test_flow_stdout_generation_failed_and_quota_heuristics() -> None:
    from videofactory.providers.flow import _parse_gflow_error

    # 1. Warning-only stderr + multiline stdout MEDIA_GENERATION_STATUS_FAILED
    warn_stderr = json.dumps(
        {
            "event": "client.context_cookie_seed_unavailable",
            "cli_command": "video r2v",
            "level": "warning",
        }
    )
    fail_stdout = json.dumps(
        {
            "status": "fail",
            "generation_status": "MEDIA_GENERATION_STATUS_FAILED",
            "error_message": "Flow failed the generation (code 3): PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED",
            "quoted_credits": 20,
            "credits_spent": None,
            "charged": "maybe",
        },
        indent=2,
    )
    err_cls, charged, summary = _parse_gflow_error(
        1, fail_stdout, warn_stderr, cost_class="metered"
    )
    assert err_cls == ErrorClass.POLICY
    assert charged == "maybe"
    assert "PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED" in summary
    assert "context_cookie_seed_unavailable" not in summary

    # 2. Multiline stdout fail JSON with credits_spent == 0 and no explicit charged -> "no"
    zero_spend_stdout = json.dumps(
        {
            "status": "fail",
            "error_message": "Upstream rejection",
            "credits_spent": 0,
        },
        indent=2,
    )
    err_cls, charged, summary = _parse_gflow_error(
        1, zero_spend_stdout, "", cost_class="metered"
    )
    assert err_cls == ErrorClass.PRE_SUBMIT
    assert charged == "no"
    assert "Upstream rejection" in summary

    # 3. Unstructured failure text mentioning --max-credits must not trigger QUOTA
    err_cls, charged, summary = _parse_gflow_error(
        1, "", "Command failed with flag --max-credits 30", cost_class="metered"
    )
    assert err_cls != ErrorClass.QUOTA
    assert charged == "maybe"
    assert "--max-credits 30" in summary


def test_flow_preflight_recovers_via_credits_when_auth_status_stale(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def _fake_run(cmd, **_kwargs):
        if cmd[1:3] == ["auth", "status"]:
            stdout = (
                "  profile:\n"
                "C:\\Users\\test\\profile\n"
                "  exists: True\n"
                "  cookies_present: True\n"
                "  cookies_path:\n"
                "C:\\Users\\test\\Default\\N\n"
                "etwork\\Cookies\n"
                "  browser_engine: playwright\n"
                "Probing Flow session (may take up to ~2 min on a slow network)...\n"
                "Signed in to Google, but not to the Flow app. Run gflow auth login to refresh.\n"
            )
            return subprocess.CompletedProcess(cmd, 1, stdout=stdout, stderr="")
        if cmd[1:3] == ["credits", "user"]:
            stdout = (
                '{"event": "client.context_cookie_seed_unavailable", "level": "warning"}\n'
                '{"status": "ok", "authenticated": true, "credits": 50}\n'
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    fake_gflow = tmp_path / "gflow"
    fake_gflow.write_text("stub", encoding="utf-8")
    prov = FlowProvider(gflow_exe=str(fake_gflow), work_dir=tmp_path)
    st = prov.preflight()
    assert st.ready is True
    assert st.credits == 50.0


def test_flow_preflight_fail_closed_when_credits_unauthenticated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def _fake_run(cmd, **_kwargs):
        if cmd[1:3] == ["auth", "status"]:
            return subprocess.CompletedProcess(
                cmd,
                1,
                stdout="  exists: True\n  cookies_present: True\nNo sign-in detected. Run gflow auth login.\n",
                stderr="",
            )
        if cmd[1:3] == ["credits", "user"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout='{"status": "error", "authenticated": false, "credits": 0}',
                stderr="",
            )
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    fake_gflow = tmp_path / "gflow"
    fake_gflow.write_text("stub", encoding="utf-8")
    prov = FlowProvider(gflow_exe=str(fake_gflow), work_dir=tmp_path)
    st = prov.preflight()
    assert st.ready is False
    assert "vf login flow" in st.detail


def test_flow_preflight_skips_credits_when_no_cookies(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cmds: list[list[str]] = []

    def _fake_run(cmd, **_kwargs):
        cmds.append(cmd)
        if cmd[1:3] == ["auth", "status"]:
            return subprocess.CompletedProcess(
                cmd,
                1,
                stdout="  exists: False\n  cookies_present: False\nProfile 'default' has no session.\n",
                stderr="",
            )
        raise AssertionError(f"credits user must not be called when cookies are missing: {cmd}")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    fake_gflow = tmp_path / "gflow"
    fake_gflow.write_text("stub", encoding="utf-8")
    prov = FlowProvider(gflow_exe=str(fake_gflow), work_dir=tmp_path)
    st = prov.preflight()
    assert len(cmds) == 1
    assert st.ready is False
    assert "vf login flow" in st.detail


def test_flow_preflight_surfaces_lock_or_network_error_instead_of_not_signed_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def _fake_run(cmd, **_kwargs):
        if cmd[1:3] == ["auth", "status"]:
            err = json.dumps(
                {
                    "error_class": "ProfileLockedError",
                    "problem": {
                        "title": "Profile locked",
                        "detail": "Another gflow or Chrome process holds the profile.",
                    },
                }
            )
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=err)
        if cmd[1:3] == ["credits", "user"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="locked")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    fake_gflow = tmp_path / "gflow"
    fake_gflow.write_text("stub", encoding="utf-8")
    prov = FlowProvider(gflow_exe=str(fake_gflow), work_dir=tmp_path)
    st = prov.preflight()
    assert st.ready is False
    assert "ProfileLockedError" in st.detail
    assert "Another gflow or Chrome process holds the profile." in st.detail
    assert "Not signed in to Google Flow" not in st.detail


def test_flow_model_quota_reached_classified_as_quota_with_reset_and_hint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from videofactory.providers.flow import _parse_gflow_error

    quota_stderr = json.dumps(
        {
            "error_class": "ModelQuotaReachedError",
            "problem": {
                "title": "Flow's daily limit for this model is reached",
                "detail": "Flow refused the submit: PUBLIC_ERROR_PER_MODEL_DAILY_QUOTA_REACHED_UPGRADEABLE (gRPC 8)",
                "charged": "no",
                "resets_at": "2026-12-26T03:47:22.214000+00:00",
            },
        }
    )
    err_cls, charged, summary = _parse_gflow_error(
        47, "", quota_stderr, cost_class="free"
    )
    assert err_cls == ErrorClass.QUOTA
    assert charged == "no"
    assert "2026-12-26T03:47:22.214000+00:00" in summary

    def _fake_run(cmd, **_kwargs):
        if cmd[1:3] == ["image", "t2i"]:
            return subprocess.CompletedProcess(cmd, 47, stdout="", stderr=quota_stderr)
        if cmd[1:3] == ["data", "usage"]:
            stdout = (
                '{"event": "client.context_cookie_seed_unavailable", "level": "warning"}\n'
                + json.dumps(
                    {
                        "windows": [
                            {
                                "profile": "lance-lee2129",
                                "pool": "Nano Banana 3",
                                "images": 75,
                                "first_use": "2026-12-25T03:47:22.214000+00:00",
                                "resets_at": "2026-12-26T03:47:22.214000+00:00",
                            }
                        ]
                    }
                )
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    fake_gflow = tmp_path / "gflow"
    fake_gflow.write_text("stub", encoding="utf-8")
    prov = FlowProvider(gflow_exe=str(fake_gflow), work_dir=tmp_path)

    usage = prov.image_usage()
    assert len(usage["windows"]) == 1
    assert usage["windows"][0]["images"] == 75

    step = StepSpec(
        step_id="s_quota",
        name="hero_sheet",
        step_type="character.profile",
        backend="flow",
        model_id="flow:nano3",
        prompt="studio turnaround",
    )
    with pytest.raises(ProviderError) as exc:
        prov.submit(step)
    assert exc.value.error_class == ErrorClass.QUOTA
    assert exc.value.charged == "no"
    msg = str(exc.value)
    assert "Quota guidance:" in msg
    assert "75 used" in msg
    assert "flow:nano2" in msg
    assert "2026-12-26T03:47:22.214000+00:00" in msg
    assert "allow_model_fallback=True" in msg

    # Graceful fallback on data usage failure
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="err"),
    )
    assert prov.image_usage() == {"windows": []}


def test_flow_video_i2v_passes_end_frame(monkeypatch, tmp_path: Path) -> None:
    seen_cmds: list[list[str]] = []
    start_img = tmp_path / "start.jpg"
    end_img = tmp_path / "end.jpg"
    start_img.write_bytes(b"start")
    end_img.write_bytes(b"end")
    out_vid = tmp_path / "flow" / "s_i2v_cut44.mp4"
    out_vid.parent.mkdir(parents=True, exist_ok=True)
    out_vid.write_bytes(b"mp4")

    def _fake_run(cmd, **_kwargs):
        seen_cmds.append(list(cmd))
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=json.dumps({"media_id": "m-end-1", "saved_path": str(out_vid)}),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)
    fake_gflow = tmp_path / "gflow"
    fake_gflow.write_text("stub", encoding="utf-8")
    prov = FlowProvider(gflow_exe=str(fake_gflow), work_dir=tmp_path)

    step = StepSpec(
        step_id="s_i2v",
        name="cut44",
        step_type="video.generate",
        backend="flow",
        model_id="flow:omni-1.2",
        inputs={"image": str(start_img), "end_image": str(end_img)},
        prompt="shed cloak and cut beard",
        params={"aspect": "16:9"},
    )
    ref = prov.submit(step)
    assert ref.ref_id == "s_i2v"
    assert ref.metadata.get("response", {}).get("media_id") == "m-end-1"
    assert len(seen_cmds) == 1
    cmd = seen_cmds[0]
    assert cmd[1:3] == ["video", "i2v"]
    assert cmd[cmd.index("--initial-frame") + 1] == str(start_img)
    assert cmd[cmd.index("--end-frame") + 1] == str(end_img)
