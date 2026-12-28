"""VideoFactory (`vf`) command-line interface."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import click
import uvicorn
from rich.console import Console
from rich.table import Table

from . import __version__
from .browser_guard import profile_dir, resolve_browser_executable
from .manifest import load_manifest
from .mcp_server import build_orchestrator, default_workspace_root, run_mcp
from .providers.comfyui import ComfyUIProvider
from .providers.flow import default_gflow_exe
from .providers.local_media import assemble_video
from .providers.notebooklm import default_nlm_exe
from .state import StateStore
from .studio import create_app
from .subtitle_cli import subtitle

console = Console(stderr=True)


@click.group()
@click.version_option(version=__version__)
@click.option(
    "--workspace",
    type=click.Path(path_type=Path),
    envvar="VF_WORKSPACE",
    default=None,
    help="VideoFactory workspace root (defaults to VF_WORKSPACE or current directory).",
)
@click.pass_context
def main(ctx: click.Context, workspace: Path | None) -> None:
    """VideoFactory: frugal multi-backend AI video production suite."""
    ctx.ensure_object(dict)
    if workspace is None or (
        ctx.get_parameter_source("workspace") == click.core.ParameterSource.ENVIRONMENT
        and not (os.environ.get("VF_WORKSPACE") or "").strip()
    ):
        resolved = default_workspace_root()
    else:
        resolved = workspace.resolve()
    ctx.obj["workspace"] = resolved


def _tool_path(name: str) -> str | None:
    from .providers.local_media import find_ffmpeg_bin

    try:
        return find_ffmpeg_bin(name)
    except FileNotFoundError:
        return None


@main.command()
@click.option("--json", "as_json", is_flag=True, help="Print the report as JSON (for scripts and CI).")
@click.pass_context
def doctor(ctx: click.Context, as_json: bool) -> None:
    """Inspect browsers, ComfyUI, isolated venvs, provider auth, and circuit breakers."""
    root: Path = ctx.obj["workspace"]
    exe, kind = resolve_browser_executable("chrome")
    if as_json:
        from .subtitle_burn import has_libass

        ffmpeg = _tool_path("ffmpeg")
        with StateStore(root / "state.sqlite") as state:
            orch = build_orchestrator(root, state)
            providers = {}
            for name, prov in orch.providers.items():
                st = prov.preflight()
                providers[name] = {"ready": st.ready, "detail": st.detail, "credits": st.credits}
            flow_prov = orch.providers.get("flow")
            try:
                flow_usage = flow_prov.image_usage() if hasattr(flow_prov, "image_usage") else None
            except Exception:
                flow_usage = None
            breakers = state.list_circuit_breakers()
        report = {
            "version": __version__,
            "workspace": str(root),
            "browser": {"kind": kind, "path": exe},
            "ffmpeg": {"path": ffmpeg, "ffprobe": _tool_path("ffprobe"), "libass": bool(ffmpeg and has_libass(ffmpeg))},
            "providers": providers,
            "circuit_breakers": breakers,
        }
        if flow_usage is not None:
            report["flow_image_usage"] = flow_usage
        click.echo(json.dumps(report, indent=2, ensure_ascii=False, default=str))
        return
    out = Console()
    out.print(f"[bold]Workspace:[/bold] {root}")
    out.print(f"[bold]Browser:[/bold] {kind} ({exe or 'not found'})")

    table = Table(title="VideoFactory Provider Health")
    table.add_column("Backend")
    table.add_column("Ready")
    table.add_column("Detail")

    with StateStore(root / "state.sqlite") as state:
        orch = build_orchestrator(root, state)
        for name, prov in orch.providers.items():
            st = prov.preflight()
            table.add_row(name, "[green]yes[/green]" if st.ready else "[yellow]no[/yellow]", st.detail)
        out.print(table)

        flow_prov = orch.providers.get("flow")
        try:
            flow_usage = flow_prov.image_usage() if hasattr(flow_prov, "image_usage") else {"windows": []}
        except Exception:
            flow_usage = {"windows": []}
        for w in flow_usage.get("windows") or []:
            reset_str = f" (est. reset {w['resets_at']})" if w.get("resets_at") else ""
            out.print(f"[bold]Flow 24h image usage:[/bold] {w.get('pool')} = {w.get('images')}{reset_str}")

        breakers = state.list_circuit_breakers()
        if breakers:
            out.print("[bold]Circuit Breakers:[/bold]", breakers)


@contextmanager
def _manifest_errors(manifest_path: Path) -> Iterator[None]:
    """Show manifest and routing mistakes as a one-line error instead of a traceback."""
    from pydantic import ValidationError

    from .models import ModelValidationError

    try:
        yield
    except ModelValidationError as exc:
        raise click.ClickException(f"{manifest_path}: {exc}") from exc
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(part) for part in first.get("loc", ()))
        raise click.ClickException(f"{manifest_path}: {loc}: {first.get('msg')}") from exc
    except ValueError as exc:  # duplicate names, unknown dependencies, cycles, character-sheet rule
        raise click.ClickException(f"{manifest_path}: {exc}") from exc


def _plan_status(step: Any) -> str:
    return "CACHED" if step.cached else ("PROVISIONAL" if step.provisional else "RUN")


@main.command()
@click.argument("manifest_path", type=click.Path(exists=True, path_type=Path))
@click.option("--json", "as_json", is_flag=True, help="Print the plan as JSON (for scripts and CI).")
@click.pass_context
def plan(ctx: click.Context, manifest_path: Path, as_json: bool) -> None:
    """Validate project.yaml, check retiring models, and print the frugal execution plan."""
    root: Path = ctx.obj["workspace"]
    out = Console()
    with StateStore(root / "state.sqlite") as state:
        orch = build_orchestrator(root, state)
        with _manifest_errors(manifest_path):
            manifest = load_manifest(manifest_path)
            steps = orch.plan(manifest)

    to_run = [s for s in steps if not s.cached]
    summary = {
        "steps": len(steps),
        "to_run": len(to_run),
        "cached": len(steps) - len(to_run),
        "metered_to_run": sum(1 for s in to_run if s.cost_class == "metered"),
    }
    if as_json:
        click.echo(
            json.dumps(
                {
                    "manifest": manifest.name,
                    "routing_mode": manifest.effective_routing_mode,
                    "summary": summary,
                    "steps": [
                        {
                            "name": s.name,
                            "id": s.step_id,
                            "type": s.step_type,
                            "backend": s.backend,
                            "model": s.model_id,
                            "fallbacks": list(s.fallback_models),
                            "cost_tier": s.cost_tier,
                            "cost_class": s.cost_class,
                            "status": _plan_status(s),
                            "depends_on": list(s.dependencies),
                        }
                        for s in steps
                    ],
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    table = Table(title=f"Plan: {manifest.name} (routing_mode={manifest.effective_routing_mode})")
    table.add_column("Step")
    table.add_column("ID")
    table.add_column("Backend")
    table.add_column("Model")
    table.add_column("Fallbacks")
    table.add_column("Tier")
    table.add_column("Status")
    for s in steps:
        fb = ", ".join(s.fallback_models[:2]) + ("..." if len(s.fallback_models) > 2 else "")
        table.add_row(s.name, s.step_id, s.backend, s.model_id, fb or "-", s.cost_tier, _plan_status(s))
    out.print(table)
    out.print(
        f"{summary['steps']} steps: {summary['to_run']} to run, {summary['cached']} cached, "
        f"{summary['metered_to_run']} metered to run"
    )


@main.command("models")
@click.option("--type", "task_type", default=None, help="Only models for this step type, in routing order.")
@click.option("--mode", type=click.Choice(["cloud_first", "local_first"]), default=None,
              help="Routing mode for --type ordering (default: the registry default).")
@click.option("--json", "as_json", is_flag=True, help="Print as JSON.")
def models_cmd(task_type: str | None, mode: str | None, as_json: bool) -> None:
    """List models (built-in and from plugins), or the routing order for one step type."""
    from .models import ModelRegistry, ModelValidationError
    from .plugins import discover_provider_plugins, register_plugin_models

    registry = ModelRegistry()
    register_plugin_models(registry, discover_provider_plugins())
    if task_type:
        try:
            registry.check_task_type(task_type)
            specs = registry.route_chain(task_type, routing_mode=mode, allow_retiring=True)
        except ModelValidationError as exc:
            raise click.ClickException(str(exc)) from exc
    else:
        specs = sorted(registry.models.values(), key=lambda m: (m.backend, m.id))
    rows = [
        {
            "id": m.id,
            "backend": m.backend,
            "types": list(m.task_types),
            "cost_tier": m.cost_tier,
            "cost_class": m.cost_class,
            "retiring": m.retires_on,
        }
        for m in specs
    ]
    if as_json:
        click.echo(json.dumps(rows, indent=2, ensure_ascii=False))
        return
    title = f"Routing order for {task_type}" if task_type else "VideoFactory models"
    table = Table(title=title)
    for col in ("Model", "Backend", "Types", "Cost", "Retires"):
        table.add_column(col)
    for r in rows:
        table.add_row(r["id"], r["backend"], ", ".join(r["types"]), f"{r['cost_class']} ({r['cost_tier']})", r["retiring"] or "-")
    Console().print(table)


@main.command()
@click.argument("manifest_path", type=click.Path(exists=True, path_type=Path))
@click.pass_context
def run(ctx: click.Context, manifest_path: Path) -> None:
    """Execute project.yaml with write-ahead credit safety."""
    root: Path = ctx.obj["workspace"]
    out = Console()
    with StateStore(root / "state.sqlite") as state:
        orch = build_orchestrator(root, state)
        with _manifest_errors(manifest_path):
            manifest = load_manifest(manifest_path)
            orch.plan(manifest)  # routing mistakes surface here, before anything runs
        outputs = orch.run(manifest)
    out.print_json(json.dumps({k: [str(p) for p in v] for k, v in outputs.items()}))


@main.command()
@click.option("--project", default=None, help="Filter by project name.")
@click.pass_context
def status(ctx: click.Context, project: str | None) -> None:
    """Show persisted pipeline steps, budget ledger, and circuit breakers."""
    root: Path = ctx.obj["workspace"]
    out = Console()
    with StateStore(root / "state.sqlite") as state:
        out.print_json(
            json.dumps(
                {
                    "steps": state.list_steps(project),
                    "budgets": state.list_budgets(),
                    "circuit_breakers": state.list_circuit_breakers(),
                }
            )
        )


@main.command("reset-step")
@click.argument("step_id")
@click.option("--reset-attempts", is_flag=True, help="Also reset paid_attempts counter to 0.")
@click.pass_context
def reset_step(ctx: click.Context, step_id: str, reset_attempts: bool) -> None:
    """Reset a FAILED / NEEDS_HUMAN / BLOCKED step back to PENDING for re-execution."""
    root: Path = ctx.obj["workspace"]
    with StateStore(root / "state.sqlite") as state:
        updated = state.reset_step(step_id, reset_paid_attempts=reset_attempts)
    if not updated:
        raise click.ClickException(f"No step found with step_id '{step_id}'.")
    click.echo(f"Reset step '{step_id}' to PENDING.")


@main.group()
def comfy() -> None:
    """Inspect local ComfyUI capabilities."""


@comfy.command("models")
@click.option("--folder", default=None, help="Specific model folder (e.g., diffusion_models, loras).")
def comfy_models(folder: str | None) -> None:
    """List live ComfyUI GPU stats and installed models."""
    prov = ComfyUIProvider()
    st = prov.preflight()
    click.echo(st.detail)
    if not st.ready:
        raise click.ClickException(st.detail)
    if folder:
        for item in prov.list_models(folder):
            click.echo(f"  {item}")
    else:
        for f in st.extra.get("model_folders", []):
            click.echo(f"  {f}")


@main.command()
@click.argument("service", type=click.Choice(["flow", "chatgpt", "gemini", "notebooklm", "muse"]))
@click.option("--account", default="default", help="Account profile label.")
@click.pass_context
def login(ctx: click.Context, service: str, account: str) -> None:
    """Open interactive headed browser login for one isolated service profile."""
    root: Path = ctx.obj["workspace"]
    if service == "flow":
        gflow = default_gflow_exe(root)
        cmd = [gflow, "auth", "login", "--browser", "chrome"]
        if account != "default":
            cmd.extend(["--profile", account])
        flow_env = {
            **os.environ,
            "GFLOW_CLI_TELEMETRY": "0",
            "GFLOW_CLI_UPDATE_CHECK": "0",
            "DO_NOT_TRACK": "1",
        }
        subprocess.run(cmd, check=True, env=flow_env)
    elif service == "notebooklm":
        nlm = default_nlm_exe(root)
        subprocess.run([nlm, "login"], check=True)
    elif service == "chatgpt":
        from .providers.chatgpt_web import ChatGPTWebProvider

        with StateStore(root / "state.sqlite") as state:
            prov = ChatGPTWebProvider(
                profile_path=profile_dir(root / "profiles", "chatgpt_web", account),
                profile_root=root / "profiles",
                account=account,
                state_store=state,
                work_dir=root / "outputs" / "chatgpt_web",
            )
            prov.login_interactive()
    elif service == "gemini":
        from .providers.gemini_web import GeminiWebProvider

        prov = GeminiWebProvider(
            profile_path=profile_dir(root / "profiles", "gemini_web", account),
            profile_root=root / "profiles",
            account=account,
            work_dir=root / "outputs" / "gemini_web",
        )
        prov.login_interactive()
    elif service == "muse":
        from .providers.muse_web import MuseWebProvider

        prov = MuseWebProvider(
            profile_path=profile_dir(root / "profiles", "muse_web", account),
            profile_root=root / "profiles",
            account=account,
            work_dir=root / "outputs" / "muse_web",
        )
        prov.login_interactive()


@main.command()
@click.argument("clips", nargs=-1, required=True, type=click.Path(exists=True, path_type=Path))
@click.option("--out", "out_file", required=True, type=click.Path(path_type=Path))
@click.option("--voiceover", type=click.Path(exists=True, path_type=Path), default=None)
@click.option("--music", type=click.Path(exists=True, path_type=Path), default=None)
@click.option("--music-volume", default=0.18, type=float)
def assemble(
    clips: tuple[Path, ...],
    out_file: Path,
    voiceover: Path | None,
    music: Path | None,
    music_volume: float,
) -> None:
    """Normalize and assemble clips + audio into one MP4 using FFmpeg."""
    out = assemble_video(
        list(clips),
        out_file,
        voiceover_path=voiceover,
        music_path=music,
        music_volume=music_volume,
    )
    click.echo(f"Assembled MP4: {out}")


@main.group()
def breaker() -> None:
    """Manage safety circuit breakers."""


@breaker.command("reset")
@click.argument("backend")
@click.pass_context
def breaker_reset(ctx: click.Context, backend: str) -> None:
    """Manually re-enable a tripped circuit breaker."""
    root: Path = ctx.obj["workspace"]
    with StateStore(root / "state.sqlite") as state:
        changed = state.reset_circuit_breaker(backend)
    if not changed:
        console.print(f"[yellow]No circuit breaker row updated for '{backend}'.[/yellow]")
    else:
        click.echo(f"Reset circuit breaker for '{backend}'.")


@main.command()
@click.option("--host", default="127.0.0.1")
@click.option("--port", default=8765, type=int)
@click.pass_context
def studio(ctx: click.Context, host: str, port: int) -> None:
    """Launch the VideoFactory local FastAPI dashboard."""
    root: Path = ctx.obj["workspace"]
    app = create_app(root)
    console.print(f"VideoFactory Studio running at http://{host}:{port} (X-VF-Token={app.state.token})")
    uvicorn.run(app, host=host, port=port)


@main.command("flow-image")
@click.option("--prompt", required=True, type=str, help="Image generation prompt.")
@click.option("--model", default="flow:nano2", type=str, help="Flow image model (flow:nano3, flow:nano2, flow:nano2-lite, flow:nano-pro).")
@click.option("--aspect", default="16:9", type=str, help="Aspect ratio (16:9, 9:16, 1:1, 4:3, 3:4).")
@click.option("--ref", "refs", multiple=True, type=str, help="Reference image path (repeatable).")
@click.option("--out-file", default=None, type=str, help="Optional destination path to copy the generated image.")
@click.option("--character-profile", is_flag=True, default=False, help="Generate a 4-panel character turnaround reference sheet.")
@click.option("--allow-fallback", is_flag=True, default=False, help="Allow fallback to other image backends if Flow fails.")
@click.option("--allow-model-fallback", is_flag=True, default=False, help="On Flow per-model daily quota, auto-switch to another active 0-credit Flow image pool (e.g. flow:nano3 <-> flow:nano2).")
@click.option("--seed", default=0, type=int, help="Cache variation seed (0 shares default SHA-256 cache).")
@click.option("--project", default=None, type=str, help="Existing Flow project ID to reuse (avoids creating a new scratch project; defaults to VF_FLOW_PROJECT).")
@click.option("--account", default="default", type=str, help="Flow account profile name.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Emit machine-readable JSON to stdout.")
@click.pass_context
def flow_image(
    ctx: click.Context,
    prompt: str,
    model: str,
    aspect: str,
    refs: tuple[str, ...],
    out_file: str | None,
    character_profile: bool,
    allow_fallback: bool,
    allow_model_fallback: bool,
    seed: int,
    project: str | None,
    account: str,
    as_json: bool,
) -> None:
    """Generate a 0-credit image or character sheet via Google Flow."""
    import json as _json

    from .flow_image import run_flow_image

    root: Path = ctx.obj["workspace"]
    payload = run_flow_image(
        root,
        prompt=prompt,
        model=model,
        aspect=aspect,
        reference_images=list(refs) if refs else None,
        out_file=out_file,
        character_profile=character_profile,
        allow_fallback=allow_fallback,
        allow_model_fallback=allow_model_fallback,
        account=account,
        seed=seed,
        project=project,
    )
    if as_json:
        click.echo(_json.dumps(payload, indent=2))
    else:
        target = payload.get("out_file") or (payload["files"][0] if payload["files"] else "")
        fb = f" (fallback from {payload['fallback_from']})" if payload.get("fallback_from") else ""
        click.echo(f"Flow image ({payload['model']}{fb}, {payload['aspect']}, 0 credits): {target}")


@main.command("muse-image")
@click.option("--prompt", required=True, type=str, help="Image generation prompt.")
@click.option("--aspect", default="16:9", type=str, help="Aspect ratio (16:9, 9:16, 1:1, 4:3, 3:4).")
@click.option("--ref", "refs", multiple=True, type=str, help="Reference image path (repeatable, max 10).")
@click.option("--out-file", default=None, type=str, help="Optional destination path to copy the generated image.")
@click.option("--character-profile", is_flag=True, default=False, help="Generate a 4-panel character turnaround reference sheet.")
@click.option("--allow-fallback", is_flag=True, default=False, help="Allow fallback to other image backends if Muse fails.")
@click.option("--seed", default=0, type=int, help="Cache variation seed (0 shares default SHA-256 cache).")
@click.option("--account", default="default", type=str, help="Muse Web account profile name.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Emit machine-readable JSON to stdout.")
@click.pass_context
def muse_image(
    ctx: click.Context,
    prompt: str,
    aspect: str,
    refs: tuple[str, ...],
    out_file: str | None,
    character_profile: bool,
    allow_fallback: bool,
    seed: int,
    account: str,
    as_json: bool,
) -> None:
    """Generate a 0-credit image or character sheet via Meta Muse Web (muse.ai)."""
    import json as _json

    from .muse_image import run_muse_image

    root: Path = ctx.obj["workspace"]
    payload = run_muse_image(
        root,
        prompt=prompt,
        aspect=aspect,
        reference_images=list(refs) if refs else None,
        out_file=out_file,
        character_profile=character_profile,
        allow_fallback=allow_fallback,
        account=account,
        seed=seed,
    )
    if as_json:
        click.echo(_json.dumps(payload, indent=2))
    else:
        target = payload.get("out_file") or (payload["files"][0] if payload["files"] else "")
        click.echo(f"Muse image ({payload['model']}, {payload['aspect']}, 0 credits): {target}")


@main.command("comfy-image")
@click.option("--prompt", required=True, type=str, help="Image generation prompt.")
@click.option("--model", default="comfyui:qwen-image-2.1", type=str, help="ComfyUI image model (default: comfyui:qwen-image-2.1).")
@click.option("--aspect", default="16:9", type=str, help="Aspect ratio (16:9, 9:16, 1:1, 4:3, 3:4).")
@click.option("--ref", "refs", multiple=True, type=str, help="Reference image path (repeatable, max 16).")
@click.option("--out-file", default=None, type=str, help="Optional destination path to copy the generated image.")
@click.option("--character-profile", is_flag=True, default=False, help="Generate a 4-panel character turnaround reference sheet.")
@click.option("--allow-fallback", is_flag=True, default=False, help="Allow fallback to other backends if ComfyUI fails.")
@click.option("--width", default=None, type=int, help="Optional output width override in pixels.")
@click.option("--height", default=None, type=int, help="Optional output height override in pixels.")
@click.option("--seed", default=0, type=int, help="Noise/cache seed (0 uses built-in default 424242).")
@click.option("--json", "as_json", is_flag=True, default=False, help="Emit machine-readable JSON to stdout.")
@click.pass_context
def comfy_image(
    ctx: click.Context,
    prompt: str,
    model: str,
    aspect: str,
    refs: tuple[str, ...],
    out_file: str | None,
    character_profile: bool,
    allow_fallback: bool,
    width: int | None,
    height: int | None,
    seed: int,
    as_json: bool,
) -> None:
    """Generate a 0-credit local image or character sheet via ComfyUI (Qwen-Image 2.1 Turbo)."""
    import json as _json

    from .comfy_image import run_comfy_image

    root: Path = ctx.obj["workspace"]
    payload = run_comfy_image(
        root,
        prompt=prompt,
        model=model,
        aspect=aspect,
        reference_images=list(refs) if refs else None,
        out_file=out_file,
        character_profile=character_profile,
        allow_fallback=allow_fallback,
        width=width,
        height=height,
        seed=seed,
    )
    if as_json:
        click.echo(_json.dumps(payload, indent=2))
    else:
        target = payload.get("out_file") or (payload["files"][0] if payload["files"] else "")
        click.echo(f"ComfyUI image ({payload['model']}, {payload['aspect']}, 0 credits): {target}")


@main.command()
@click.pass_context
def mcp(ctx: click.Context) -> None:
    """Run the unified VideoFactory stdio MCP server."""
    run_mcp(ctx.obj["workspace"])



@main.group("plugins", invoke_without_command=True)
@click.pass_context
def plugins_cmd(ctx: click.Context) -> None:
    """List third-party provider plugins (entry-point group `videofactory.providers`)."""
    if ctx.invoked_subcommand is not None:
        return
    from rich.markup import escape

    from .models import ModelRegistry
    from .plugins import (
        DISABLE_ENV,
        ENTRY_POINT_GROUP,
        discover_provider_plugins,
        plugins_disabled,
        register_plugin_models,
    )

    out = Console()
    if plugins_disabled():
        out.print(f"Provider plugins are disabled ({DISABLE_ENV} is set).")
        return
    found = register_plugin_models(ModelRegistry(), discover_provider_plugins())
    if not found.plugins and not found.problems:
        out.print(f"No provider plugins installed (entry-point group '{ENTRY_POINT_GROUP}').")
        return
    table = Table(title="VideoFactory Provider Plugins")
    table.add_column("Backend")
    table.add_column("Status")
    table.add_column("Models")
    table.add_column("Source")
    for name, plugin in sorted(found.plugins.items()):
        models = ", ".join(m.id for m in plugin.models) or "-"
        table.add_row(escape(name), "[green]loaded[/green]", escape(models), escape(plugin.source))
    for problem in found.problems:
        table.add_row(
            escape(problem.name), f"[red]skipped[/red]: {escape(problem.error)}", "-", escape(problem.source)
        )
    out.print(table)


DEMO_MANIFEST = "hello_offline.yaml"


@main.command()
@click.option("--plan-only", is_flag=True, help="Print the plan without rendering.")
@click.option(
    "--save-manifest",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Also save the demo manifest to this file, to edit and run with `vf run`.",
)
@click.pass_context
def demo(ctx: click.Context, plan_only: bool, save_manifest: Path | None) -> None:
    """Render the no-login offline demo MP4 (FFmpeg + Pillow only); works from any install."""
    from importlib.resources import as_file, files

    from .providers.local_media import find_ffmpeg_bin

    root: Path = ctx.obj["workspace"]
    out = Console()
    source = files("videofactory") / "examples" / DEMO_MANIFEST
    if save_manifest is not None:
        if save_manifest.exists():
            raise click.ClickException(f"{save_manifest} already exists; choose another --save-manifest path.")
        save_manifest.parent.mkdir(parents=True, exist_ok=True)
        save_manifest.write_bytes(source.read_bytes())
        out.print(f"Saved the demo manifest to {save_manifest}")
    with as_file(source) as manifest_path:
        manifest = load_manifest(manifest_path)
    if not plan_only:
        try:
            find_ffmpeg_bin("ffmpeg")
            find_ffmpeg_bin("ffprobe")
        except FileNotFoundError as exc:
            raise click.ClickException(f"{exc}. Install FFmpeg to render the demo.") from exc
    with StateStore(root / "state.sqlite") as state:
        orch = build_orchestrator(root, state)
        steps = orch.plan(manifest)
        if plan_only:
            for s in steps:
                status = "CACHED" if s.cached else "RUN"
                out.print(f"{s.name}: {s.model_id} ({s.backend}) {status}")
            return
        outputs = orch.run(manifest)
    final = outputs["final_cut"][0]
    out.print(f"[green]Rendered the offline demo:[/green] {final}")



@plugins_cmd.command("new")
@click.argument("name")
@click.option(
    "--dir", "parent", type=click.Path(file_okay=False, path_type=Path), default=Path("."), show_default=True,
    help="Folder to create the plugin package in.",
)
def plugins_new(name: str, parent: Path) -> None:
    """Create a starter plugin package for backend NAME (e.g. `my_api`), with offline tests."""
    from .plugin_scaffold import ScaffoldError, scaffold_plugin

    try:
        root = scaffold_plugin(name, parent)
    except ScaffoldError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Created {root}")
    click.echo(f'Next: fill in src/vf_{name}_plugin/__init__.py, then pip install -e "{root}[dev]" and vf plugins')


@main.command("schema")
@click.option("--out", "out_file", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Write to this file instead of printing.")
def schema_cmd(out_file: Path | None) -> None:
    """Print the manifest JSON Schema (step types, models and backends, plugins included).

    Point your editor at it for autocompletion, e.g. add
    `# yaml-language-server: $schema=manifest.schema.json` to the top of project.yaml.
    """
    from .manifest_schema import manifest_schema
    from .models import ModelRegistry
    from .plugins import discover_provider_plugins, register_plugin_models

    registry = ModelRegistry()
    register_plugin_models(registry, discover_provider_plugins())
    text = json.dumps(manifest_schema(registry), indent=2, ensure_ascii=False) + "\n"
    if out_file is None:
        click.echo(text, nl=False)
        return
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(text, encoding="utf-8", newline="\n")
    click.echo(f"Wrote {out_file}")


@main.command("validate")
@click.argument("manifests", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--json", "as_json", is_flag=True, help="Print one JSON result per manifest (for editors and bots).")
def validate_cmd(manifests: tuple[Path, ...], as_json: bool) -> None:
    """Check MANIFESTS (fields, step types, models, routing, dependencies) without running anything.

    Params that a built-in local step (video.subtitle, video.assemble, video.synthetic,
    image.synthetic) never reads are named too, with the closest known name, so a typo such as
    `rewarp` isn't ignored at run time. Param values of video.subtitle, video.synthetic and
    image.synthetic steps (types, ranges, modes, languages, colours) are checked the same way the
    step checks them.

    Reports every problem in each file and exits with status 1 if any file has one, so it can
    guard a CI job. Nothing is written to the workspace.
    """
    from .manifest_check import check_manifest
    from .models import ModelRegistry
    from .plugins import discover_provider_plugins, register_plugin_models

    registry = ModelRegistry()
    register_plugin_models(registry, discover_provider_plugins())
    failed = 0
    results = []
    for path in manifests:
        manifest, problems = check_manifest(path, registry)
        failed += bool(problems)
        if as_json:
            results.append(
                {
                    "path": str(path),
                    "ok": not problems,
                    "name": manifest.name if manifest else None,
                    "steps": len(manifest.steps) if manifest else None,
                    "problems": problems,
                }
            )
            continue
        for problem in problems:
            click.echo(f"{path}: {problem}")
        if not problems:
            click.echo(f"{path}: OK ({manifest.name}, {len(manifest.steps)} steps)")
    if as_json:
        click.echo(json.dumps(results, indent=2, ensure_ascii=False))
    if failed:
        raise SystemExit(1)

main.add_command(subtitle)
