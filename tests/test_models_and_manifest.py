"""Tests for Cloud-First & Local-First routing, retirement guardrails, and manifest DAG sorting."""

from __future__ import annotations

from pathlib import Path

import pytest

from videofactory.manifest import (
    ProjectManifest,
    StepManifest,
    load_manifest,
    resolve_step_chain,
    resolve_step_model,
    topo_sort_steps,
)
from videofactory.models import ModelRegistry, ModelValidationError, RetiringModelError


def test_retiring_models_blocked_by_default() -> None:
    reg = ModelRegistry()
    for retiring in ("flow:omni-flash", "omni-flash", "flow:veo-fast", "veo-fast", "flow:veo-quality"):
        with pytest.raises(RetiringModelError):
            reg.validate(retiring)

    assert reg.validate("flow:omni-1.2").cli_model == "omni-1.2"
    assert reg.validate("veo-lite").id == "flow:veo-lite"

    # Retiring models must NEVER appear in any auto routing chain
    for mode in ("cloud_first", "local_first"):
        for task in ("image.generate", "video.generate", "video.hero"):
            chain = reg.route_chain(task, routing_mode=mode)
            assert all(not m.is_retiring for m in chain)


def test_cloud_first_default_and_complexity_chains() -> None:
    reg = ModelRegistry()

    # Default mode is cloud_first with flow #1
    img_chain = reg.route_chain("image.generate")
    assert [m.id for m in img_chain[:4]] == [
        "flow:nano2",
        "chatgpt_web:image",
        "gemini_web:image",
        "comfyui:flux2-klein-9b",
    ]

    # High complexity & text prefer flow:nano-pro first, then chatgpt_web:image
    img_high = reg.route_chain("image.generate", complexity="high")
    assert img_high[0].id == "flow:nano-pro"
    assert img_high[1].id == "chatgpt_web:image"

    img_text = reg.route_chain("image.generate", complexity="text")
    assert img_text[0].id == "flow:nano-pro"
    assert img_text[1].id == "chatgpt_web:image"

    # Video default puts flow:omni-1.2 -> flow:veo-lite -> gemini_web:video -> comfyui:ltx-2.5
    vid_chain = reg.route_chain("video.generate")
    assert [m.id for m in vid_chain[:4]] == [
        "flow:omni-1.2",
        "flow:veo-lite",
        "gemini_web:video",
        "comfyui:ltx-2.5",
    ]

    vid_fast = reg.route_chain("video.generate", complexity="fast")
    assert vid_fast[0].id == "flow:veo-lite-lp"
    assert vid_fast[-1].backend == "comfyui"


def test_surgical_tasks_stay_local_first_and_legacy_frugal_compat() -> None:
    reg = ModelRegistry()

    for mode in ("cloud_first", "local_first"):
        assert reg.route("image.upscale", routing_mode=mode).backend == "comfyui"
        assert reg.route("image.mask", routing_mode=mode).backend == "comfyui"
        assert reg.route("video.interpolate", routing_mode=mode).backend == "comfyui"
        assert reg.route("audio.tts", routing_mode=mode).backend == "comfyui"
        assert reg.route("video.assemble", routing_mode=mode).backend == "local"

    # Legacy frugal_mode=True resolves to local_first
    assert reg.route("image.generate", frugal_mode=True).backend == "comfyui"
    assert reg.route("video.generate", frugal_mode=True).backend == "comfyui"

    # Manifest without routing_mode or frugal_mode defaults to cloud_first
    m_default = ProjectManifest(
        name="m1",
        steps=[StepManifest(name="s1", type="image.generate")],
    )
    assert m_default.effective_routing_mode == "cloud_first"
    m_legacy = ProjectManifest(
        name="m2",
        frugal_mode=True,
        steps=[StepManifest(name="s1", type="image.generate")],
    )
    assert m_legacy.effective_routing_mode == "local_first"


