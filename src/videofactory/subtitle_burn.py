"""Hard-burn subtitles into a video with FFmpeg + libass (`vf subtitle burn`).

The subtitle file (SRT or ASS) is first rewritten as ASS sized to the video's own resolution, in a
private temporary folder. FFmpeg then runs with that folder as its working directory and loads
``subs.ass`` by relative name, so drive letters, spaces, quotes and other characters that need
filtergraph escaping never appear in the ``-vf`` argument (the classic Windows ``C:`` pitfall).
Video is re-encoded with libx264; audio streams are copied untouched.
"""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
from pathlib import Path

from .providers.local_media import find_ffmpeg_bin
from .subtitles import SubtitleError, read_subtitles, shift_cues, write_subtitles

X264_PRESETS = (
    "ultrafast",
    "superfast",
    "veryfast",
    "faster",
    "fast",
    "medium",
    "slow",
    "slower",
    "veryslow",
)


class BurnError(RuntimeError):
    """FFmpeg could not burn the subtitles (missing tool, libass, bad input or encode failure)."""


def _run(cmd: list[str], *, cwd: Path | None = None, timeout: float) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise BurnError(f"{Path(cmd[0]).name} timed out after {timeout:g}s") from exc


def has_libass(ffmpeg: str | None = None) -> bool:
    """True when this FFmpeg build has the libass ``ass`` filter."""
    try:
        exe = ffmpeg or find_ffmpeg_bin("ffmpeg")
    except FileNotFoundError:
        return False
    proc = _run([exe, "-hide_banner", "-filters"], timeout=30)
    return proc.returncode == 0 and any(
        line.split()[1:2] == ["ass"] for line in proc.stdout.splitlines() if line.strip()
    )


def probe_video_size(video: Path) -> tuple[int, int]:
    """Width and height of the first video stream."""
    ffprobe = find_ffmpeg_bin("ffprobe")
    proc = _run(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
         "-of", "json", str(Path(video).resolve())],
        timeout=30,
    )
    if proc.returncode != 0:
        raise BurnError(f"ffprobe could not read {video}: {proc.stderr.strip()}")
    streams = json.loads(proc.stdout or "{}").get("streams") or []
    if not streams or not streams[0].get("width") or not streams[0].get("height"):
        raise BurnError(f"No video stream in {video}")
    return int(streams[0]["width"]), int(streams[0]["height"])


def burn_subtitles(
    video: Path,
    subtitles: Path,
    out_file: Path,
    *,
    font: str = "Arial",
    font_size: int | None = None,
    crf: int = 18,
    preset: str = "medium",
    timeout: float = 3600.0,
) -> Path:
    """Burn ``subtitles`` (.srt, .ass or .vtt) into ``video`` and write ``out_file`` (MP4/MKV/MOV).

    ``font`` must be installed on the machine (libass falls back to a system font for missing
    glyphs, but a CJK font such as "Malgun Gothic", "Noto Sans CJK KR" or "Yu Gothic" gives the
    most even result for Korean, Japanese or Chinese). Location titles keep their top-left style.
    """
    video = Path(video)
    subtitles = Path(subtitles)
    out_file = Path(out_file)
    if not video.is_file():
        raise BurnError(f"Video not found: {video}")
    if not subtitles.is_file():
        raise BurnError(f"Subtitle file not found: {subtitles}")
    if out_file.resolve() == video.resolve():
        raise BurnError("Output must be a different file from the input video")
    if not 0 <= crf <= 51:
        raise BurnError("crf must be between 0 and 51")
    if preset not in X264_PRESETS:
        raise BurnError(f"Unknown x264 preset {preset!r}")

    ffmpeg = find_ffmpeg_bin("ffmpeg")
    if not has_libass(ffmpeg):
        raise BurnError("This FFmpeg build has no libass 'ass' filter; install a full FFmpeg build")
    try:
        cues = read_subtitles(subtitles)
    except (SubtitleError, UnicodeDecodeError) as exc:
        raise BurnError(f"{subtitles}: {exc}") from exc
    if not cues:
        raise BurnError(f"No subtitle cues in {subtitles}")
    width, height = probe_video_size(video)

    out_file.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vf-burn-") as tmp:
        work = Path(tmp)
        try:
            write_subtitles(cues, work / "subs.ass", width=width, height=height, font=font, font_size=font_size)
        except SubtitleError as exc:
            raise BurnError(str(exc)) from exc
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(video.resolve()),
            "-map", "0:v:0", "-map", "0:a?",
            "-vf", "ass=subs.ass",
            "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
            "-c:a", "copy",
        ]
        if out_file.suffix.lower() in (".mp4", ".mov", ".m4v"):
            cmd += ["-movflags", "+faststart"]
        cmd.append(str(out_file.resolve()))
        proc = _run(cmd, cwd=work, timeout=timeout)
    if proc.returncode != 0 or not out_file.is_file() or out_file.stat().st_size == 0:
        detail = (proc.stderr or "").strip().splitlines()[-5:]
        raise BurnError("FFmpeg failed to burn subtitles: " + (" | ".join(detail) or f"exit {proc.returncode}"))
    return out_file


