"""The `video.subtitle` manifest step burns subtitles through the orchestrator (needs FFmpeg + libass)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from videofactory.manifest import load_manifest
from videofactory.models import ModelRegistry
from videofactory.orchestrator import Orchestrator
from videofactory.providers.base import ErrorClass, ProviderError, StepSpec
from videofactory.providers.local_media import verify_media
from videofactory.state import StateStore
from videofactory.subtitle_burn import has_libass
from videofactory.subtitles import read_subtitles

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "hello_subtitles.yaml"

needs_burn = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe") and has_libass()),
    reason="FFmpeg with libass is not installed",
)


def _no_provider(backend: str, account: str):
    raise AssertionError(f"video.subtitle must not touch provider {backend}")


def _orch(root: Path, db: StateStore) -> Orchestrator:
    return Orchestrator(workspace_root=root, state_store=db, providers={}, provider_factory=_no_provider)


def test_video_subtitle_routes_to_local_in_both_modes() -> None:
    registry = ModelRegistry()
    for mode in ("cloud_first", "local_first"):
        chain = registry.route_chain("video.subtitle", routing_mode=mode)
        assert [m.id for m in chain] == ["local:ffmpeg-subtitle"]


def test_example_manifest_plans_offline(tmp_path: Path) -> None:
    with StateStore(tmp_path / "state.sqlite") as db:
        planned = _orch(tmp_path, db).plan(load_manifest(EXAMPLE))
    assert [(p.name, p.model_id) for p in planned] == [
        ("clip", "local:ffmpeg-synth"),
        ("subtitled", "local:ffmpeg-subtitle"),
    ]


@pytest.mark.parametrize(
    ("inputs", "params", "reason"),
    [
        ({}, {"script": "hi"}, "inputs.video"),
        ({"video": "v.mp4"}, {}, "exactly one"),
        ({"video": "v.mp4", "subtitles": "a.srt"}, {"script": "hi"}, "exactly one"),
        ({"video": "v.mp4", "subtitles": "a.txt"}, {}, ".srt, .ass or .vtt"),
        ({"video": "v.mp4"}, {"script": "# only a comment\n"}, "no subtitle lines"),
        ({"video": "v.mp4"}, {"script": "@at nonsense\nhi"}, "bad subtitles"),
        ({"video": "v.mp4"}, {"script": "hi", "cps": 0}, "bad subtitles"),
        ({"video": "v.mp4"}, {"script": "hi", "font_size": "big"}, "font_size must be a whole number"),
        ({"video": "v.mp4"}, {"script": "hi", "font_size": 0}, "font_size must be positive"),
        ({"video": "v.mp4"}, {"script": "hi", "crf": 18.5}, "crf must be a whole number"),
        ({"video": "v.mp4"}, {"script": "hi", "crf": True}, "crf must be a whole number"),
        ({"video": "v.mp4"}, {"script": "hi", "lint": "yes"}, "params.lint must be"),
        ({"video": "v.mp4", "subtitles_top": "a.srt"}, {"script": "hi", "script_top": "hi"}, "exactly one of inputs.subtitles_top"),
        ({"video": "v.mp4"}, {"script": "hi", "script_top": "# only a comment"}, "no subtitle lines in the second language"),
        ({"video": "v.mp4"}, {"script": "hi", "script_top": "@at x\nhi"}, "bad second-language subtitles"),
        ({"video": "v.mp4"}, {"script": "hi", "lint": {"max_cpm": 1}}, "bad params.lint: unknown"),
        ({"video": "v.mp4"}, {"script": "hi", "lint": {"max_cps": -1}}, "bad params.lint"),
        ({"video": "v.mp4"}, {"script": "hi", "lint": {"max_width": float("inf")}}, "bad params.lint"),
        ({"video": "v.mp4"}, {"script": "hi", "lint": {"min_duration": 5}}, "fail the lint check: Cue 1 is shown"),
        ({"video": "v.mp4"}, {"script": "hi", "max_duration": 0.5, "min_duration": 0.3, "lint": True},
         "fail the lint check"),
    ],
)
def test_bad_subtitle_steps_fail_before_ffmpeg(tmp_path: Path, inputs: dict, params: dict, reason: str) -> None:
    step = StepSpec(
        step_id="abc", name="subs", step_type="video.subtitle", backend="local",
        model_id="local:ffmpeg-subtitle", inputs=inputs, params=params,
    )
    with pytest.raises(ProviderError, match=reason) as info:
        Orchestrator._run_subtitle_step(step, tmp_path)
    assert info.value.error_class == ErrorClass.PRE_SUBMIT and info.value.charged == "no"
    assert not list(tmp_path.glob("*.mp4")) and not list(tmp_path.glob("*.ass"))


@needs_burn
def test_example_manifest_burns_subtitles_end_to_end(tmp_path: Path) -> None:
    raw = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    raw["steps"][0]["params"].update(width=320, height=180, duration=4)
    raw["steps"][1]["params"]["preset"] = "ultrafast"
    manifest_path = tmp_path / "subs.yaml"
    manifest_path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    manifest = load_manifest(manifest_path)

    with StateStore(tmp_path / "state.sqlite") as db:
        orch = _orch(tmp_path, db)
        outputs = orch.run(manifest)
        video, srt = outputs["subtitled"]
        info = verify_media(video)
        assert video.suffix == ".mp4" and info["has_audio"] is True
        assert 3.5 <= info["duration"] <= 4.6
        cues = read_subtitles(srt)
        by_text = {c.text: c for c in cues}
        assert set(by_text) == {
            "서울, 2049년",
            "비가 그친 뒤에도 도시는 잠들지 않았다.",
            "오늘 밤, 모든 것이 바뀐다.",
        }
        assert by_text["서울, 2049년"].start == 0.0 and by_text["서울, 2049년"].style == "Title"
        assert by_text["오늘 밤, 모든 것이 바뀐다."].start == pytest.approx(3.2)
        assert not list((tmp_path / "outputs" / "local").glob("*.ass"))
        assert all(p.cached for p in orch.plan(manifest))


@needs_burn
def test_subtitle_step_accepts_a_subtitle_file(tmp_path: Path) -> None:
    srt = tmp_path / "in.srt"
    srt.write_text("1\n00:00:00,500 --> 00:00:01,500\nHello\n", encoding="utf-8")
    manifest_path = tmp_path / "m.yaml"
    manifest_path.write_text(
        yaml.safe_dump(
            {
                "name": "file_subs",
                "steps": [
                    {"name": "clip", "type": "video.synthetic", "backend": "local",
                     "params": {"duration": 2, "width": 320, "height": 180}},
                    {"name": "subs", "type": "video.subtitle", "backend": "local",
                     "inputs": {"video": "step:clip", "subtitles": str(srt)}, "params": {"preset": "ultrafast"}},
                ],
            }
        ),
        encoding="utf-8",
    )
    with StateStore(tmp_path / "state.sqlite") as db:
        outputs = _orch(tmp_path, db).run(load_manifest(manifest_path))
    video, sidecar = outputs["subs"]
    assert verify_media(video)["kind"] in ("video", "av")
    assert [c.text for c in read_subtitles(sidecar)] == ["Hello"]


def test_lint_passing_script_goes_on_to_the_burn(tmp_path: Path) -> None:
    raw = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    params = {**raw["steps"][1]["params"], "lint": True}
    step = StepSpec(
        step_id="abc", name="subs", step_type="video.subtitle", backend="local",
        model_id="local:ffmpeg-subtitle", inputs={"video": str(tmp_path / "missing.mp4")}, params=params,
    )
    with pytest.raises(ProviderError, match="Video not found"):  # got past the lint check
        Orchestrator._run_subtitle_step(step, tmp_path)


@needs_burn
def test_subtitle_step_burns_two_languages(tmp_path: Path) -> None:
    manifest_path = tmp_path / "dual.yaml"
    manifest_path.write_text(
        yaml.safe_dump(
            {
                "name": "dual_subs",
                "steps": [
                    {"name": "clip", "type": "video.synthetic", "backend": "local",
                     "params": {"duration": 3, "width": 320, "height": 180}},
                    {"name": "subs", "type": "video.subtitle", "backend": "local",
                     "inputs": {"video": "step:clip"},
                     "params": {"preset": "ultrafast", "script": "@title 서울\n안녕하세요.",
                                "script_top": "@title Seoul\nHello."}},
                ],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    with StateStore(tmp_path / "state.sqlite") as db:
        outputs = _orch(tmp_path, db).run(load_manifest(manifest_path))
    video, sidecar = outputs["subs"]
    assert verify_media(video)["kind"] in ("video", "av")
    assert sorted((c.text, c.style) for c in read_subtitles(sidecar)) == [
        ("Hello.", "Top"), ("서울", "Title"), ("안녕하세요.", "Default"),
    ]


@pytest.mark.parametrize(
    ("params", "reason"),
    [
        ({"script": "hi", "mode": "hard"}, "params.mode must be"),
        ({"script": "hi", "mode": "soft"}, "params.lang is needed"),
        ({"script": "hi", "mode": "soft", "lang": "korean"}, "params.lang: Unknown language"),
        ({"script": "hi", "script_top": "yo", "mode": "soft", "lang": "ko"}, "params.lang_top is needed"),
    ],
)
def test_soft_mode_needs_valid_languages(tmp_path: Path, params: dict, reason: str) -> None:
    step = StepSpec(
        step_id="abc", name="subs", step_type="video.subtitle", backend="local",
        model_id="local:ffmpeg-subtitle", inputs={"video": "v.mp4"}, params=params,
    )
    with pytest.raises(ProviderError, match=reason):
        Orchestrator._run_subtitle_step(step, tmp_path)


@needs_burn
def test_soft_mode_adds_tracks_instead_of_burning(tmp_path: Path) -> None:
    from videofactory.subtitle_burn import subtitle_tracks

    manifest_path = tmp_path / "soft.yaml"
    manifest_path.write_text(
        yaml.safe_dump(
            {
                "name": "soft_subs",
                "steps": [
                    {"name": "clip", "type": "video.synthetic", "backend": "local",
                     "params": {"duration": 3, "width": 320, "height": 180}},
                    {"name": "subs", "type": "video.subtitle", "backend": "local",
                     "inputs": {"video": "step:clip"},
                     "params": {"mode": "soft", "lang": "ko", "lang_top": "en",
                                "script": "@title 서울\n안녕하세요.", "script_top": "Hello."}},
                ],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    with StateStore(tmp_path / "state.sqlite") as db:
        outputs = _orch(tmp_path, db).run(load_manifest(manifest_path))
    video, sidecar = outputs["subs"]
    assert video.suffix == ".mkv" and verify_media(video)["has_audio"] is True
    assert [t["language"] for t in subtitle_tracks(video)] == ["kor", "eng"]
    assert [t["codec"] for t in subtitle_tracks(video)] == ["ass", "ass"]
    assert sorted(c.style for c in read_subtitles(sidecar)) == ["Default", "Title", "Top"]
    assert not list((tmp_path / "outputs" / "local").glob("*.track*.ass"))


SOFT_EXAMPLE = EXAMPLE.with_name("hello_soft_subtitles.yaml")
needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg is not installed"
)


def test_sheet_and_missing_file_errors_fail_before_ffmpeg(tmp_path: Path) -> None:
    sheet = tmp_path / "lines.csv"
    sheet.write_text("text,start\nA,5\nB,1\n", encoding="utf-8")
    for subs, reason in ((sheet, "bad subtitles: Row 3: @at 1"), (tmp_path / "gone.srt", "bad subtitles")):
        step = StepSpec(
            step_id="abc", name="subs", step_type="video.subtitle", backend="local",
            model_id="local:ffmpeg-subtitle", inputs={"video": "v.mp4", "subtitles": str(subs)}, params={},
        )
        with pytest.raises(ProviderError, match=reason) as info:
            Orchestrator._run_subtitle_step(step, tmp_path)
        assert info.value.error_class == ErrorClass.PRE_SUBMIT


@needs_ffmpeg
def test_soft_example_adds_korean_and_english_tracks(tmp_path: Path) -> None:
    from videofactory.subtitle_burn import subtitle_tracks

    raw = yaml.safe_load(SOFT_EXAMPLE.read_text(encoding="utf-8"))
    raw["steps"][0]["params"].update(width=320, height=180, duration=6)
    manifest_path = tmp_path / "soft.yaml"
    manifest_path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with StateStore(tmp_path / "state.sqlite") as db:
        outputs = _orch(tmp_path, db).run(load_manifest(manifest_path))
    video, sidecar = outputs["subtitled"]
    assert video.suffix == ".mkv"
    assert [t["language"] for t in subtitle_tracks(video)] == ["kor", "eng"]
    assert "Tonight, everything changes." in {c.text for c in read_subtitles(sidecar)}


@needs_burn
def test_subtitle_step_reads_a_dialogue_sheet(tmp_path: Path) -> None:
    sheet = tmp_path / "lines.tsv"
    sheet.write_text("speaker\ttext\tstart\nMina\tHello.\t0.5\nJun\t#1 fan\t\n", encoding="utf-8")
    manifest_path = tmp_path / "m.yaml"
    manifest_path.write_text(
        yaml.safe_dump(
            {
                "name": "sheet_subs",
                "steps": [
                    {"name": "clip", "type": "video.synthetic", "backend": "local",
                     "params": {"duration": 3, "width": 320, "height": 180}},
                    {"name": "subs", "type": "video.subtitle", "backend": "local",
                     "inputs": {"video": "step:clip", "subtitles": str(sheet)}, "params": {"preset": "ultrafast"}},
                ],
            }
        ),
        encoding="utf-8",
    )
    with StateStore(tmp_path / "state.sqlite") as db:
        outputs = _orch(tmp_path, db).run(load_manifest(manifest_path))
    cues = read_subtitles(outputs["subs"][1])
    assert [c.text for c in cues] == ["Hello.", "#1 fan"] and cues[0].start == 0.5


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"lang": "ko", "lang_top": "en"}, "ko: Cue 1 is shown for 1.00s (minimum 2s)"),
        ({}, "bottom: Cue 1 is shown for 1.00s (minimum 2s)"),
    ],
)
def test_dual_language_lint_names_the_language(tmp_path: Path, params: dict, expected: str) -> None:
    step = StepSpec(
        step_id="abc", name="subs", step_type="video.subtitle", backend="local",
        model_id="local:ffmpeg-subtitle", inputs={"video": "v.mp4"},
        params={"script": "Hi.", "script_top": "@hold 3\nHello.", "lint": {"min_duration": 2}, **params},
    )
    with pytest.raises(ProviderError, match="fail the lint check") as info:
        Orchestrator._run_subtitle_step(step, tmp_path)
    # Numbered within each language (not the merged track), and the 3 s top line passes.
    assert str(info.value).endswith(f"fail the lint check: {expected}")


@needs_ffmpeg
def test_one_sheet_feeds_both_soft_tracks(tmp_path: Path) -> None:
    from videofactory.subtitle_burn import subtitle_tracks

    sheet = tmp_path / "pair.csv"
    sheet.write_text("start,hold,kind,text,translation\n0,2,title,서울,Seoul\n0.5,1.5,line,안녕하세요.,Hello.\n", encoding="utf-8")
    manifest_path = tmp_path / "m.yaml"
    manifest_path.write_text(
        yaml.safe_dump(
            {
                "name": "sheet_pair",
                "steps": [
                    {"name": "clip", "type": "video.synthetic", "backend": "local",
                     "params": {"duration": 3, "width": 320, "height": 180}},
                    {"name": "subs", "type": "video.subtitle", "backend": "local",
                     "inputs": {"video": "step:clip", "subtitles": str(sheet), "subtitles_top": str(sheet)},
                     "params": {"mode": "soft", "lang": "ko", "lang_top": "en", "sheet_column_top": "translation"}},
                ],
            }
        ),
        encoding="utf-8",
    )
    with StateStore(tmp_path / "state.sqlite") as db:
        outputs = _orch(tmp_path, db).run(load_manifest(manifest_path))
    video, sidecar = outputs["subs"]
    assert [t["language"] for t in subtitle_tracks(video)] == ["kor", "eng"]
    assert {(c.text, c.style) for c in read_subtitles(sidecar)} == {
        ("서울", "Title"), ("안녕하세요.", "Default"), ("Hello.", "Top"),
    }

    step = StepSpec(
        step_id="abc", name="subs", step_type="video.subtitle", backend="local",
        model_id="local:ffmpeg-subtitle", inputs={"video": "v.mp4", "subtitles": str(sheet)},
        params={"sheet_column": 3},
    )
    with pytest.raises(ProviderError, match="params.sheet_column must be a column name"):
        Orchestrator._run_subtitle_step(step, tmp_path)


@pytest.mark.parametrize(
    ("params", "reason"),
    [
        ({"cps": True}, "params.cps must be a number"),
        ({"start": True}, "params.start must be a number of seconds"),
        ({"title_duration": "x"}, "params.title_duration must be a number of seconds"),
        ({"gap": "0.1"}, "params.gap must be a number of seconds"),
        ({"min_duration": float("nan")}, "params.min_duration must be a number of seconds"),
        ({"max_lines": 2.5}, "params.max_lines must be a whole number"),
        ({"max_width": False}, "params.max_width must be a whole number"),
    ],
)
def test_timing_params_are_checked_before_anything_runs(tmp_path: Path, params: dict, reason: str) -> None:
    step = StepSpec(
        step_id="abc", name="subs", step_type="video.subtitle", backend="local",
        model_id="local:ffmpeg-subtitle", inputs={"video": "v.mp4"}, params={"script": "Hi.", **params},
    )
    with pytest.raises(ProviderError, match=reason) as info:
        Orchestrator._run_subtitle_step(step, tmp_path)
    assert info.value.error_class == ErrorClass.PRE_SUBMIT


def test_soft_tracks_accept_regional_language_tags() -> None:
    from videofactory.subtitle_burn import iso639_2

    assert [iso639_2(t) for t in ("pt-BR", "zh-Hant", "zh_TW", "en-US", "yue-HK")] == ["por", "zho", "zho", "eng", "yue"]
    for bad in ("en-", "-en", "en--US", "x-"):
        with pytest.raises(Exception, match="Unknown language"):
            iso639_2(bad)