def test_topo_sort_and_demo_manifest_plan() -> None:
    demo = Path(__file__).resolve().parent.parent / "examples" / "frugal_demo_project.yaml"
    manifest = load_manifest(demo)
    assert manifest.effective_routing_mode == "cloud_first"
    ordered = topo_sort_steps(manifest.steps)
    names = [s.name for s in ordered]
    assert names.index("hero_keyframe") < names.index("hero_keyframe_upscaled")
    assert names.index("hero_keyframe_upscaled") < names.index("hero_video_shot")
    assert names.index("hero_video_shot") < names.index("final_cut")
    assert all(s.type != "audio.tts" for s in ordered)

    reg = ModelRegistry()
    for step in ordered:
        chain = resolve_step_chain(step, reg, routing_mode=manifest.effective_routing_mode)
        assert chain and all(not s.is_retiring for s in chain)
    assert resolve_step_model(
        next(s for s in ordered if s.name == "hero_keyframe"),
        reg,
        routing_mode=manifest.effective_routing_mode,
    ).id == "flow:nano-pro"
    assert resolve_step_model(
        next(s for s in ordered if s.name == "hero_video_shot"),
        reg,
        routing_mode=manifest.effective_routing_mode,
    ).id == "flow:omni-1.2"


def test_cycle_detection() -> None:
    steps = [
        StepManifest(name="a", type="image.generate", inputs={"image": "step:b"}),
        StepManifest(name="b", type="image.generate", inputs={"image": "step:a"}),
    ]
    with pytest.raises(ValueError, match="Cycle"):
        topo_sort_steps(steps)


def test_character_profile_routing_prompt_and_validation() -> None:
    from videofactory.manifest import (
        build_character_profile_prompt,
        build_character_video_prompt,
        validate_character_profile_rule,
    )

    reg = ModelRegistry()
    chain = reg.route_chain("character.profile", routing_mode="cloud_first")
    assert [m.id for m in chain[:5]] == [
        "flow:nano-pro",
        "flow:nano2",
        "chatgpt_web:image",
        "gemini_web:image",
        "comfyui:flux2-klein-9b",
    ]

    # Short prompt wraps into fictional 4-panel studio turnaround layout
    wrapped = build_character_profile_prompt("silver fox with glowing blue eyes")
    assert "turnaround" in wrapped.lower()
    assert "close-up" in wrapped.lower()
    assert "side profile" in wrapped.lower()
    assert "back view" in wrapped.lower()
    assert "fictional" in wrapped.lower()
    assert "not depicting any real person" in wrapped.lower()

    # Turnaround prompt missing fictional framing gets prefixed while preserving turnaround body
    explicit_no_fictional = "Character model turnaround sheet: front, side, back on white background"
    prefixed_turnaround = build_character_profile_prompt(explicit_no_fictional)
    assert prefixed_turnaround.startswith("Original fictional AI-generated character")
    assert explicit_no_fictional in prefixed_turnaround

    # Already-explicit turnaround prompt with fictional declaration is kept verbatim
    explicit_with_fictional = (
        "Original fictional character model turnaround sheet: front, side, back on white background"
    )
    assert build_character_profile_prompt(explicit_with_fictional) == explicit_with_fictional

    # Moving-character video prompt gets explicit fictional declaration (idempotent)
    v_wrapped = build_character_video_prompt("maiden walks across moonlit pavilion")
    assert v_wrapped.startswith("Original fictional AI-generated character")
    assert "not depicting any real person" in v_wrapped.lower()
    assert "maiden walks across moonlit pavilion" in v_wrapped
    assert build_character_video_prompt(v_wrapped) == v_wrapped

    # has_character=True video without any profile reference is rejected
    bad_manifest = ProjectManifest(
        name="bad_char",
        steps=[
            StepManifest(
                name="action_clip",
                type="video.generate",
                has_character=True,
                prompt="fox runs across snow",
            )
        ],
    )
    with pytest.raises(ValueError, match="character.profile"):
        validate_character_profile_rule(bad_manifest)

    # Direct reference to character.profile passes
    direct_manifest = ProjectManifest(
        name="good_char_direct",
        steps=[
            StepManifest(name="hero_profile", type="character.profile", prompt="silver fox"),
            StepManifest(
                name="action_clip",
                type="video.generate",
                has_character=True,
                inputs={"refs": ["step:hero_profile"]},
                prompt="silver fox leaps gracefully",
            ),
        ],
    )
    validate_character_profile_rule(direct_manifest)

    # Transitive profile -> keyframe -> video passes
    transitive_manifest = ProjectManifest(
        name="good_char_transitive",
        steps=[
            StepManifest(name="hero_profile", type="character.profile", prompt="silver fox"),
            StepManifest(
                name="keyframe",
                type="image.generate",
                inputs={"refs": ["step:hero_profile"]},
                prompt="fox standing in pine forest",
            ),
            StepManifest(
                name="action_clip",
                type="video.generate",
                has_character=True,
                inputs={"image": "step:keyframe"},
                prompt="camera orbits around fox",
            ),
        ],
    )
    validate_character_profile_rule(transitive_manifest)

    # Example character_video_template.yaml validates and orders hero_profile_sheet first
    tpl = Path(__file__).resolve().parent.parent / "examples" / "character_video_template.yaml"
    loaded = load_manifest(tpl)
    ordered = topo_sort_steps(loaded.steps)
    names = [s.name for s in ordered]
    assert names.index("hero_profile_sheet") < names.index("hero_action_clip")