def preview_frame(
    video: Path,
    subtitles: Path,
    out_png: Path,
    *,
    at: float,
    font: str = "Arial",
    font_size: int | None = None,
    timeout: float = 300.0,
) -> Path:
    """Render one PNG frame of ``video`` at ``at`` seconds with ``subtitles`` burned in.

    A quick visual check of font, size and position before a full burn.
    """
    video, subtitles, out_png = Path(video), Path(subtitles), Path(out_png)
    if not video.is_file():
        raise BurnError(f"Video not found: {video}")
    if not subtitles.is_file():
        raise BurnError(f"Subtitle file not found: {subtitles}")
    if out_png.suffix.lower() != ".png":
        raise BurnError("Preview output must be a .png file")
    if not math.isfinite(at) or at < 0:
        raise BurnError("Preview time must be 0 or more seconds")
    ffmpeg = find_ffmpeg_bin("ffmpeg")
    if not has_libass(ffmpeg):
        raise BurnError("This FFmpeg build has no libass 'ass' filter; install a full FFmpeg build")
    try:
        cues = read_subtitles(subtitles)
    except (SubtitleError, UnicodeDecodeError) as exc:
        raise BurnError(f"{subtitles}: {exc}") from exc
    if not cues:
        raise BurnError(f"No subtitle cues in {subtitles}")
    width, height = probe_video_size(video)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vf-preview-") as tmp:
        work = Path(tmp)
        try:
            write_subtitles(cues, work / "subs.ass", width=width, height=height, font=font, font_size=font_size)
        except SubtitleError as exc:
            raise BurnError(str(exc)) from exc
        # Seek on the output side so frame timestamps (and so subtitle times) stay those of the video.
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(video.resolve()), "-ss", f"{at:.3f}",
            "-vf", "ass=subs.ass", "-frames:v", "1", str(out_png.resolve()),
        ]
        proc = _run(cmd, cwd=work, timeout=timeout)
    if proc.returncode != 0 or not out_png.is_file() or out_png.stat().st_size == 0:
        detail = (proc.stderr or "").strip().splitlines()[-5:]
        raise BurnError(
            "FFmpeg could not render the preview (is the time past the end of the video?): "
            + (" | ".join(detail) or f"exit {proc.returncode}")
        )
    return out_png


# --------------------------------------------------------------------------------------------
# Soft subtitles: add selectable tracks without re-encoding, or pull a track back out
# --------------------------------------------------------------------------------------------

_LANG_2_TO_3 = {
    "ko": "kor", "en": "eng", "ja": "jpn", "zh": "zho", "es": "spa", "fr": "fra", "de": "deu",
    "it": "ita", "pt": "por", "ru": "rus", "vi": "vie", "th": "tha", "id": "ind", "ar": "ara", "hi": "hin",
}


