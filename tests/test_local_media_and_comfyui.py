"""Real FFmpeg/Pillow/ffprobe tests, Studio auth/host tests, ComfyUI tests, and MCP stdio tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient
from PIL import Image

from videofactory.cli import main as vf_cli
from videofactory.providers.base import ErrorClass, ProviderError, RemoteRef, StepSpec
from videofactory.providers.comfyui import ComfyUIProvider
from videofactory.providers.local_media import (
    assemble_video,
    find_ffmpeg_bin,
    generate_synthetic_clip,
    verify_media,
)
from videofactory.studio import create_app


def _ffprobe_streams(path: Path) -> list[dict]:
    ffprobe = find_ffmpeg_bin("ffprobe")
    proc = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,sample_rate,channels",
         "-show_entries", "format=duration", "-of", "json", str(path)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(proc.stdout)
    return data.get("streams") or [], float(data.get("format", {}).get("duration") or 0.0)


def test_generate_synthetic_clip_offline_1080p_48khz(tmp_path: Path) -> None:
    out = tmp_path / "synth.mp4"
    result = generate_synthetic_clip(out, duration=1.0)
    assert result.is_file()
    info = verify_media(result)
    assert info["kind"] == "av"
    assert info["has_audio"] is True
    streams, duration = _ffprobe_streams(result)
    video = [s for s in streams if s["codec_type"] == "video"]
    audio = [s for s in streams if s["codec_type"] == "audio"]
    assert len(video) == 1 and video[0]["width"] == 1920 and video[0]["height"] == 1080
    assert len(audio) == 1 and audio[0]["sample_rate"] == "48000" and audio[0]["channels"] == 2
    assert 0.9 <= duration <= 1.2

    with pytest.raises(ValueError):
        generate_synthetic_clip(tmp_path / "bad.mp4", source="not-a-source")
    with pytest.raises(ValueError):
        generate_synthetic_clip(tmp_path / "bad.mp4", duration=0)


def test_vf_run_hello_offline_end_to_end(tmp_path: Path) -> None:
    example = Path(__file__).resolve().parent.parent / "examples" / "hello_offline.yaml"
    assert example.is_file()
    runner = CliRunner()
    started = time.monotonic()
    result = runner.invoke(vf_cli, ["--workspace", str(tmp_path), "run", str(example)])
    elapsed = time.monotonic() - started
    assert result.exit_code == 0, result.output
    assert elapsed < 10, f"hello_offline took {elapsed:.1f}s, over the 10s offline-demo budget"
    outputs = json.loads(result.output)
    final_paths = outputs["final_mp4"]
    assert len(final_paths) == 1
    final = Path(final_paths[0])
    assert final.is_file()
    info = verify_media(final)
    assert info["kind"] == "av"
    assert info["has_audio"] is True
    streams, duration = _ffprobe_streams(final)
    video = [s for s in streams if s["codec_type"] == "video"]
    audio = [s for s in streams if s["codec_type"] == "audio"]
    assert len(video) == 1 and video[0]["width"] == 1920 and video[0]["height"] == 1080
    assert len(audio) == 1 and audio[0]["sample_rate"] == "48000"
    assert 2.5 <= duration <= 3.5


def test_real_ffmpeg_assemble_and_ffprobe_verify(tmp_path: Path) -> None:
    img1 = tmp_path / "frame1.png"
    img2 = tmp_path / "frame2.png"
    Image.new("RGB", (640, 360), color=(255, 60, 20)).save(img1)
    Image.new("RGB", (640, 360), color=(20, 120, 255)).save(img2)

    ffmpeg = find_ffmpeg_bin("ffmpeg")
    vo = tmp_path / "vo.wav"
    subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            str(vo),
        ],
        stdin=subprocess.DEVNULL,
        check=True,
        capture_output=True,
    )

    out_mp4 = tmp_path / "assembled.mp4"
    result = assemble_video([img1, img2], out_mp4, voiceover_path=vo, width=640, height=360, fps=24)
    assert result.is_file()
    info = verify_media(result)
    assert info["kind"] == "av"
    assert info["duration"] > 4.0
    assert info["streams"] >= 2

    # Native audio clip preservation
    av_clip = tmp_path / "clip_with_audio.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=320x240:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:duration=2",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(av_clip),
        ],
        stdin=subprocess.DEVNULL,
        check=True,
        capture_output=True,
    )
    out_av = tmp_path / "assembled_native_audio.mp4"
    res2 = assemble_video([av_clip, img1], out_av, width=640, height=360, fps=24)
    info2 = verify_media(res2)
    assert info2["has_audio"] is True
    assert info2["duration"] > 4.0

    # PDF verification check
    pdf = tmp_path / "slides.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    assert verify_media(pdf)["kind"] == "document"
    bad_pdf = tmp_path / "bad.pdf"
    bad_pdf.write_bytes(b"NOTAPDF")
    with pytest.raises(ProviderError):
        verify_media(bad_pdf)


def test_studio_fastapi_auth_and_trusted_host(tmp_path: Path) -> None:
    app = create_app(tmp_path, token="test-secret-token")
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 401
        r_ok = client.get("/api/health", headers={"X-VF-Token": "test-secret-token"})
        assert r_ok.status_code == 200
        assert "browser_detected" in r_ok.json()
        assert client.get("/api/budget", headers={"X-VF-Token": "test-secret-token"}).status_code == 200
        assert client.get("/api/breakers", headers={"X-VF-Token": "test-secret-token"}).status_code == 200
        # DNS rebinding Host header rejected
        assert client.get("/", headers={"Host": "evil.example.com"}).status_code == 400


def test_comfyui_poll_filters_temp_and_fails_on_missing_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    prov = ComfyUIProvider("http://127.0.0.1:8188")

    # Missing placeholder raises PRE_SUBMIT
    with pytest.raises(ProviderError) as exc:
        prov._build_workflow(
            StepSpec(step_id="c1", name="up", step_type="image.upscale", backend="comfyui", model_id="comfyui:4x-ultrasharp")
        )
    assert exc.value.error_class == ErrorClass.PRE_SUBMIT

    # Temp outputs are ignored; prompt missing from history+queue fails fast
    monkeypatch.setattr(
        prov,
        "_get",
        lambda path, **kw: {
            "p1": {
                "status": {"completed": True},
                "outputs": {"4": {"images": [{"filename": "tmp.png", "type": "temp"}]}},
            }
        }
        if path == "/history/p1"
        else ({} if path.startswith("/history/") else {"queue_running": [], "queue_pending": []}),
    )
    assert prov.poll(RemoteRef(backend="comfyui", ref_id="p1")).state == "failed"
    assert prov.poll(RemoteRef(backend="comfyui", ref_id="missing")).state == "failed"


def test_live_comfyui_preflight_readonly() -> None:
    comfy = ComfyUIProvider("http://127.0.0.1:8188")
    status = comfy.preflight()
    if not status.ready:
        pytest.skip(f"Local ComfyUI not reachable: {status.detail}")
    assert "model_folders" in status.extra
    assert "checkpoints" in status.extra["model_folders"]


def test_vf_mcp_stdio_async_tools_end_to_end() -> None:
    import asyncio
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    root = Path(__file__).resolve().parent.parent
    vf_name = "vf.exe" if os.name == "nt" else "vf"
    vf_exe = Path(sys.executable).parent / vf_name
    if not vf_exe.is_file():
        found_vf = shutil.which("vf")
        vf_exe = Path(found_vf) if found_vf else root / ".venv" / "Scripts" / vf_name
    if not vf_exe.is_file():
        pytest.skip(f"vf CLI binary not found ({vf_exe})")

    async def _run() -> None:
        params = StdioServerParameters(
            command=str(vf_exe),
            args=["--workspace", str(root), "mcp"],
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init = await session.initialize()
                assert init.server_info.name == "videofactory"

                res_cb = await session.call_tool("vf_circuit_breaker_status", {})
                assert not getattr(res_cb, "is_error", False)

                res_comfy = await session.call_tool("vf_comfy_status", {})
                assert not getattr(res_comfy, "is_error", False)
                comfy_data = json.loads(res_comfy.content[0].text)
                assert isinstance(comfy_data.get("ready"), bool)
                assert "detail" in comfy_data

    asyncio.run(_run())
