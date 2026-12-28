"""Local free media utilities: FFprobe verification, FFmpeg 48kHz native-audio assembly,
and synthetic offline test media (lavfi clips, Pillow gradient cards)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import warnings
from collections.abc import Mapping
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


# --- Synthetic offline media (no logins, no GPU, no network) ---------------------------------

SYNTHETIC_VIDEO_PATTERNS: frozenset[str] = frozenset(
    {"testsrc2", "testsrc", "smptebars", "smptehdbars", "rgbtestsrc", "mandelbrot", "life", "color"}
)
_COLOR_RE = re.compile(r"^(?:#[0-9A-Fa-f]{6}|[A-Za-z]{3,20})$")


def _int_problem(value: Any, name: str, lo: int, hi: int) -> str | None:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return f"Synthetic media param '{name}' must be an integer, got {value!r}"
    return None if lo <= num <= hi else f"Synthetic media param '{name}'={num} is outside [{lo}, {hi}]"


def _float_problem(value: Any, name: str, lo: float, hi: float) -> str | None:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return f"Synthetic media param '{name}' must be a number, got {value!r}"
    return None if lo <= num <= hi else f"Synthetic media param '{name}'={num} is outside [{lo}, {hi}]"


def _color_problem(value: Any, name: str) -> str | None:
    if _COLOR_RE.match(str(value).strip()):
        return None
    return f"Synthetic media param '{name}'={value!r} must be a color name or #RRGGBB"


def _pre_submit(problems: list[str]) -> None:
    if problems:
        raise ProviderError(problems[0], error_class=ErrorClass.PRE_SUBMIT, charged="no")


def synthetic_video_kwargs(params: Mapping[str, Any]) -> dict[str, Any]:
    """A ``video.synthetic`` step's params with their defaults, as :func:`generate_synthetic_video` takes them."""
    return {
        "pattern": str(params.get("pattern", "testsrc2")),
        "duration": params.get("duration", 3.0),
        "width": params.get("width", 1280),
        "height": params.get("height", 720),
        "fps": params.get("fps", 30),
        "tone_hz": params.get("tone_hz", 440.0),
        "color": str(params.get("color", "black")),
    }


def synthetic_image_kwargs(params: Mapping[str, Any]) -> dict[str, Any]:
    """An ``image.synthetic`` step's params with their defaults, as :func:`generate_synthetic_image` takes them."""
    return {
        "width": params.get("width", 1280),
        "height": params.get("height", 720),
        "color_a": str(params.get("color_a", "#1B2A4A")),
        "color_b": str(params.get("color_b", "#F2A65A")),
        "direction": str(params.get("direction", "horizontal")),
    }


def synthetic_video_problems(
    *, pattern: str, duration: Any, width: Any, height: Any, fps: Any, tone_hz: Any, color: str,
) -> list[str]:
    """Every problem :func:`generate_synthetic_video` would refuse, in the order it checks them."""
    problems = []
    if pattern not in SYNTHETIC_VIDEO_PATTERNS:
        problems.append(f"Unknown synthetic video pattern '{pattern}' (allowed: {sorted(SYNTHETIC_VIDEO_PATTERNS)})")
    sizes = [_float_problem(duration, "duration", 0.5, 60.0), _int_problem(width, "width", 64, 3840),
             _int_problem(height, "height", 64, 2160), _int_problem(fps, "fps", 1, 60),
             _float_problem(tone_hz, "tone_hz", 0.0, 20000.0)]
    problems += [p for p in sizes if p]
    if sizes[1] is None and sizes[2] is None and (int(width) % 2 or int(height) % 2):
        problems.append(f"Synthetic video size {int(width)}x{int(height)} must use even dimensions for yuv420p")
    if pattern == "color" and (bad := _color_problem(color, "color")):
        problems.append(bad)
    return problems


