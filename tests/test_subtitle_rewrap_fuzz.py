"""Seeded random tests for `rewrap_cues` / `wrap_text`: what must hold for any text."""

from __future__ import annotations

import random
import re

from videofactory.subtitles import Cue, rewrap_cues, text_width, visible_text, wrap_text

WORDS = [
    "we", "should", "leave", "before", "the", "storm", "harbour", "tonight,", "or", "stay.", "Hello!", "it's",
    "really-long-hyphenated-word", "Dr.", "10:30", "(sighs)", "♪", "<i>", "</i>", "<b>bold</b>",
    "오늘은", "비가", "오니까", "우산을", "가져가세요.", "今日は", "雨が", "降って", "います。", "「本当？」", "你好", "世界！",
]
CJK = list("今日は雨が降っていますので傘を持って行きます本当世界你好我们走吧") + list("、。！？」）…ー") + ["「", "<i>", "</i>"]
NO_LINE_START = set("、。，．！？：；）」』】〉》ー々ぁぃぅぇぉっゃゅょァィゥェォッャュョ,.!?:;)]}…‥・］｝")


def _mixed(r: random.Random) -> str:
    text = ""
    for _ in range(r.randint(1, 30)):
        text += (r.choice([" ", " ", " ", "\n", ""]) if text else "") + r.choice(WORDS)
    return text


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def test_rewrap_keeps_text_fits_and_is_stable_on_random_input() -> None:
    for seed in range(3000):
        r = random.Random(seed)
        cue = Cue(0, 3, _mixed(r))
        width, lines_max = r.choice([8, 12, 20, 32, 42]), r.choice([1, 2, 3])
        (out,) = rewrap_cues([cue], max_width=width, max_lines=lines_max)
        lines = out.text.splitlines()
        if out.text != cue.text:
            assert len(lines) <= lines_max and all(text_width(line) <= width for line in lines), seed
            assert _squash(out.text) == _squash(cue.text), seed  # words and tags kept, in order
            assert all(line.strip() for line in lines), seed
        assert rewrap_cues([out], max_width=width, max_lines=lines_max) == [out], seed  # nothing left to do


def test_rewrapped_japanese_and_chinese_lines_never_start_with_closing_punctuation() -> None:
    for seed in range(3000):
        r = random.Random(seed)
        text = "".join(r.choice(CJK) + ("\n" if r.random() < 0.05 else "") for _ in range(r.randint(2, 60)))
        text = text.strip("\n")
        if not visible_text(text).strip():
            continue
        (out,) = rewrap_cues([Cue(0, 3, text)], max_width=r.choice([10, 16, 20, 30]), max_lines=r.choice([1, 2, 3]))
        if out.text == text:
            continue
        assert _squash(out.text) == _squash(text), seed
        assert not any(visible_text(line)[:1] in NO_LINE_START for line in out.text.splitlines()[1:]), seed


def test_punctuation_behind_a_tag_stays_on_the_line_before() -> None:
    assert wrap_text("吧你）で界は好<i>…きて降てっ？", 20) == ["吧你）で界は", "好<i>…きて降てっ？"]
    assert wrap_text("界は<i>で傘界雨ま<i>！</i>すいま。日你", 16, 3) == ["界は<i>で傘界雨", "ま<i>！</i>すいま。日你"]


def test_joined_lines_get_no_space_at_an_ellipsis_or_a_tag_only_line() -> None:
    (cue,) = rewrap_cues([Cue(0, 3, "雨が\n…行きます\n本当")], max_width=30, max_lines=1)
    assert cue.text == "雨が…行きます本当"
    (cue,) = rewrap_cues([Cue(0, 3, "<i>雨が降っています\n</i>")], max_width=30, max_lines=1)
    assert cue.text == "<i>雨が降っています</i>"


def test_opening_tag_lines_and_trailing_open_tags_never_orphan() -> None:
    (cue,) = rewrap_cues([Cue(0, 4, "Hello there\n<i>\nworld again</i>")], max_width=12, max_lines=2)
    assert cue.text == "Hello there\n<i>world again</i>"
    (cue,) = rewrap_cues([Cue(0, 3, "<i>\n雨が\n降る</i>")], max_width=30, max_lines=1)
    assert cue.text == "<i>雨が降る</i>"
    (cue,) = rewrap_cues([Cue(0, 3, "亚历山大\n·大帝")], max_width=30, max_lines=1)
    assert cue.text == "亚历山大·大帝"
    assert wrap_text("今日は雨…<b>傘を持つ</b>", 10) == ["今日は雨…", "<b>傘を持つ</b>"]
