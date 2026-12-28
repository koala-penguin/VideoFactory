"""Shape checks for a ``video.subtitle`` step's params, shared by the step and `vf validate`.

Only what can be judged from the manifest itself: types, allowed keys and languages. Anything
that needs the subtitle files or the cues (bad limits, lint results) stays in the step.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from .subtitle_burn import BurnError, iso639_2

SECONDS_PARAMS = ("start", "title_duration", "cps", "min_duration", "max_duration", "gap")
WHOLE_PARAMS = ("max_width", "max_lines")
REWRAP_KEYS = frozenset({"max_width", "max_lines"})
FIX_KEYS = frozenset({"gap", "min_duration", "max_cps", "min_gap"})


def _is_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _is_whole(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, int)


def _switch(value: Any) -> Any:
    """``true`` means "with defaults" ({}); ``false``/missing means off (None)."""
    if value is False or value is None:
        return None
    return {} if value is True else value


def subtitle_param_problems(params: Mapping[str, Any], inputs: Mapping[str, Any]) -> list[str]:
    """Every shape problem in a ``video.subtitle`` step's params, in the order the step meets them."""
    problems: list[str] = []
    for key in SECONDS_PARAMS:
        val = params.get(key)
        if val is not None and not _is_number(val):
            problems.append("params.cps must be a number" if key == "cps" else f"params.{key} must be a number of seconds")
    for key in WHOLE_PARAMS:
        val = params.get(key)
        if val is not None and not _is_whole(val):
            problems.append(f"params.{key} must be a whole number")
    for key in ("script", "script_top"):
        if params.get(key) is not None and not isinstance(params[key], str):
            problems.append(f"params.{key} must be text")
    for key in ("sheet_column", "sheet_column_top"):
        if key in params and not isinstance(params[key], str):
            problems.append(f"params.{key} must be a column name, e.g. translation")
    rewrap = _switch(params.get("rewrap"))
    if rewrap is not None and (
        not isinstance(rewrap, dict) or set(rewrap) - REWRAP_KEYS or not all(_is_whole(v) for v in rewrap.values())
    ):
        problems.append("params.rewrap must be true or a mapping of max_width and max_lines (whole numbers)")
    fix = _switch(params.get("fix"))
    if fix is not None and (not isinstance(fix, dict) or set(fix) - FIX_KEYS):
        problems.append("params.fix must be true or a mapping of gap, min_duration, max_cps and min_gap")
    mode = params.get("mode", "burn")
    if mode not in ("burn", "soft"):
        problems.append("params.mode must be 'burn' or 'soft'")
    if mode == "soft":
        has_top = inputs.get("subtitles_top") is not None or params.get("script_top") is not None
        for key, needed in (("lang", True), ("lang_top", has_top)):
            if not needed:
                continue
            value = params.get(key)
            if not isinstance(value, str):
                problems.append(f"params.{key} is needed for soft subtitles (e.g. ko, en, jpn)")
                continue
            try:
                iso639_2(value)
            except BurnError as exc:
                problems.append(f"params.{key}: {exc}")
    lint = _switch(params.get("lint"))
    if lint is not None and not isinstance(lint, dict):
        problems.append("params.lint must be true or a mapping of limits")
    for key in ("font_size", "crf"):
        val = params.get(key)
        if val is not None and not _is_whole(val):
            problems.append(f"params.{key} must be a whole number")
    font_size = params.get("font_size")
    if _is_whole(font_size) and font_size <= 0:
        problems.append("params.font_size must be positive")
    return problems
