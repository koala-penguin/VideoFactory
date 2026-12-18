"""No-login offline demo: synthetic local media + end-to-end `examples/hello_offline.yaml` run."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner
from PIL import Image

from videofactory.cli import main as vf_main
from videofactory.manifest import load_manifest, resolve_step_chain
from videofactory.models import ModelRegistry
from videofactory.orchestrator import Orchestrator
from videofactory.providers.base import ErrorClass, ProviderError
from videofactory.providers.local_media import (
    generate_synthetic_image,
    generate_synthetic_video,
    verify_media,
)
from videofactory.state import StateStore

HELLO_OFFLINE = Path(__file__).resolve().parents[1] / "examples" / "hello_offline.yaml"

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="FFmpeg/ffprobe not on PATH",
)


def _no_provider(backend: str, account: str):
    raise AssertionError(f"offline demo must never touch a provider (asked for '{backend}')")


def test_hello_offline_routes_only_to_local_backend() -> None:
    manifest = load_manifest(HELLO_OFFLINE)
    registry = ModelRegistry()
    assert manifest.steps, "demo manifest has no steps"
    for mode in ("cloud_first", "local_first"):
        for step in manifest.steps:
            chain = resolve_step_chain(step, registry, routing_mode=mode)
            assert {spec.backend for spec in chain} == {"local"}, (step.name, mode)
            assert all(spec.cost_class == "free" for spec in chain)


def test_synthetic_image_gradient_endpoints(tmp_path: Path) -> None:
    out = generate_synthetic_image(
        tmp_path / "card.png", width=320, height=180, color_a="#000000", color_b="#FFFFFF"
    )
    with Image.open(out) as im:
        assert im.size == (320, 180)
        assert im.getpixel((0, 90)) == (0, 0, 0)
        assert im.getpixel((319, 90)) == (255, 255, 255)

    vert = generate_synthetic_image(
        tmp_path / "v.png", width=64, height=100, color_a="red", color_b="blue", direction="vertical"
    )
    with Image.open(vert) as im:
        assert im.getpixel((10, 0)) == (255, 0, 0)
        assert im.getpixel((10, 99)) == (0, 0, 255)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"color_a": "#12345"},
        {"color_b": "red;drop"},
        {"direction": "diagonal"},
        {"width": 0},
        {"height": "tall"},
    ],
)
def test_synthetic_image_rejects_bad_params(tmp_path: Path, kwargs: dict) -> None:
    with pytest.raises(ProviderError) as info:
        generate_synthetic_image(tmp_path / "bad.png", **kwargs)
    assert info.value.error_class == ErrorClass.PRE_SUBMIT
    assert info.value.charged == "no"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"pattern": "testsrc2,drawtext=text=x"},
        {"pattern": "movie"},
        {"pattern": "color", "color": "red:s=10x10"},
        {"width": 641},
        {"duration": 0},
        {"duration": 3600},
        {"fps": 240},
        {"tone_hz": -5},
    ],
)
def test_synthetic_video_rejects_unsafe_or_out_of_range_params(tmp_path: Path, kwargs: dict) -> None:
    with pytest.raises(ProviderError) as info:
        generate_synthetic_video(tmp_path / "bad.mp4", **kwargs)
    assert info.value.error_class == ErrorClass.PRE_SUBMIT
    assert info.value.charged == "no"
    assert not (tmp_path / "bad.mp4").exists()


@needs_ffmpeg
def test_synthetic_video_has_48khz_stereo_tone_or_silence(tmp_path: Path) -> None:
    toned = generate_synthetic_video(
        tmp_path / "tone.mp4", pattern="smptebars", duration=1, width=320, height=180, fps=24, tone_hz=440
    )
    info = verify_media(toned)
    assert info["has_audio"] is True
    assert 0.9 <= info["duration"] <= 1.2

    silent = generate_synthetic_video(
        tmp_path / "silent.mp4", pattern="color", color="#336699", duration=1, width=320, height=180, tone_hz=0
    )
    assert verify_media(silent)["has_audio"] is True


@needs_ffmpeg
def test_hello_offline_end_to_end_without_providers(tmp_path: Path) -> None:
    manifest = load_manifest(HELLO_OFFLINE)
    db = StateStore(tmp_path / "state.sqlite")
    try:
        orch = Orchestrator(
            workspace_root=tmp_path, state_store=db, providers={}, provider_factory=_no_provider
        )
        planned = orch.plan(manifest)
        assert {p.backend for p in planned} == {"local"}

        outputs = orch.run(manifest)
        final = outputs["final_cut"][0]
        info = verify_media(final)
        assert info["has_audio"] is True
        # 3s title card + 2s bars + 3s motion pattern
        assert 7.5 <= info["duration"] <= 8.6
        assert outputs["title_card"][0].suffix == ".png"

        # Second run is a pure cache hit: same finished asset, still no providers touched.
        again = orch.run(manifest)
        assert again["final_cut"] == outputs["final_cut"]
        assert all(p.cached for p in orch.plan(manifest))
    finally:
        db.close()


@needs_ffmpeg
def test_vf_cli_runs_hello_offline(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        vf_main, ["--workspace", str(tmp_path), "run", str(HELLO_OFFLINE)], catch_exceptions=False
    )
    assert result.exit_code == 0, result.output
    finals = list((tmp_path / "outputs" / "local").glob("*_final_cut.mp4"))
    assert len(finals) == 1
    assert verify_media(finals[0])["has_audio"] is True
