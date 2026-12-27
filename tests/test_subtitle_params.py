"""`video.subtitle` param shapes are checked the same way by `vf validate` and by the step itself."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory.cli import main
from videofactory.orchestrator import Orchestrator
from videofactory.providers.base import ErrorClass, ProviderError, StepSpec
from videofactory.subtitle_params import subtitle_param_problems

BAD_PARAMS: list[tuple[dict[str, object], dict[str, object], str]] = [
    ({"start": "soon"}, {}, "params.start must be a number of seconds"),
    ({"cps": float("nan")}, {}, "params.cps must be a number"),
    ({"max_width": 4.5}, {}, "params.max_width must be a whole number"),
    ({"script": 3}, {}, "params.script must be text"),
    ({"sheet_column": 1}, {}, "params.sheet_column must be a column name"),
    ({"rewrap": {"max_width": "40"}}, {}, "params.rewrap must be true or a mapping"),
    ({"fix": "yes"}, {}, "params.fix must be true or a mapping"),
    ({"mode": "hard"}, {}, "params.mode must be 'burn' or 'soft'"),
    ({"mode": "soft"}, {}, "params.lang is needed for soft subtitles"),
    ({"mode": "soft", "lang": "klingon"}, {}, "params.lang: Unknown language 'klingon'"),
    ({"mode": "soft", "lang": "ko"}, {"subtitles_top": "en.srt"}, "params.lang_top is needed for soft subtitles"),
    ({"lint": "strict"}, {}, "params.lint must be true or a mapping of limits"),
    ({"crf": "18"}, {}, "params.crf must be a whole number"),
    ({"font_size": 0}, {}, "params.font_size must be positive"),
]


@pytest.mark.parametrize(("params", "inputs", "expected"), BAD_PARAMS)
def test_step_fails_with_the_same_message_before_reading_any_file(
    tmp_path: Path, params: dict[str, object], inputs: dict[str, object], expected: str,
) -> None:
    full = {"script": "Hi.", **params}
    (first, *_) = subtitle_param_problems(full, inputs)
    assert expected in first
    step = StepSpec(
        step_id="abc", name="subs", step_type="video.subtitle", backend="local", model_id="local:ffmpeg-subtitle",
        inputs={"video": str(tmp_path / "missing.mp4"), **inputs}, params=full,
    )
    with pytest.raises(ProviderError) as info:
        Orchestrator._run_subtitle_step(step, tmp_path)
    assert str(info.value) == f"Step 'subs': {first}"
    assert info.value.error_class == ErrorClass.PRE_SUBMIT and info.value.charged == "no"


def test_good_params_have_no_problems() -> None:
    params = {"script": "Hi.", "script_top": "Hallo.", "rewrap": {"max_width": 37}, "fix": True, "lint": {"max_cps": 17},
              "mode": "soft", "lang": "pt-BR", "lang_top": "deu", "crf": 20, "font_size": 48, "start": 0.5}
    assert subtitle_param_problems(params, {}) == []
    assert subtitle_param_problems({"rewrap": False, "fix": None, "lint": False}, {}) == []


def test_validate_lists_every_subtitle_param_problem(tmp_path: Path) -> None:
    path = tmp_path / "m.yaml"
    path.write_text(
        "name: t\nsteps:\n  - name: clip\n    type: video.synthetic\n"
        "  - name: subs\n    type: video.subtitle\n    inputs: {video: step:clip}\n"
        "    params: {script: Hi., fix: maybe, mode: soft, lang: klingon, crf: '18'}\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(main, ["validate", str(path)])
    assert result.exit_code == 1
    for expected in ("params.fix must be true or a mapping", "params.lang: Unknown language 'klingon'",
                     "params.crf must be a whole number"):
        assert f"step 'subs': {expected}" in result.output
