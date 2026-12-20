"""`vf validate` reports every manifest problem at once and never touches the workspace."""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from videofactory.cli import main

ROOT = Path(__file__).resolve().parents[1]

BAD = """name: t
steps:
  - name: a
    type: video.subtitel
  - name: b
    type: video.assemble
    backend: local
    inputs: {clips: [step:zz]}
  - name: c
    type: video.generate
    model: flow:nope
"""


def test_validate_examples_pass_without_writing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    examples = sorted(str(p) for p in (ROOT / "examples").glob("*.yaml"))
    result = CliRunner().invoke(main, ["validate", *examples])
    assert result.exit_code == 0, result.output
    assert result.output.count(": OK (") == len(examples)
    assert list(tmp_path.iterdir()) == []  # no state.sqlite, no outputs


def test_validate_lists_every_problem(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text(BAD, encoding="utf-8")
    good = ROOT / "examples" / "hello_offline.yaml"
    result = CliRunner().invoke(main, ["validate", str(good), str(bad)])
    assert result.exit_code == 1
    out = result.output
    assert "hello_offline.yaml: OK" in out
    assert "depends on unknown step 'zz'" in out
    assert "Did you mean 'video.subtitle'?" in out
    assert "step 'c': Unknown model 'flow:nope'" in out


def test_validate_reports_field_and_yaml_errors(tmp_path: Path) -> None:
    missing = tmp_path / "m.yaml"
    missing.write_text("name: t\nsteps:\n  - name: a\n  - type: image.synthetic\n", encoding="utf-8")
    broken = tmp_path / "y.yaml"
    broken.write_text("name: [unclosed\n", encoding="utf-8")
    listy = tmp_path / "l.yaml"
    listy.write_text("- just\n- a list\n", encoding="utf-8")
    result = CliRunner().invoke(main, ["validate", str(missing), str(broken), str(listy)])
    assert result.exit_code == 1
    assert "steps.0.type: Field required" in result.output and "steps.1.name: Field required" in result.output
    assert "can't read YAML" in result.output and "must be a mapping" in result.output


def test_plan_reports_dependency_errors_without_traceback(tmp_path: Path) -> None:
    bad = tmp_path / "dep.yaml"
    bad.write_text(
        "name: t\nsteps:\n  - name: b\n    type: video.assemble\n    backend: local\n    inputs: {clips: [step:zz]}\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(main, ["--workspace", str(tmp_path / "ws"), "plan", str(bad)])
    assert result.exit_code == 1 and "unknown step 'zz'" in result.output and "Traceback" not in result.output


def test_validate_json(tmp_path: Path) -> None:
    import json

    bad = tmp_path / "bad.yaml"
    bad.write_text(BAD, encoding="utf-8")
    good = ROOT / "examples" / "hello_offline.yaml"
    result = CliRunner().invoke(main, ["validate", "--json", str(good), str(bad)])
    assert result.exit_code == 1
    data = json.loads(result.output)
    assert data[0] == {"path": str(good), "ok": True, "name": "hello_offline", "steps": 4, "problems": []}
    assert data[1]["ok"] is False and data[1]["name"] == "t" and len(data[1]["problems"]) == 3
