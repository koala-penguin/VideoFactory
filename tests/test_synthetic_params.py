"""`video.synthetic` / `image.synthetic` param values: `vf validate` and the generators agree."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from videofactory.cli import main
from videofactory.providers.base import ErrorClass, ProviderError
from videofactory.providers.local_media import (
    generate_synthetic_image,
    generate_synthetic_video,
    synthetic_image_kwargs,
    synthetic_image_problems,
    synthetic_video_kwargs,
    synthetic_video_problems,
)

VIDEO_BAD = [
    ({"pattern": "plasma"}, "Unknown synthetic video pattern 'plasma'"),
    ({"duration": "long"}, "'duration' must be a number"),
    ({"duration": 120}, "'duration'=120.0 is outside [0.5, 60.0]"),
    ({"width": 10}, "'width'=10 is outside [64, 3840]"),
    ({"fps": None}, "'fps' must be an integer"),
    ({"width": 641}, "size 641x720 must use even dimensions"),
    ({"pattern": "color", "color": "red; rm"}, "'color'='red; rm' must be a color name or #RRGGBB"),
]
IMAGE_BAD = [
    ({"height": 5}, "'height'=5 is outside [16, 4320]"),
    ({"direction": "diagonal"}, "direction must be 'horizontal' or 'vertical'"),
    ({"color_a": "#12"}, "'color_a'='#12' must be a color name"),
    ({"color_b": "notacolour"}, "unknown color specifier"),
]


@pytest.mark.parametrize(("params", "expected"), VIDEO_BAD)
def test_video_generator_refuses_with_the_first_problem(tmp_path: Path, params: dict, expected: str) -> None:
    kwargs = synthetic_video_kwargs(params)
    (first, *_) = synthetic_video_problems(**kwargs)
    assert expected in first
    with pytest.raises(ProviderError) as info:
        generate_synthetic_video(tmp_path / "x.mp4", **kwargs)
    assert str(info.value) == first
    assert info.value.error_class == ErrorClass.PRE_SUBMIT and info.value.charged == "no"
    assert not (tmp_path / "x.mp4").exists()


@pytest.mark.parametrize(("params", "expected"), IMAGE_BAD)
def test_image_generator_refuses_with_the_first_problem(tmp_path: Path, params: dict, expected: str) -> None:
    kwargs = synthetic_image_kwargs(params)
    (first, *_) = synthetic_image_problems(**kwargs)
    assert expected in first
    with pytest.raises(ProviderError) as info:
        generate_synthetic_image(tmp_path / "x.png", **kwargs)
    assert str(info.value) == first
    assert not (tmp_path / "x.png").exists()


def test_defaults_and_good_values_have_no_problems(tmp_path: Path) -> None:
    assert synthetic_video_problems(**synthetic_video_kwargs({})) == []
    assert synthetic_video_problems(**synthetic_video_kwargs({"pattern": "color", "color": "#102030", "fps": "24"})) == []
    assert synthetic_image_problems(**synthetic_image_kwargs({})) == []
    out = generate_synthetic_image(tmp_path / "ok.png", **synthetic_image_kwargs({"width": 32, "height": 16}))
    assert out.stat().st_size > 0


def test_validate_lists_every_synthetic_problem(tmp_path: Path) -> None:
    path = tmp_path / "m.yaml"
    path.write_text(
        "name: t\nsteps:\n"
        "  - name: clip\n    type: video.synthetic\n    params: {pattern: plasma, width: 641, fps: 0}\n"
        "  - name: card\n    type: image.synthetic\n    params: {direction: diagonal}\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(main, ["validate", str(path)])
    assert result.exit_code == 1
    for expected in ("step 'clip': Unknown synthetic video pattern 'plasma'", "step 'clip': Synthetic media param 'fps'=0",
                     "step 'clip': Synthetic video size 641x720", "step 'card': Synthetic image direction"):
        assert expected in result.output
