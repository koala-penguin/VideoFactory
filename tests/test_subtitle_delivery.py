"""Walk through docs/SUBTITLE_DELIVERY.md with the real CLI, so the checklist keeps working."""

from __future__ import annotations

import csv
import io
import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory.cli import main
from videofactory.subtitles import read_subtitles


def _vf(*args: str, ok: bool = True) -> str:
    result = CliRunner().invoke(main, ["subtitle", *map(str, args)], catch_exceptions=False)
    assert (result.exit_code == 0) == ok, result.output
    return result.output


def test_delivery_checklist_offline_steps(tmp_path: Path) -> None:
    script = tmp_path / "film.txt"
    script.write_text("@title 서울, 2049년\n비가 그친 뒤에도 도시는 잠들지 않았다.\n@at 3.2\n오늘 밤, 모든 것이 바뀐다.\n", encoding="utf-8")
    ko = tmp_path / "film.ko.srt"

    # 1. Write and time the original
    _vf("build", script, "--lang", "ko")
    assert "OK" in _vf("check", ko)
    assert "Nothing to fix" in _vf("fix", ko, "--in-place")

    # 2. Translate in a spreadsheet (the translator fills the column)
    _vf("sheet", ko, "--translate")
    sheet = tmp_path / "film.ko.csv"
    rows = list(csv.reader(io.StringIO(sheet.read_text(encoding="utf-8-sig"))))
    english = {"서울, 2049년": "Seoul, 2049", "비가 그친 뒤에도 도시는 잠들지 않았다.": "The city never slept.",
               "오늘 밤, 모든 것이 바뀐다.": "Tonight it all changes."}
    rows = [rows[0], *([*r[:4], english[r[3]]] for r in rows[1:])]
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    sheet.write_text(buf.getvalue(), encoding="utf-8-sig")

    assert "OK" in _vf("check", sheet, "--column", "translation")  # each line reads in the Korean timing
    en = tmp_path / "film.en.srt"
    _vf("build", sheet, "--column", "translation", "--lang", "en", "--out", en)
    ko_cues, en_cues = read_subtitles(ko), read_subtitles(en)
    assert [(c.start, c.end) for c in en_cues] == [(c.start, c.end) for c in ko_cues]
    _vf("sheet", ko, "--with", en, "--out", tmp_path / "review.csv")
    assert "Tonight it all changes." in (tmp_path / "review.csv").read_text(encoding="utf-8-sig")

    # 3/4. Stats, merge and WebVTT need no FFmpeg
    assert "total: 2 files" in _vf("stats", ko, en)
    _vf("merge", ko, en)
    assert {c.style for c in read_subtitles(tmp_path / "film.ko.dual.srt")} == {"Default", "Title", "Top"}
    _vf("convert", en, "--to", "vtt")
    assert (tmp_path / "film.en.vtt").read_text(encoding="utf-8").startswith("WEBVTT")

    # 5. Keep it checked
    assert _vf("check", tmp_path, "--format", "github").strip() == ""


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg is not installed")
def test_delivery_checklist_against_the_picture(tmp_path: Path) -> None:
    from videofactory.providers.local_media import generate_synthetic_video
    from videofactory.subtitle_burn import subtitle_tracks

    video = generate_synthetic_video(tmp_path / "final.mp4", duration=3, width=320, height=180)
    ko = tmp_path / "film.ko.srt"
    ko.write_text("1\n00:00:00,500 --> 00:00:02,000\n안녕하세요.\n", encoding="utf-8")
    en = tmp_path / "film.en.srt"
    en.write_text("1\n00:00:00,500 --> 00:00:02,000\nHello.\n", encoding="utf-8")
    late = tmp_path / "late.srt"
    late.write_text("1\n00:00:05,000 --> 00:00:06,000\nToo late.\n", encoding="utf-8")

    assert "OK" in _vf("check", ko, en, "--video", video)
    assert "after the video ends" in _vf("check", late, "--video", video, ok=False)
    _vf("mux", video, ko, en)
    assert [t["language"] for t in subtitle_tracks(tmp_path / "final.subs.mkv")] == ["kor", "eng"]


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg is not installed")
def test_check_matches_subtitles_to_videos_in_a_folder(tmp_path: Path) -> None:
    from videofactory.providers.local_media import generate_synthetic_video

    videos = tmp_path / "videos"
    videos.mkdir()
    generate_synthetic_video(videos / "ep1.mp4", duration=2, width=320, height=180)
    generate_synthetic_video(videos / "ep10.mp4", duration=6, width=320, height=180)
    subs = tmp_path / "subs"
    subs.mkdir()
    cue_at_4s = "1\n00:00:04,000 --> 00:00:05,000\nLate line.\n"
    (subs / "ep1.ko.srt").write_text(cue_at_4s, encoding="utf-8")   # ep1 is only 2 s long
    (subs / "ep10.ko.srt").write_text(cue_at_4s, encoding="utf-8")  # fits ep10 (6 s), not ep1
    (subs / "trailer.ko.srt").write_text(cue_at_4s, encoding="utf-8")

    out = _vf("check", subs, "--video", videos, ok=False)
    assert "ep1.ko.srt: Cue 1 starts at 4.000s, after the video ends" in out
    assert "ep10.ko.srt: OK (1 cues)" in out
    assert "trailer.ko.srt: no video in" in out