def iso639_2(lang: str) -> str:
    """``ko`` or ``kor`` -> ``kor`` (the three-letter code MP4/MKV language tags use).

    A regional or script tag keeps its language: ``pt-BR`` -> ``por``, ``zh-Hant`` / ``zh_TW`` ->
    ``zho``, ``en-US`` -> ``eng`` (the containers' language field has no room for the region).
    """
    code = lang.strip().lower()
    primary, sep, rest = code.replace("_", "-").partition("-")
    if sep and primary and rest and all(part.isalnum() and part.isascii() for part in rest.split("-")):
        code = primary
    if code in _LANG_2_TO_3:
        return _LANG_2_TO_3[code]
    if len(code) == 3 and code.isalpha() and code.isascii():
        return code
    raise BurnError(f"Unknown language {lang!r}: use a three-letter code such as kor, eng or jpn")


def mux_subtitles(
    video: Path,
    tracks: list[tuple[Path, str]],
    out_file: Path,
    *,
    timeout: float = 3600.0,
) -> Path:
    """Add each ``(subtitle file, language)`` as a selectable track, copying video and audio as is.

    MKV keeps ASS styling (location titles stay top-left); MP4/MOV store plain text (``mov_text``),
    which most players show bottom-centre. The first track is marked as the default.
    """
    video, out_file = Path(video), Path(out_file)
    if not video.is_file():
        raise BurnError(f"Video not found: {video}")
    if not tracks:
        raise BurnError("Give at least one subtitle file")
    ext = out_file.suffix.lower()
    if ext not in (".mkv", ".mp4", ".mov", ".m4v"):
        raise BurnError("Output must be .mkv, .mp4, .mov or .m4v")
    if out_file.resolve() == video.resolve():
        raise BurnError("Output must be a different file from the input video")
    langs = [iso639_2(lang) for _, lang in tracks]
    ffmpeg = find_ffmpeg_bin("ffmpeg")
    out_file.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vf-mux-") as tmp:
        work = Path(tmp)
        inputs: list[str] = ["-i", str(video.resolve())]
        for i, (sub, _lang) in enumerate(tracks):
            sub = Path(sub)
            if not sub.is_file():
                raise BurnError(f"Subtitle file not found: {sub}")
            try:
                cues = read_subtitles(sub)
            except (SubtitleError, UnicodeDecodeError) as exc:
                raise BurnError(f"{sub}: {exc}") from exc
            if not cues:
                raise BurnError(f"No subtitle cues in {sub}")
            # Re-write through our own writer: clean UTF-8, and ASS only where the container keeps it.
            styled = sub.suffix.lower() in (".ass", ".ssa", ".csv", ".tsv")  # a sheet can hold titles
            fmt = ".ass" if ext == ".mkv" and styled else ".srt"
            norm = work / f"track{i}{fmt}"
            write_subtitles(cues, norm)
            inputs += ["-i", str(norm)]
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *inputs, "-map", "0:v", "-map", "0:a?"]
        for i in range(len(tracks)):
            cmd += ["-map", f"{i + 1}:0"]
        cmd += ["-c:v", "copy", "-c:a", "copy", "-c:s", "copy" if ext == ".mkv" else "mov_text"]
        for i, lang in enumerate(langs):
            cmd += [f"-metadata:s:s:{i}", f"language={lang}", f"-disposition:s:{i}", "default" if i == 0 else "0"]
        if ext in (".mp4", ".mov", ".m4v"):
            cmd += ["-movflags", "+faststart"]
        cmd.append(str(out_file.resolve()))
        proc = _run(cmd, cwd=work, timeout=timeout)
    if proc.returncode != 0 or not out_file.is_file() or out_file.stat().st_size == 0:
        detail = (proc.stderr or "").strip().splitlines()[-5:]
        raise BurnError("FFmpeg failed to add subtitle tracks: " + (" | ".join(detail) or f"exit {proc.returncode}"))
    return out_file