def test_edge_tts_permanently_banned(tmp_path: Path) -> None:
    from videofactory.providers.base import ErrorClass, ProviderError
    from videofactory.providers.local_media import generate_tts

    reg = ModelRegistry()
    for banned in ("local:edge-tts", "edge-tts"):
        with pytest.raises(ModelValidationError, match="permanently banned"):
            reg.resolve(banned)
        with pytest.raises(ModelValidationError, match="permanently banned"):
            reg.validate(banned)

    with pytest.raises(ProviderError) as exc:
        generate_tts("hello", tmp_path / "out.mp3")
    assert exc.value.error_class == ErrorClass.GUARDRAIL

    root = Path(__file__).resolve().parent.parent
    src_dir = root / "src" / "videofactory"
    for py_file in src_dir.rglob("*.py"):
        src_text = py_file.read_text(encoding="utf-8")
        assert "import edge_tts" not in src_text
        assert "from edge_tts" not in src_text

    manifest_paths = [
        root / "examples" / "character_video_template.yaml",
        root / "examples" / "frugal_demo_project.yaml",
        root / "examples" / "smoke_test_cloud_first.yaml",
        root / "projects" / "moonlit_jade_pavilion" / "project.yaml",
    ]
    for mpath in manifest_paths:
        raw_text = mpath.read_text(encoding="utf-8")
        assert "edge-tts" not in raw_text.lower()
        assert "arianeural" not in raw_text.lower()
        assert "sunhineural" not in raw_text.lower()
        loaded = load_manifest(mpath)
        assert all(s.type != "audio.tts" for s in loaded.steps)


def test_orchestrator_injects_fictional_declaration_for_character_video(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from videofactory.orchestrator import Orchestrator
    from videofactory.providers.base import AccountStatus, JobStatus, RemoteRef, StepSpec
    from videofactory.state import StateStore

    captured: list[tuple[str, str]] = []

    class _CaptureFlowStub:
        name = "flow"

        def preflight(self) -> AccountStatus:
            return AccountStatus(backend="flow", ready=True, detail="ok")

        def submit(self, step: StepSpec) -> RemoteRef:
            captured.append((step.step_type, step.prompt))
            ext = ".mp4" if step.step_type.startswith("video.") else ".png"
            out = tmp_path / f"{step.step_id}{ext}"
            out.write_bytes(b"fake-media")
            return RemoteRef(backend="flow", ref_id=step.step_id, metadata={"out_file": str(out)})

        def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
            return prev_ref

        def poll(self, ref: RemoteRef) -> JobStatus:
            return JobStatus(state="done")

        def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
            return [Path(ref.metadata["out_file"])]

    monkeypatch.setattr(
        "videofactory.orchestrator.verify_media",
        lambda p: {"kind": "av", "has_audio": True, "duration": 4.0},
    )
    orch = Orchestrator(
        workspace_root=tmp_path,
        state_store=StateStore(tmp_path / "state.sqlite"),
        providers={"flow": _CaptureFlowStub()},
    )
    manifest = ProjectManifest(
        name="fictional_char_test",
        steps=[
            StepManifest(
                name="sheet",
                type="character.profile",
                prompt="young woman in silver armor with emerald eyes",
            ),
            StepManifest(
                name="clip",
                type="video.generate",
                has_character=True,
                inputs={"refs": ["step:sheet"]},
                prompt="hero walks across moonlit bridge speaking calmly",
            ),
        ],
    )
    outputs = orch.run(manifest)
    assert outputs["sheet"][0].is_file()
    assert outputs["clip"][0].is_file()
    assert len(captured) == 2
    for stype, submitted_prompt in captured:
        lower = submitted_prompt.lower()
        assert "fictional" in lower, f"Missing fictional declaration in {stype}"
        assert "not depicting any real person" in lower, f"Missing non-real-person guard in {stype}"
