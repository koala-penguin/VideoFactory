"""Real FFmpeg/Pillow/ffprobe tests, Studio auth/host tests, ComfyUI tests, and MCP stdio tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from videofactory.providers.base import ErrorClass, ProviderError, RemoteRef, StepSpec
from videofactory.providers.comfyui import ComfyUIProvider
from videofactory.providers.local_media import assemble_video, find_ffmpeg_bin, verify_media
from videofactory.studio import create_app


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


def test_assemble_bounds_silent_still_clips_by_duration(tmp_path, monkeypatch):
    """A still image gets a silent track from the endless anullsrc. The normalize step must
    cut it with an explicit -t, because -shortest alone can overshoot while libx264 still
    buffers frames (seen on Windows CI as ~1.5 s of extra silence per still)."""
    import videofactory.providers.local_media as lm

    commands: list[list[str]] = []

    def fake_run(cmd, *, context_label):
        commands.append(list(cmd))
        Path(cmd[-1]).write_bytes(b"x")

    monkeypatch.setattr(lm, "find_ffmpeg_bin", lambda name: name)
    monkeypatch.setattr(lm, "_run_ffmpeg", fake_run)
    monkeypatch.setattr(lm, "verify_media", lambda path: {"kind": "av", "duration": 3.0})
    still = tmp_path / "card.png"
    still.write_bytes(b"png")

    lm.assemble_video([still], tmp_path / "out.mp4", width=320, height=180, fps=24)

    normalize = commands[0]
    assert "anullsrc=channel_layout=stereo:sample_rate=48000" in normalize
    assert "-shortest" not in normalize
    t_args = [normalize[i + 1] for i, a in enumerate(normalize) if a == "-t"]
    assert t_args == ["3", "3.000"]  # input loop length, then output bound
    assert (tmp_path / "out.mp4").is_file()
