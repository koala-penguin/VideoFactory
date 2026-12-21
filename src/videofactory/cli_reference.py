"""Generate docs/CLI.md from the click commands: `python -m videofactory.cli_reference > docs/CLI.md`."""

from __future__ import annotations

import inspect

import click

from .cli import main

HEADER = """# `vf` command reference

Generated from the commands' own help by `python -m videofactory.cli_reference > docs/CLI.md`;
`tests/test_cli_reference.py` fails when this page is out of date. Run any command with `--help`
for the same text.
"""


def _cell(text: str) -> str:
    """Escape pipes so option choices like [srt|ass] stay inside one table cell."""
    return text.replace("|", "\\|")


def _walk(cmd: click.Command, path: list[str]) -> list[tuple[list[str], click.Command]]:
    found = [(path, cmd)]
    if isinstance(cmd, click.Group):
        for name in sorted(cmd.commands):
            found += _walk(cmd.commands[name], [*path, name])
    return found


def _markdown(doc: str) -> str:
    """Help text as Markdown: a paragraph that click keeps unwrapped (it starts with a ``\\b``
    line, e.g. a config example) becomes a fenced block, so its lines stay as written."""
    paras = []
    for para in doc.split("\n\n"):
        lines = para.split("\n")
        if lines and lines[0].strip() == "\b":
            paras.append("```text\n" + "\n".join(lines[1:]) + "\n```")
        else:
            paras.append(para)
    return "\n\n".join(paras)


def render() -> str:
    parts = [HEADER]
    for path, cmd in _walk(main, ["vf"]):
        if cmd.hidden:
            continue
        ctx = click.Context(cmd, info_name=" ".join(path))
        usage = cmd.get_usage(ctx).replace("Usage: ", "", 1)
        parts.append(f"\n## `{' '.join(path)}`\n")
        # cleandoc: Python 3.13 strips docstring indentation at compile time, 3.11/3.12 don't.
        doc = inspect.cleandoc(cmd.help or "")
        if doc:
            parts.append(f"\n{_markdown(click.unstyle(doc))}\n")
        parts.append(f"\n```text\n{usage}\n```\n")
        rows = []
        for param in cmd.get_params(ctx):
            record = param.get_help_record(ctx)
            if record:
                opt, desc = record
                rows.append(f"| `{_cell(opt)}` | {_cell(desc)} |")
        if rows:
            parts.append("\n| Option | Description |\n| --- | --- |\n" + "\n".join(rows) + "\n")
    return "".join(parts)


if __name__ == "__main__":  # pragma: no cover
    print(render(), end="")
