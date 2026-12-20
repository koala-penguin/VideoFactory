"""Tests for `vf subtitle burn` (FFmpeg + libass hard-burn). Skipped when FFmpeg/libass is missing."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner
from PIL import Image, ImageChops

from videofactory.cli import main
from videofactory.providers.local_media import verify_media
from videofactory.subtitle_burn import BurnError, burn_subtitles, has_libass, probe_video_size
from videofactory.subtitles import Cue, location_title, read_subtitles, write_subtitles

pytestmark = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe") and has_libass()),
    reason="FFmpeg with libass is not installed",
)


def _make_clip(path: Path, *, audio: bool = True) -> Path:
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x203040:s=320x180:d=2:r=10"]
    if audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:duration=2:sample_rate=48000", "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL)
    return path


def _frame(video: Path, t: float, dest: Path) -> Image.Image:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-ss", str(t), "-i", str(video), "-frames:v", "1", str(dest)],
        check=True, stdin=subprocess.DEVNULL,
    )
    with Image.open(dest) as im:
        return im.convert("RGB")


def _changed_pixels(a: Image.Image, b: Image.Image, region: tuple[int, int, int, int]) -> int:
    diff = ImageChops.difference(a.crop(region), b.crop(region)).convert("L")
    return diff.point(lambda v: 255 if v > 40 else 0).histogram()[255]


# Folder names with a space, an apostrophe and a colon-like character exercise path handling.
def _odd_dir(tmp_path: Path) -> Path:
    d = tmp_path / "my clips' (v1)"
    d.mkdir()
    return d


def test_probe_video_size(tmp_path: Path) -> None:
    clip = _make_clip(tmp_path / "c.mp4", audio=False)
    assert probe_video_size(clip) == (320, 180)


def test_burn_draws_dialogue_and_title_and_keeps_audio(tmp_path: Path) -> None:
    work = _odd_dir(tmp_path)
    clip = _make_clip(work / "in.mp4")
    subs = write_subtitles(
        [Cue(0.0, 1.0, "안녕하세요 Hello"), location_title("Seoul", 1.0, 1.0)], work / "in.ko.ass"
    )  # ASS keeps the title's top-left style; SRT has no styling
    out = burn_subtitles(clip, subs, work / "out" / "in.ko.mp4", preset="ultrafast")
    info = verify_media(out)
    assert info["has_audio"] is True
    assert info["duration"] == pytest.approx(2.0, abs=0.25)

    src_a, out_a = _frame(clip, 0.5, tmp_path / "s0.png"), _frame(out, 0.5, tmp_path / "o0.png")
    src_b, out_b = _frame(clip, 1.5, tmp_path / "s1.png"), _frame(out, 1.5, tmp_path / "o1.png")
    bottom, top_left = (0, 120, 320, 180), (0, 0, 160, 60)
    # First second: dialogue at the bottom, nothing top-left.
    assert _changed_pixels(src_a, out_a, bottom) > 30
    assert _changed_pixels(src_a, out_a, top_left) < 5
    # Second second: location title top-left, no dialogue at the bottom.
    assert _changed_pixels(src_b, out_b, top_left) > 30
    assert _changed_pixels(src_b, out_b, bottom) < 5


def test_cli_burn_with_ass_input_and_no_audio(tmp_path: Path) -> None:
    clip = _make_clip(tmp_path / "silent.mp4", audio=False)
    subs = write_subtitles([Cue(0.0, 2.0, "Silent film")], tmp_path / "s.ass")
    out = tmp_path / "burned.mp4"
    result = CliRunner().invoke(
        main, ["subtitle", "burn", str(clip), str(subs), "--out", str(out), "--preset", "ultrafast", "--font-size", "20"]
    )
    assert result.exit_code == 0, result.output
    assert "Burned subtitles" in result.output
    assert verify_media(out)["has_audio"] is False


def test_burn_rejects_bad_inputs(tmp_path: Path) -> None:
    clip = _make_clip(tmp_path / "c.mp4", audio=False)
    subs = write_subtitles([Cue(0.0, 1.0, "x")], tmp_path / "s.srt")
    with pytest.raises(BurnError, match="different file"):
        burn_subtitles(clip, subs, clip)
    with pytest.raises(BurnError, match="preset"):
        burn_subtitles(clip, subs, tmp_path / "o.mp4", preset="warp")
    with pytest.raises(BurnError, match="crf"):
        burn_subtitles(clip, subs, tmp_path / "o.mp4", crf=99)
    empty = tmp_path / "empty.srt"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(BurnError, match="No subtitle cues"):
        burn_subtitles(clip, empty, tmp_path / "o.mp4")
    not_video = tmp_path / "notes.txt.mp4"
    not_video.write_bytes(b"not a video")
    with pytest.raises(BurnError):
        burn_subtitles(not_video, subs, tmp_path / "o.mp4")
    res = CliRunner().invoke(main, ["subtitle", "burn", str(clip), str(subs), "--out", str(clip)])
    assert res.exit_code != 0 and "different file" in res.output


def test_preview_frame_draws_subtitles_at_the_right_time(tmp_path: Path) -> None:
    from videofactory.subtitle_burn import preview_frame

    clip = _make_clip(tmp_path / "clip.mp4", audio=False)
    subs = tmp_path / "s.srt"
    subs.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nBOTTOM\n\n2\n00:00:01,000 --> 00:00:02,000\n{\\an8}TOP\n", encoding="utf-8"
    )
    with_subs = preview_frame(clip, subs, tmp_path / "on.png", at=1.5)
    without = preview_frame(clip, subs, tmp_path / "off.png", at=0.5)
    with Image.open(with_subs) as on, Image.open(without) as off:
        diff = ImageChops.difference(on.convert("RGB"), off.convert("RGB")).convert("L")
        w, h = diff.size
        top = diff.crop((0, 0, w, h // 3)).point(lambda v: 255 if v > 40 else 0).histogram()[255]
        bottom = diff.crop((0, 2 * h // 3, w, h)).point(lambda v: 255 if v > 40 else 0).histogram()[255]
        middle = diff.crop((0, h // 3, w, 2 * h // 3)).point(lambda v: 255 if v > 40 else 0).histogram()[255]
    assert top > 20 and bottom > 20 and middle == 0

    with pytest.raises(BurnError, match=".png"):
        preview_frame(clip, subs, tmp_path / "x.jpg", at=1.0)
    with pytest.raises(BurnError, match="past the end"):
        preview_frame(clip, subs, tmp_path / "late.png", at=60.0)


def test_cli_preview_defaults_to_the_first_subtitle(tmp_path: Path) -> None:
    clip = _make_clip(tmp_path / "clip.mp4", audio=False)
    subs = tmp_path / "s.srt"
    subs.write_text("1\n00:00:00,500 --> 00:00:01,500\nHello\n", encoding="utf-8")
    result = CliRunner().invoke(main, ["subtitle", "preview", str(clip), str(subs)])
    assert result.exit_code == 0, result.output
    assert "at 1.000s" in result.output and (tmp_path / "clip.preview.png").is_file()


@pytest.mark.parametrize("ext", [".mkv", ".mp4"])
def test_mux_and_extract_soft_subtitles(tmp_path: Path, ext: str) -> None:
    from videofactory.subtitle_burn import extract_subtitles, mux_subtitles, subtitle_tracks

    clip = _make_clip(tmp_path / "clip.mp4")
    ko = tmp_path / "film.ko.srt"
    ko.write_text("1\n00:00:00,500 --> 00:00:01,500\n안녕하세요\n", encoding="utf-8")
    en = tmp_path / "film.en.vtt"
    en.write_text("WEBVTT\n\n00:00.500 --> 00:01.500\nHello\n", encoding="utf-8")
    out = mux_subtitles(clip, [(ko, "ko"), (en, "eng")], tmp_path / f"out{ext}")
    tracks = subtitle_tracks(out)
    assert [t["language"] for t in tracks] == ["kor", "eng"]
    assert tracks[0]["codec"] == ("subrip" if ext == ".mkv" else "mov_text")
    info = verify_media(out)
    assert info["has_audio"] is True
    for i, text in ((0, "안녕하세요"), (1, "Hello")):
        (cue,) = read_subtitles(extract_subtitles(out, tmp_path / f"back{i}{ext}.srt", track=i))
        assert cue.text == text
        assert abs(cue.start - 0.5) < 0.1 and abs(cue.end - 1.5) < 0.1  # containers may add a few ms of offset

    with pytest.raises(BurnError, match="track must be 0 to 1"):
        extract_subtitles(out, tmp_path / "x.srt", track=5)
    with pytest.raises(BurnError, match="three-letter"):
        mux_subtitles(clip, [(ko, "korean")], tmp_path / "bad.mkv")
    with pytest.raises(BurnError, match="no subtitle tracks"):
        extract_subtitles(clip, tmp_path / "none.srt")


def test_cli_mux_guesses_languages_and_extract_lists(tmp_path: Path) -> None:
    clip = _make_clip(tmp_path / "clip.mp4")
    ko = tmp_path / "film.ko.srt"
    ko.write_text("1\n00:00:00,500 --> 00:00:01,500\n안녕\n", encoding="utf-8")
    runner = CliRunner()
    muxed = runner.invoke(main, ["subtitle", "mux", str(clip), str(ko)])
    assert muxed.exit_code == 0, muxed.output
    out = tmp_path / "clip.subs.mkv"
    listed = runner.invoke(main, ["subtitle", "extract", str(out), "--list"])
    assert listed.exit_code == 0 and "0: kor (subrip)" in listed.output
    pulled = runner.invoke(main, ["subtitle", "extract", str(out)])
    assert pulled.exit_code == 0 and (tmp_path / "clip.subs.kor.srt").is_file()
    nolang = tmp_path / "plain.srt"
    nolang.write_text("1\n00:00:00,500 --> 00:00:01,500\nx\n", encoding="utf-8")
    guess = runner.invoke(main, ["subtitle", "mux", str(clip), str(nolang)])
    assert guess.exit_code != 0 and "pass --lang" in guess.output


def test_check_flags_cues_past_the_end_of_the_video(tmp_path: Path) -> None:
    clip = _make_clip(tmp_path / "clip.mp4")  # 2 s
    subs = tmp_path / "s.srt"
    subs.write_text(
        "1\n00:00:00,200 --> 00:00:01,500\nfine\n\n2\n00:00:01,200 --> 00:00:03,000\nruns over\n\n"
        "3\n00:00:05,000 --> 00:00:06,000\nafter the end\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(main, ["subtitle", "check", str(subs), "--video", str(clip), "--min-duration", "0"])
    assert result.exit_code == 1
    assert "Cue 2 ends at 3.000s, after the video ends" in result.output
    assert "Cue 3 starts at 5.000s, after the video ends" in result.output
    assert "Cue 1" not in result.output


def test_mux_keeps_sheet_titles_as_ass_in_mkv(tmp_path: Path) -> None:
    from videofactory.subtitle_burn import mux_subtitles, subtitle_tracks

    clip = _make_clip(tmp_path / "clip.mp4")
    sheet = tmp_path / "film.csv"
    sheet.write_text("text,start,hold,kind\nSeoul,0,1,title\nHello,0.5,1,\n", encoding="utf-8")
    out = mux_subtitles(clip, [(sheet, "en")], tmp_path / "out.mkv")
    assert [t["codec"] for t in subtitle_tracks(out)] == ["ass"]


def test_extract_default_name_ignores_an_unsafe_language_tag(tmp_path: Path) -> None:
    clip = _make_clip(tmp_path / "clip.mp4", audio=False)
    subs = tmp_path / "s.srt"
    subs.write_text("1\n00:00:00,500 --> 00:00:01,500\nHello\n", encoding="utf-8")
    odd = tmp_path / "odd.mkv"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(clip), "-i", str(subs), "-map", "0", "-map", "1",
         "-c", "copy", "-c:s", "srt", "-metadata:s:s:0", "language=a/b", str(odd)],
        check=True, stdin=subprocess.DEVNULL,
    )
    result = CliRunner().invoke(main, ["subtitle", "extract", str(odd)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "odd.und.srt").is_file()


def test_probes_read_a_relative_path_that_starts_with_a_dash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from videofactory.subtitle_burn import video_duration

    _make_clip(tmp_path / "-clip.mp4", audio=False)
    monkeypatch.chdir(tmp_path)
    assert video_duration(Path("-clip.mp4")) > 1.5
    assert probe_video_size(Path("-clip.mp4")) == (320, 180)
