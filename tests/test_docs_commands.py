"""Docs only mention `vf` commands, subcommands and options that exist."""

from __future__ import annotations

import re
from pathlib import Path

import click
import pytest

from videofactory.cli import main

ROOT = Path(__file__).resolve().parents[1]
# AGENTS.md / PRODUCTION_RULES.md name the banned `vf tts` on purpose, so they are not scanned.
DOCS = sorted(
    [ROOT / "README.md", ROOT / "CONTRIBUTING.md", *(ROOT / "docs").glob("*.md"), *(ROOT / "examples").rglob("*.md")]
)
_GLOBAL = re.compile(r"(?:\s+--workspace(?:[ =]\S+)?)*")
_CALL = re.compile(r"(?<![\w/.-])vf" + _GLOBAL.pattern + r"\s+([a-z][a-z-]+)((?:[ \t]+[^\s`#|]+)*)")


def _options(cmd: click.Command) -> set[str]:
    names: set[str] = set()
    for param in cmd.params:
        names.update(o for o in getattr(param, "opts", []) + getattr(param, "secondary_opts", []) if o.startswith("-"))
    return names | {"--help"}


def _calls(path: Path):
    for line in path.read_text(encoding="utf-8").splitlines():
        for m in _CALL.finditer(line):
            yield line, m.group(1), m.group(2).split()


def _problems(doc: Path) -> list[str]:
    problems = []
    for line, name, rest in _calls(doc):
        cmd = main.commands.get(name)
        if cmd is None:
            problems.append(f"unknown command `vf {name}`: {line.strip()}")
            continue
        args = rest
        if isinstance(cmd, click.Group) and args and not args[0].startswith("-") and args[0] in cmd.commands:
            cmd, args = cmd.commands[args[0]], args[1:]
        known = _options(cmd)
        for token in args:
            opt = token.split("=", 1)[0]
            if re.fullmatch(r"--?[a-z][\w-]*", opt) and opt not in known:
                problems.append(f"`{opt}` is not an option of `{cmd.name}`: {line.strip()}")
    return problems


@pytest.mark.parametrize("doc", [d for d in DOCS if d.exists()], ids=lambda p: p.relative_to(ROOT).as_posix())
def test_documented_vf_calls_exist(doc: Path) -> None:
    problems = _problems(doc)
    assert not problems, "\n".join(problems)


def test_checker_catches_drift(tmp_path: Path) -> None:
    doc = tmp_path / "x.md"
    doc.write_text(
        "vf subtitle build film.txt --lang ko --nope\n"
        "vf --workspace ./w render x.yaml\n"
        "vf plan --json a.yaml   # fine\n"
        "Run `vf plugins new my_api --dir out` to start.\n",
        encoding="utf-8",
    )
    found = _problems(doc)
    assert len(found) == 2
    assert "`--nope` is not an option of `build`" in found[0] and "unknown command `vf render`" in found[1]
