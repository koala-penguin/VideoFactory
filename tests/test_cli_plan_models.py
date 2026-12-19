"""`vf plan --json`, the plan summary line, and `vf models`."""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from videofactory.cli import main

ROOT = Path(__file__).resolve().parents[1]
HELLO = ROOT / "examples" / "hello_offline.yaml"
CLOUD = ROOT / "examples" / "smoke_test_cloud_first.yaml"


def test_plan_json_lists_steps_and_summary(tmp_path: Path) -> None:
    result = CliRunner().invoke(main, ["--workspace", str(tmp_path), "plan", "--json", str(HELLO)])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["manifest"] == "hello_offline" and data["routing_mode"] == "local_first"
    assert data["summary"] == {"steps": 4, "to_run": 4, "cached": 0, "metered_to_run": 0}
    final = data["steps"][-1]
    assert final["name"] == "final_cut" and final["model"] == "local:ffmpeg-assemble"
    assert set(final["depends_on"]) == {"title_card", "color_bars", "motion_pattern"}
    assert {s["status"] for s in data["steps"]} <= {"RUN", "PROVISIONAL", "CACHED"}


def test_plan_table_ends_with_a_summary_line(tmp_path: Path) -> None:
    result = CliRunner().invoke(main, ["--workspace", str(tmp_path), "plan", str(HELLO)])
    assert result.exit_code == 0, result.output
    assert "4 steps: 4 to run, 0 cached, 0 metered to run" in result.output


def test_plan_json_counts_metered_steps(tmp_path: Path) -> None:
    result = CliRunner().invoke(main, ["--workspace", str(tmp_path), "plan", "--json", str(CLOUD)])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    metered = [s for s in data["steps"] if s["cost_class"] == "metered"]
    assert data["summary"]["metered_to_run"] == len(metered)


def test_models_lists_routing_order_and_rejects_typos() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["models", "--type", "video.subtitle", "--json"])
    assert result.exit_code == 0, result.output
    assert [m["id"] for m in json.loads(result.output)] == ["local:ffmpeg-subtitle"]

    local = json.loads(runner.invoke(main, ["models", "--type", "video.generate", "--mode", "local_first", "--json"]).output)
    cloud = json.loads(runner.invoke(main, ["models", "--type", "video.generate", "--mode", "cloud_first", "--json"]).output)
    assert local[0]["backend"] == "comfyui" and cloud[0]["backend"] == "flow"

    every = json.loads(runner.invoke(main, ["models", "--json"]).output)
    assert any(m["id"] == "local:ffmpeg-assemble" for m in every)

    typo = runner.invoke(main, ["models", "--type", "video.genrate"])
    assert typo.exit_code == 1 and "Did you mean 'video.generate'?" in typo.output