def synthetic_image_problems(*, width: Any, height: Any, color_a: str, color_b: str, direction: str) -> list[str]:
    """Every problem :func:`generate_synthetic_image` would refuse, in the order it checks them."""
    from PIL import ImageColor

    problems = [p for p in (_int_problem(width, "width", 16, 7680), _int_problem(height, "height", 16, 4320)) if p]
    if direction not in ("horizontal", "vertical"):
        problems.append(f"Synthetic image direction must be 'horizontal' or 'vertical', got {direction!r}")
    for value, name in ((color_a, "color_a"), (color_b, "color_b")):
        bad = _color_problem(value, name)
        if bad is None:
            try:
                ImageColor.getrgb(str(value).strip())
            except ValueError as exc:
                bad = str(exc)
        if bad:
            problems.append(bad)
    return problems


def generate_synthetic_video(
    out_path: Path,
    *,
    pattern: str = "testsrc2",
    duration: float = 3.0,
    width: int = 1280,
    height: int = 720,
    fps: int = 30,
    tone_hz: float = 440.0,
    color: str = "black",
) -> Path:
    """Render an FFmpeg lavfi test clip with an optional 48 kHz stereo sine tone.

    Used by the no-login offline demo (`examples/hello_offline.yaml`): every value is
    validated against an allowlist before it reaches the lavfi graph.
    """
    _pre_submit(synthetic_video_problems(pattern=pattern, duration=duration, width=width, height=height, fps=fps,
                                         tone_hz=tone_hz, color=color))
    dur, w, h, rate, tone = float(duration), int(width), int(height), int(fps), float(tone_hz)

    if pattern == "color":
        src = f"color=c={str(color).strip()}:s={w}x{h}:r={rate}:d={dur:.3f}"
    else:
        src = f"{pattern}=s={w}x{h}:r={rate}:d={dur:.3f}"
    if tone > 0:
        audio_src = f"sine=frequency={tone:g}:sample_rate=48000:duration={dur:.3f}"
        audio_filter = ["-af", "aformat=sample_fmts=fltp:channel_layouts=stereo"]
    else:
        audio_src = f"anullsrc=channel_layout=stereo:sample_rate=48000:d={dur:.3f}"
        audio_filter = []

    ffmpeg = find_ffmpeg_bin("ffmpeg")
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-nostdin",
        "-y",
        "-f",
        "lavfi",
        "-i",
        src,
        "-f",
        "lavfi",
        "-i",
        audio_src,
        *audio_filter,
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-t",
        f"{dur:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",
        str(out),
    ]
    _run_ffmpeg(cmd, context_label=f"synthetic video ({pattern})")
    verify_media(out)
    return out


def generate_synthetic_image(
    out_path: Path,
    *,
    width: int = 1280,
    height: int = 720,
    color_a: str = "#1B2A4A",
    color_b: str = "#F2A65A",
    direction: str = "horizontal",
) -> Path:
    """Render a text-free two-color gradient card with Pillow (no FFmpeg, no network)."""
    from PIL import ImageColor

    _pre_submit(synthetic_image_problems(width=width, height=height, color_a=color_a, color_b=color_b,
                                         direction=direction))
    w, h = int(width), int(height)
    start = ImageColor.getrgb(str(color_a).strip())[:3]
    end = ImageColor.getrgb(str(color_b).strip())[:3]

    steps = w if direction == "horizontal" else h
    strip = Image.new("RGB", (steps, 1) if direction == "horizontal" else (1, steps))
    denom = max(steps - 1, 1)
    for i in range(steps):
        t = i / denom
        px = tuple(round(a + (b - a) * t) for a, b in zip(start, end))
        strip.putpixel((i, 0) if direction == "horizontal" else (0, i), px)
    img = strip.resize((w, h), Image.Resampling.NEAREST)

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG")
    verify_media(out)
    return out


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
                    ]
                )
                # anullsrc never ends, and -shortest alone can overshoot while libx264
                # still holds frames, leaving trailing silence that drifts the cut.
                # Bound the output explicitly whenever the clip length is known.
                if clip_dur > 0:
                    cmd.extend(["-t", f"{clip_dur:.3f}"])
                else:
                    cmd.append("-shortest")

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
