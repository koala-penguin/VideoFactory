"""Re-wrapping cue lines to a width (`rewrap_cues`, `vf subtitle convert --rewrap`)."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory.cli import main
from videofactory.subtitles import Cue, SubtitleError, parse_srt, rewrap_cues, text_width, to_srt

LONG = "We should leave before the storm reaches the harbour tonight, or we stay."


def test_cue_that_fits_keeps_its_own_line_breaks() -> None:
    cue = Cue(0, 2, "Short top\nand a bottom line")
    assert rewrap_cues([cue]) == [cue]


def test_wide_line_is_split_into_two_balanced_lines() -> None:
    (cue,) = rewrap_cues([Cue(0, 4, LONG)])
    lines = cue.text.splitlines()
    assert len(lines) == 2
    assert all(text_width(line) <= 42 for line in lines)
    assert " ".join(lines) == LONG
    assert (cue.start, cue.end, cue.style) == (0, 4, "Default")


def test_three_short_lines_are_joined_to_fit() -> None:
    (cue,) = rewrap_cues([Cue(0, 3, "I told you\nwe would be\nlate again")])
    assert cue.text == "I told you we would be late again"


def test_cjk_lines_join_without_a_space_but_korean_keeps_spaces() -> None:
    (ja,) = rewrap_cues([Cue(0, 3, "今日は雨が降っています\nので傘を\n持って行きます")], max_width=24)
    assert " " not in ja.text and ja.text.replace("\n", "") == "今日は雨が降っていますので傘を持って行きます"
    (ko,) = rewrap_cues([Cue(0, 3, "오늘은 비가\n오니까\n우산을 가져가세요")], max_width=24)
    assert ko.text.replace("\n", " ") == "오늘은 비가 오니까 우산을 가져가세요"
    assert all(text_width(line) <= 24 for line in ko.text.splitlines())


def test_italics_spanning_lines_survive() -> None:
    (cue,) = rewrap_cues([Cue(0, 4, f"<i>{LONG}</i>")])
    assert cue.text.startswith("<i>") and cue.text.endswith("</i>")
    assert all(text_width(line) <= 42 for line in cue.text.splitlines())


def test_cjk_inline_tags_do_not_orphan_at_line_breaks() -> None:
    (cue,) = rewrap_cues([Cue(0, 4, "<i>今日は雨が降って</i><b>いますので傘を持って行きます</b>")], max_width=24)
    lines = cue.text.splitlines()
    assert len(lines) == 2
    assert not lines[0].endswith(("<i>", "<b>")) and not lines[1].startswith(("</i>", "</b>"))
    assert all(text_width(line) <= 24 for line in lines)


@pytest.mark.parametrize(
    "text",
    [
        "- Are you coming with us to the harbour tonight?\n- No, I have to stay here and wait for her.",
        "Are you coming with us to the harbour tonight?\n- No, I have to stay here.",
        f'<font color="red">{LONG}</font>',
        "One two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen.",
    ],
    ids=["dialogue", "dialogue-second-speaker-dash", "tag-with-spaces", "too-long"],
)
def test_cues_that_cannot_be_rewrapped_safely_are_left_alone(text: str) -> None:
    cue = Cue(0, 4, text)
    assert rewrap_cues([cue]) == [cue]


def test_limits_are_validated() -> None:
    with pytest.raises(SubtitleError):
        rewrap_cues([], max_width=1)
    with pytest.raises(SubtitleError):
        rewrap_cues([], max_lines=0)


def test_convert_rewrap_writes_fixed_file_and_reports(tmp_path: Path) -> None:
    src = tmp_path / "film.srt"
    long_one = "One two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen."
    src.write_text(to_srt([Cue(0, 4, LONG), Cue(5, 7, "Fine as is"), Cue(8, 12, long_one)]), encoding="utf-8")
    out = tmp_path / "film.wrapped.srt"
    result = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--rewrap", "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert "re-wrapped 1 cue(s) to 2 line(s) of 42 columns" in result.output
    assert "cue 3 (00:00:08,000) still doesn't fit" in result.output
    cues = parse_srt(out.read_text(encoding="utf-8"))
    assert len(cues[0].text.splitlines()) == 2
    assert cues[1].text == "Fine as is"
    # Re-wrapping in place is allowed, since it changes the file.
    same = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--rewrap", "--out", str(src)])
    assert same.exit_code == 0, same.output

    # --lint uses the same --max-width / --max-lines limits as --rewrap.
    wide_src = tmp_path / "wide.srt"
    wide_src.write_text(to_srt([Cue(0, 6, "This single subtitle line is forty-six cols.")]), encoding="utf-8")
    wide_out = tmp_path / "wide.out.srt"
    ok = CliRunner().invoke(
        main, ["subtitle", "convert", str(wide_src), "--rewrap", "--max-width", "50", "--lint", "--out", str(wide_out)]
    )
    assert ok.exit_code == 0, ok.output
    tight_out = tmp_path / "tight.out.srt"
    fail = CliRunner().invoke(
        main,
        ["subtitle", "convert", str(wide_src), "--rewrap", "--max-width", "20", "--max-lines", "1", "--lint", "--out", str(tight_out)],
    )
    assert fail.exit_code != 0 and not tight_out.exists()


def _subtitle_step(tmp_path: Path, params: dict[str, object]):  # type: ignore[no-untyped-def]
    from videofactory.providers.base import StepSpec

    srt = tmp_path / "in.srt"
    srt.write_text(to_srt([Cue(0, 4, LONG), Cue(5, 7, "Fine as is")]), encoding="utf-8")
    return StepSpec(
        step_id="abc", name="subs", step_type="video.subtitle", backend="local", model_id="local:ffmpeg-subtitle",
        inputs={"video": "v.mp4", "subtitles": str(srt), "subtitles_top": str(srt)}, params=params,
    )


@pytest.mark.parametrize(
    ("rewrap", "reason"),
    [
        ("yes", "params.rewrap must be true or a mapping"),
        ({"max_cols": 30}, "params.rewrap must be true or a mapping"),
        ({"max_width": "30"}, "params.rewrap must be true or a mapping"),
        ({"max_width": True}, "params.rewrap must be true or a mapping"),
        ({"max_width": 1}, "bad params.rewrap"),
    ],
)
def test_subtitle_step_rejects_bad_rewrap(tmp_path: Path, rewrap: object, reason: str) -> None:
    from videofactory.orchestrator import Orchestrator
    from videofactory.providers.base import ErrorClass, ProviderError

    with pytest.raises(ProviderError, match=reason) as info:
        Orchestrator._run_subtitle_step(_subtitle_step(tmp_path, {"rewrap": rewrap}), tmp_path)
    assert info.value.error_class == ErrorClass.PRE_SUBMIT
    assert info.value.charged == "no"


def test_subtitle_step_rewraps_both_languages_before_lint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import videofactory.subtitle_burn as burn_mod
    from videofactory.orchestrator import Orchestrator
    from videofactory.providers.base import ProviderError

    params: dict[str, object] = {"lint": {"max_width": 40}}
    step = _subtitle_step(tmp_path, params)
    with pytest.raises(ProviderError, match="fail the lint check: bottom: .*wide"):
        Orchestrator._run_subtitle_step(step, tmp_path)

    burned: list[str] = []

    def fake_burn(video, subs, out, **kwargs):  # type: ignore[no-untyped-def]
        burned.append(Path(subs).read_text(encoding="utf-8-sig"))
        Path(out).write_bytes(b"mp4")
        return Path(out)

    monkeypatch.setattr(burn_mod, "burn_subtitles", fake_burn)  # the step imports it at call time
    params["rewrap"] = {"max_width": 40}
    _, sidecar = Orchestrator._run_subtitle_step(step, tmp_path)
    assert burned
    texts = [cue.text for cue in parse_srt(sidecar.read_text(encoding="utf-8"))]
    long_ones = [text for text in texts if LONG.split()[0] in text]
    assert len(long_ones) == 2  # bottom and top language
    assert all(text_width(line) <= 40 for text in long_ones for line in text.splitlines())


def test_subtitle_step_single_language_rewrap_true(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import videofactory.subtitle_burn as burn_mod
    from videofactory.orchestrator import Orchestrator
    from videofactory.providers.base import StepSpec
    from videofactory.subtitles import parse_ass

    srt = tmp_path / "single.srt"
    srt.write_text(to_srt([Cue(0, 4, LONG), Cue(5, 7, "Fine as is")]), encoding="utf-8")
    step = StepSpec(
        step_id="single", name="subs", step_type="video.subtitle", backend="local", model_id="local:ffmpeg-subtitle",
        inputs={"video": "v.mp4", "subtitles": str(srt)}, params={"rewrap": True, "lint": True},
    )
    burned_ass: list[str] = []

    def fake_burn(video, subs, out, **kwargs):  # type: ignore[no-untyped-def]
        burned_ass.append(Path(subs).read_text(encoding="utf-8-sig"))
        Path(out).write_bytes(b"mp4")
        return Path(out)

    monkeypatch.setattr(burn_mod, "burn_subtitles", fake_burn)
    _, sidecar = Orchestrator._run_subtitle_step(step, tmp_path)
    assert len(burned_ass) == 1
    for parsed in (parse_srt(sidecar.read_text(encoding="utf-8")), parse_ass(burned_ass[0])):
        first = parsed[0].text
        assert "\n" in first
        assert all(text_width(line) <= 42 for line in first.splitlines())
