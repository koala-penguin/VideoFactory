"""`vf validate` names params that a built-in local step never reads (typos such as `rewarp`)."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory.cli import main
from videofactory.manifest_check import COMMON_PARAMS, LOCAL_STEP_PARAMS, unknown_params
from videofactory.orchestrator import Orchestrator
from videofactory.providers.base import StepSpec

MANIFEST = """name: t
steps:
  - name: clip
    type: video.synthetic
    params: {duration: 2, colour: red}
  - name: subs
    type: video.subtitle
    inputs: {video: step:clip}
    params: {script: "Hi.", rewarp: true, font_size: 40, estimated_credits: 0}
  - name: cloud
    type: video.generate
    params: {anything_goes: 1}
"""


def test_validate_names_unknown_local_params_with_a_suggestion(tmp_path: Path) -> None:
    path = tmp_path / "m.yaml"
    path.write_text(MANIFEST, encoding="utf-8")
    result = CliRunner().invoke(main, ["validate", str(path)])
    assert result.exit_code == 1
    assert "step 'clip': unknown param 'colour' for video.synthetic (did you mean 'color'?)" in result.output
    assert "step 'subs': unknown param 'rewarp' for video.subtitle (did you mean 'rewrap'?)" in result.output
    assert "anything_goes" not in result.output  # provider steps pass their params through
    assert "estimated_credits" not in result.output and "font_size" not in result.output


def test_unknown_params_without_a_close_match_lists_the_known_ones() -> None:
    (msg,) = unknown_params("image.synthetic", {"zzz": 1})
    assert msg.startswith("unknown param 'zzz' for image.synthetic (known: color_a, color_b, direction")
    assert unknown_params("video.synthetic", {"poll_timout_s": 10}) == [
        "unknown param 'poll_timout_s' for video.synthetic (did you mean 'poll_timeout_s'?)"
    ]
    assert unknown_params("video.generate", {"zzz": 1}) == []


class _Recording(dict):  # type: ignore[type-arg]
    """A params dict that remembers every key the step looks at."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self.read: set[str] = set()

    def get(self, key, default=None):  # type: ignore[no-untyped-def]
        self.read.add(key)
        return super().get(key, default)

    def __getitem__(self, key):  # type: ignore[no-untyped-def]
        self.read.add(key)
        return super().__getitem__(key)

    def __contains__(self, key: object) -> bool:
        self.read.add(str(key))
        return super().__contains__(key)


def _step(step_type: str, params: dict[str, object], inputs: dict[str, object]) -> StepSpec:
    return StepSpec(step_id="abc", name="s", step_type=step_type, backend="local", model_id="local:x",
                    inputs=inputs, params=_Recording(params))


@pytest.mark.parametrize("mode", ["burn", "soft"])
def test_every_param_the_subtitle_step_reads_is_known(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    import videofactory.subtitle_burn as burn_mod

    def fake(video, subs, out, **kwargs):  # type: ignore[no-untyped-def]
        Path(out).write_bytes(b"x")
        return Path(out)

    monkeypatch.setattr(burn_mod, "burn_subtitles", fake)
    monkeypatch.setattr(burn_mod, "mux_subtitles", fake)
    params = {"script": "Hello there.", "script_top": "Hallo.", "rewrap": True, "fix": True, "lint": True,
              "mode": mode, "lang": "en", "lang_top": "de"}
    step = _step("video.subtitle", params, {"video": str(tmp_path / "v.mp4")})
    Orchestrator._run_subtitle_step(step, tmp_path)
    assert step.params.read <= LOCAL_STEP_PARAMS["video.subtitle"], step.params.read - LOCAL_STEP_PARAMS["video.subtitle"]


def test_every_param_the_subtitle_sheet_path_reads_is_known(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import videofactory.subtitle_burn as burn_mod

    def fake(video, subs, out, **kwargs):  # type: ignore[no-untyped-def]
        Path(out).write_bytes(b"x")
        return Path(out)

    monkeypatch.setattr(burn_mod, "burn_subtitles", fake)
    sheet = tmp_path / "lines.csv"
    sheet.write_text("start,hold,kind,text,translation\n0,2,line,Hello there.,Hallo.\n", encoding="utf-8")
    params = {"sheet_column": "text", "sheet_column_top": "translation"}
    step = _step(
        "video.subtitle",
        params,
        {"video": str(tmp_path / "v.mp4"), "subtitles": str(sheet), "subtitles_top": str(sheet)},
    )
    Orchestrator._run_subtitle_step(step, tmp_path)
    assert {"sheet_column", "sheet_column_top"} <= step.params.read
    assert step.params.read <= LOCAL_STEP_PARAMS["video.subtitle"], step.params.read - LOCAL_STEP_PARAMS["video.subtitle"]


@pytest.mark.parametrize(
    ("step_type", "target", "inputs"),
    [
        ("video.synthetic", "generate_synthetic_video", {}),
        ("image.synthetic", "generate_synthetic_image", {}),
        ("video.assemble", "assemble_video", {"clips": ["a.mp4"]}),
    ],
)
def test_every_param_the_other_local_steps_read_is_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step_type: str, target: str, inputs: dict[str, object],
) -> None:
    import videofactory.orchestrator as orch_mod

    monkeypatch.setattr(orch_mod, target, lambda *a, **k: None)
    orch = Orchestrator.__new__(Orchestrator)
    orch.root = tmp_path
    step = _step(step_type, {}, inputs)
    orch._run_local_step(step)
    assert step.params.read, "the step should read at least one param"
    assert step.params.read <= LOCAL_STEP_PARAMS[step_type] | COMMON_PARAMS, step.params.read
