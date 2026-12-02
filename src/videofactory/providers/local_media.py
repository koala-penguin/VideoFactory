"""Local free media utilities: FFprobe verification and FFmpeg 48kHz native-audio assembly."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import warnings
from pathlib import Path
from typing import Any

from PIL import Image

from .base import ErrorClass, ProviderError


def find_ffmpeg_bin(name: str = "ffmpeg") -> str:
    found = shutil.which(name)
    if found:
        return found
    cand = Path("C:/ffmpeg/bin") / f"{name}.exe"
    if cand.is_file():
        return str(cand)
    raise FileNotFoundError(f"{name} binary not found on PATH or C:\\ffmpeg\\bin")


def verify_media(path: Path) -> dict[str, Any]:
    """Verify non-zero size and readable media structure via Pillow, PDF header, or ffprobe."""
    p = Path(path)
    if not p.is_file() or p.stat().st_size == 0:
        raise ProviderError(f"Media file missing or empty: {p}", error_class=ErrorClass.POST_SUBMIT)
    ext = p.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".jfif", ".webp", ".bmp"):
        with Image.open(p) as im:
            im.verify()
        with Image.open(p) as im2:
            return {"kind": "image", "width": im2.width, "height": im2.height, "bytes": p.stat().st_size}
    if ext in (".txt", ".md", ".json", ".srt"):
        return {"kind": "text", "bytes": p.stat().st_size}
    if ext == ".pdf":
        with open(p, "rb") as fh:
            hdr = fh.read(5)
        if hdr != b"%PDF-":
            raise ProviderError(f"Invalid PDF header in {p}", error_class=ErrorClass.POST_SUBMIT)
        return {"kind": "document", "bytes": p.stat().st_size}

    ffprobe = find_ffmpeg_bin("ffprobe")
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration,size:stream=codec_type,codec_name,width,height",
                "-of",
                "json",
                str(p),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ProviderError(f"ffprobe timed out on {p}", error_class=ErrorClass.POST_SUBMIT) from exc
    if proc.returncode != 0:
        raise ProviderError(
            f"ffprobe failed on {p}: {proc.stderr}",
            error_class=ErrorClass.POST_SUBMIT,
        )
    data = json.loads(proc.stdout)
    streams = data.get("streams") or []
    if not streams:
        raise ProviderError(f"No media streams found in {p}", error_class=ErrorClass.POST_SUBMIT)
    return {
        "kind": "av",
        "duration": float(data.get("format", {}).get("duration") or 0.0),
        "streams": len(streams),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
        "bytes": p.stat().st_size,
    }


_EDGE_TTS_BAN_MSG = (
    "Edge TTS is permanently banned in VideoFactory. Embed speech, dialogue, and soundscape "
    "directly in video AI prompts (Google Flow Omni 1.2/Veo 3.1, Gemini Web Veo, ComfyUI LTX-2.5/"
    "MiniMax-H3) or use a local ComfyUI neural voice workflow (VibeVoice / SoulX-Podcast)."
)

# FFmpeg lavfi video sources allowed for synthetic clips. Kept as an allowlist so a
# manifest param can never inject an arbitrary lavfi filter graph.
_SYNTHETIC_SOURCES: dict[str, str] = {
    "testsrc2": "testsrc2",
    "testsrc": "testsrc",
    "smptebars": "smptebars",
}


def generate_synthetic_clip(
    out_path: Path,
    *,
    duration: float = 3.0,
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
    source: str = "testsrc2",
    frequency: float = 440.0,
) -> Path:
    """Generate a short synthetic clip with FFmpeg lavfi sources, fully offline.

    Video comes from a test-pattern source (``testsrc2`` by default) and audio from a
    sine tone, mixed to 48 kHz stereo AAC — the same shape as a real clip, so the
    offline demo exercises the whole ``vf run`` path (routing, local steps, assembly)
    with zero logins, zero network calls, and zero credits.
    """
    if source not in _SYNTHETIC_SOURCES:
        raise ValueError(
            f"Unknown synthetic source '{source}' (allowed: {', '.join(sorted(_SYNTHETIC_SOURCES))})"
        )
    if not 0 < float(duration) <= 30:
        raise ValueError(f"Synthetic clip duration must be in (0, 30] seconds, got {duration}")
    if int(width) <= 0 or int(height) <= 0 or int(fps) <= 0:
        raise ValueError(f"Synthetic clip needs positive width/height/fps, got {width}x{height}@{fps}")
    if not 20.0 <= float(frequency) <= 20000.0:
        raise ValueError(f"Synthetic tone frequency must be in [20, 20000] Hz, got {frequency}")

    ffmpeg = find_ffmpeg_bin("ffmpeg")
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    dur = f"{float(duration):g}"
    cmd = [
        ffmpeg,
        "-nostdin",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"{_SYNTHETIC_SOURCES[source]}=size={int(width)}x{int(height)}:rate={int(fps)}:duration={dur}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency={float(frequency):g}:sample_rate=48000:duration={dur}",
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-shortest",
        str(out),
    ]
    _run_ffmpeg(cmd, context_label="synthetic clip")
    verify_media(out)
    return out


async def generate_tts_async(
    text: str,
    out_path: Path,
    *,
    voice: str = "",
    rate: str = "+0%",
) -> Path:
    """Blocked stub: Edge TTS is permanently banned; prefer native video AI audio."""
    raise ProviderError(_EDGE_TTS_BAN_MSG, error_class=ErrorClass.GUARDRAIL, charged="no")


def generate_tts(
    text: str,
    out_path: Path,
    *,
    voice: str = "",
    rate: str = "+0%",
) -> Path:
    """Blocked stub: Edge TTS is permanently banned; prefer native video AI audio."""
    raise ProviderError(_EDGE_TTS_BAN_MSG, error_class=ErrorClass.GUARDRAIL, charged="no")


def _concat_quote(path: Path) -> str:
    return path.resolve().as_posix().replace("'", "'\\''")


def _run_ffmpeg(cmd: list[str], *, context_label: str) -> None:
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ProviderError(
            f"FFmpeg {context_label} timed out after 600s",
            error_class=ErrorClass.POST_SUBMIT,
        ) from exc
    if res.returncode != 0:
        raise ProviderError(
            f"FFmpeg {context_label} failed: {res.stderr[-600:]}",
            error_class=ErrorClass.POST_SUBMIT,
        )


def assemble_video(
    clips: list[Path],
    out_path: Path,
    *,
    voiceover_path: Path | None = None,
    music_path: Path | None = None,
    music_volume: float = 0.18,
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
) -> Path:
    """Normalize heterogeneous clips (ComfyUI + Flow + Gemini Web) and assemble MP4 via FFmpeg."""
    if not clips:
        raise ValueError("assemble_video requires at least one clip")
    if voiceover_path is not None and not Path(voiceover_path).is_file():
        raise FileNotFoundError(f"Voiceover file not found: {voiceover_path}")
    if music_path is not None and not Path(music_path).is_file():
        raise FileNotFoundError(f"Music file not found: {music_path}")

    ffmpeg = find_ffmpeg_bin("ffmpeg")
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="vf_asm_") as tmpdir:
        tmp = Path(tmpdir)
        norm_clips: list[Path] = []
        for idx, clip in enumerate(clips):
            c = Path(clip)
            if not c.is_file():
                raise FileNotFoundError(f"Clip not found: {c}")
            is_still = c.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp")
            has_audio = False
            clip_dur = 3.0
            if not is_still:
                info = verify_media(c)
                has_audio = bool(info.get("has_audio"))
                clip_dur = float(info.get("duration") or 0.0)

            norm = tmp / f"norm_{idx:03d}.mp4"
            vf = (
                f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,"
                f"fps={fps},format=yuv420p"
            )
            cmd = [ffmpeg, "-nostdin", "-y"]
            if is_still:
                cmd.extend(["-loop", "1", "-t", "3", "-i", str(c)])
            else:
                cmd.extend(["-i", str(c)])

            if has_audio:
                af = "aresample=48000:async=1,aformat=sample_fmts=fltp:channel_layouts=stereo,apad"
                cmd.extend(["-vf", vf, "-af", af, "-map", "0:v:0", "-map", "0:a:0"])
                if clip_dur > 0:
                    cmd.extend(["-t", f"{clip_dur:.3f}"])
                else:
                    cmd.append("-shortest")
            else:
                cmd.extend(
                    [
                        "-f",
                        "lavfi",
                        "-i",
                        "anullsrc=channel_layout=stereo:sample_rate=48000",
                        "-vf",
                        vf,
                        "-map",
                        "0:v:0",
                        "-map",
                        "1:a:0",
                        "-shortest",
                    ]
                )

            cmd.extend(
                [
                    "-c:v",
                    "libx264",
                    "-preset",
                    "fast",
                    "-crf",
                    "18",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    str(norm),
                ]
            )
            _run_ffmpeg(cmd, context_label=f"normalize ({c.name})")
            norm_clips.append(norm)

        concat_txt = tmp / "concat.txt"
        concat_txt.write_text(
            "\n".join(f"file '{_concat_quote(p)}'" for p in norm_clips),
            encoding="utf-8",
        )
        stitched = tmp / "stitched.mp4"
        _run_ffmpeg(
            [
                ffmpeg,
                "-nostdin",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_txt),
                "-c",
                "copy",
                str(stitched),
            ],
            context_label="concat",
        )

        if voiceover_path is None and music_path is None:
            shutil.copy2(stitched, out)
        else:
            vid_dur = verify_media(stitched).get("duration", 0.0)
            if voiceover_path is not None:
                vo_dur = verify_media(Path(voiceover_path)).get("duration", 0.0)
                if vid_dur > 0 and vo_dur > vid_dur:
                    warnings.warn(
                        f"Voiceover duration ({vo_dur:.1f}s) exceeds video ({vid_dur:.1f}s) and will be truncated.",
                        stacklevel=2,
                    )

            cmd = [ffmpeg, "-nostdin", "-y", "-i", str(stitched)]
            filter_parts: list[str] = ["[0:a]volume=1.0[base_a]"]
            audio_inputs: list[str] = ["[base_a]"]
            in_idx = 1
            if voiceover_path is not None:
                cmd.extend(["-i", str(voiceover_path)])
                filter_parts.append(f"[{in_idx}:a]volume=1.0,apad[vo]")
                audio_inputs.append("[vo]")
                in_idx += 1
            if music_path is not None:
                cmd.extend(["-stream_loop", "-1", "-i", str(music_path)])
                filter_parts.append(f"[{in_idx}:a]volume={music_volume}[bgm]")
                audio_inputs.append("[bgm]")
                in_idx += 1
            filter_parts.append(
                f"{''.join(audio_inputs)}amix=inputs={len(audio_inputs)}:duration=first:normalize=0,alimiter=limit=0.95[aout]"
            )
            cmd.extend(
                [
                    "-filter_complex",
                    ";".join(filter_parts),
                    "-map",
                    "0:v:0",
                    "-map",
                    "[aout]",
                    "-shortest",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    str(out),
                ]
            )
            _run_ffmpeg(cmd, context_label="audio mix")

    verify_media(out)
    return out