def subtitle_tracks(video: Path) -> list[dict[str, str]]:
    """The subtitle streams in ``video``: codec and language for each, in order."""
    ffprobe = find_ffmpeg_bin("ffprobe")
    proc = _run(
        [ffprobe, "-v", "error", "-select_streams", "s", "-show_entries", "stream=codec_name:stream_tags=language",
         "-of", "json", str(Path(video).resolve())],
        timeout=30,
    )
    if proc.returncode != 0:
        raise BurnError(f"ffprobe could not read {video}: {proc.stderr.strip()}")
    streams = json.loads(proc.stdout or "{}").get("streams") or []
    return [
        {"codec": s.get("codec_name", "?"), "language": (s.get("tags") or {}).get("language", "und")}
        for s in streams
    ]


def extract_subtitles(video: Path, out_file: Path, *, track: int = 0, timeout: float = 600.0) -> Path:
    """Write subtitle track ``track`` (0 = first) of ``video`` to ``out_file`` (.srt, .ass or .vtt)."""
    video, out_file = Path(video), Path(out_file)
    if not video.is_file():
        raise BurnError(f"Video not found: {video}")
    if out_file.suffix.lower() not in (".srt", ".ass", ".vtt"):
        raise BurnError("Output must be .srt, .ass or .vtt")
    tracks = subtitle_tracks(video)
    if not tracks:
        raise BurnError(f"{video} has no subtitle tracks")
    if not 0 <= track < len(tracks):
        raise BurnError(f"{video} has {len(tracks)} subtitle track(s); --track must be 0 to {len(tracks) - 1}")
    ffmpeg = find_ffmpeg_bin("ffmpeg")
    out_file.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vf-extract-") as tmp:
        raw = Path(tmp) / ("track.ass" if out_file.suffix.lower() == ".ass" else "track.srt")
        proc = _run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(video.resolve()),
             "-map", f"0:s:{track}", str(raw)],
            timeout=timeout,
        )
        if proc.returncode != 0 or not raw.is_file():
            detail = (proc.stderr or "").strip().splitlines()[-5:]
            raise BurnError("FFmpeg could not extract the track: " + (" | ".join(detail) or f"exit {proc.returncode}"))
        try:
            cues = read_subtitles(raw)
        except SubtitleError as exc:
            raise BurnError(f"Extracted track could not be read: {exc}") from exc
    # Timestamps come out on the container clock; take off its start offset (e.g. AAC priming)
    # so times match what players show and what was muxed in.
    offset = _container_start(video)
    if offset:
        cues = shift_cues(cues, -offset)
    write_subtitles(cues, out_file)
    return out_file


def _container_start(video: Path) -> float:
    ffprobe = find_ffmpeg_bin("ffprobe")
    proc = _run(
        [ffprobe, "-v", "error", "-show_entries", "format=start_time", "-of", "json", str(Path(video).resolve())],
        timeout=30,
    )
    try:
        value = float((json.loads(proc.stdout or "{}").get("format") or {}).get("start_time", 0) or 0)
    except (TypeError, ValueError):
        return 0.0
    return value if math.isfinite(value) and 0 < value < 5 else 0.0


def video_duration(video: Path) -> float:
    """Length of ``video`` in seconds (container duration)."""
    ffprobe = find_ffmpeg_bin("ffprobe")
    proc = _run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(Path(video).resolve())],
        timeout=30,
    )
    if proc.returncode != 0:
        raise BurnError(f"ffprobe could not read {video}: {proc.stderr.strip()}")
    try:
        value = float((json.loads(proc.stdout or "{}").get("format") or {}).get("duration"))
    except (TypeError, ValueError):
        raise BurnError(f"No duration for {video}") from None
    if not math.isfinite(value) or value <= 0:
        raise BurnError(f"No duration for {video}")
    return value
