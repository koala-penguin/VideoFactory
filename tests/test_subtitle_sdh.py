"""`strip_sdh` / `vf subtitle convert --strip-sdh`: turn closed captions into plain subtitles."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory.cli import main
from videofactory.subtitles import Cue, read_subtitles, strip_sdh


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("[door slams]", None),
        ("JOHN: Where were you?", "Where were you?"),
        ("MAN ON PHONE: Hello?", "Hello?"),
        ("- MARY: Out.\n- JOHN: Again?", "- Out.\n- Again?"),
        ("(LAUGHS) That's funny.", "That's funny."),
        ("♪ ♪", None),
        ("♪ Happy birthday to you ♪", "♪ Happy birthday to you ♪"),  # lyrics stay
        ("We meet at 10:30.", "We meet at 10:30."),
        ("Dr. Kim: hello", "Dr. Kim: hello"),  # only labels in capitals
        ("I said: no.", "I said: no."),
        ("(笑) 진짜?", "진짜?"),
        ("［음악］", None),
        ("- [sighs]\n- I know.", "I know."),  # a lone dialogue dash goes too
        ("<i>[sighs]</i>", None),  # italic sound notes leave no empty tags behind
        ("<i>(LAUGHS)</i> That's funny.", "That's funny."),
        ("<i>[music]</i>\n<i>Hold on.</i>", "<i>Hold on.</i>"),
        ("JOHN:\nWhere were you?", "Where were you?"),  # a label on its own line
        ("-20 degrees.", "-20 degrees."),  # negative number untouched
        ("[shivers]\n-20 degrees.", "-20 degrees."),
        ("-- Wait.", "-- Wait."),  # double-dash untouched
        ("<i>MAN ON RADIO: Watch out!</i>", "<i>Watch out!</i>"),  # styled speaker label
        ("<i>JOHN:</i> Hello", "Hello"),  # no empty <i></i> left behind
        ("<i>JOHN:</i>", None),
        ("<s>[sighs]</s>", None),
        ("♩ ♬", None),
    ],
)
def test_strip_sdh(text: str, kept: str | None) -> None:
    out = strip_sdh([Cue(1, 2, text, style="Top")])
    assert [c.text for c in out] == ([] if kept is None else [kept])
    assert all(c.style == "Top" and (c.start, c.end) == (1, 2) for c in out)


def test_convert_strip_sdh(tmp_path: Path) -> None:
    src = tmp_path / "film.en.sdh.srt"
    src.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\n[thunder]\n\n"
        "2\n00:00:02,500 --> 00:00:04,000\nANNA: We should go.\n",
        encoding="utf-8",
    )
    out = tmp_path / "film.en.srt"
    result = CliRunner().invoke(main, ["subtitle", "convert", str(src), "--strip-sdh", "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert [(c.start, c.text) for c in read_subtitles(out)] == [(2.5, "We should go.")]
