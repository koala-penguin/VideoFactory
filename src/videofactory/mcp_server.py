"""Unified VideoFactory stdio MCP server (`vf mcp`)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import __version__
from .background import list_background_runs, read_background_run, start_background_run
from .browser_guard import profile_dir
from .comfy_image import run_comfy_image
from .flow_image import run_flow_image
from .manifest import DailyBudgetConfig, ProjectManifest, StepManifest, load_manifest
from .muse_image import run_muse_image
from .orchestrator import Orchestrator
from .models import ModelRegistry
from .plugins import (
    PluginDiscovery,
    create_plugin_provider,
    discover_provider_plugins,
    plugin_context,
    register_plugin_models,
)
from .providers.base import Provider, ProviderError
from .providers.chatgpt_web import ChatGPTWebProvider
from .providers.comfyui import ComfyUIProvider
from .providers.flow import FlowProvider, default_gflow_exe
from .providers.gemini_web import GeminiWebProvider
from .providers.local_media import assemble_video
from .providers.muse_web import MuseWebProvider
from .providers.notebooklm import NotebookLMProvider
from .state import StateStore


def default_workspace_root() -> Path:
    raw = (os.environ.get("VF_WORKSPACE") or "").strip()
    return (Path(raw) if raw else Path.cwd()).resolve()


async def _run_tool(fn: Callable[[], str]) -> str:
    """Run a blocking tool body in a worker thread and surface errors cleanly via ToolError."""
    try:
        return await anyio.to_thread.run_sync(fn)
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError(f"{type(exc).__name__}: {exc}") from exc


def build_provider_factory(root: Path, state: StateStore, plugins: PluginDiscovery | None = None):
    profiles = root / "profiles"
    discovered: list[PluginDiscovery] = [plugins] if plugins is not None else []

    def _plugins() -> PluginDiscovery:
        if not discovered:
            discovered.append(discover_provider_plugins())
        return discovered[0]

    def _factory(backend: str, account: str) -> Provider:
        acct = account or "default"
        if backend == "comfyui":
            return ComfyUIProvider()
        if backend == "flow":
            return FlowProvider(
                gflow_exe=default_gflow_exe(root),
                work_dir=root / "outputs" / "flow",
            )
        if backend == "chatgpt_web":
            return ChatGPTWebProvider(
                profile_path=profile_dir(profiles, "chatgpt_web", acct),
                profile_root=profiles,
                account=acct,
                state_store=state,
                work_dir=root / "outputs" / "chatgpt_web",
            )
        if backend == "gemini_web":
            return GeminiWebProvider(
                profile_path=profile_dir(profiles, "gemini_web", acct),
                profile_root=profiles,
                account=acct,
                work_dir=root / "outputs" / "gemini_web",
            )
        if backend == "muse_web":
            return MuseWebProvider(
                profile_path=profile_dir(profiles, "muse_web", acct),
                profile_root=profiles,
                account=acct,
                work_dir=root / "outputs" / "muse_web",
            )
        if backend == "notebooklm":
            return NotebookLMProvider(
                work_dir=root / "outputs" / "notebooklm",
                workspace_root=root,
            )
        plugin = _plugins().plugins.get(backend)
        if plugin is not None:
            return create_plugin_provider(plugin, plugin_context(root, backend, acct))
        raise KeyError(f"Unknown backend '{backend}'")

    return _factory


def build_orchestrator(root: Path, state: StateStore) -> Orchestrator:
    registry = ModelRegistry()
    plugins = register_plugin_models(registry, discover_provider_plugins())
    # One discovery for everything: plugins dropped above (e.g. clashing models) can't be built
    # later for another account either.
    factory = build_provider_factory(root, state, plugins)
    providers = {
        name: factory(name, "default")
        for name in ("comfyui", "flow", "chatgpt_web", "gemini_web", "muse_web", "notebooklm")
    }
    for name in sorted(plugins.plugins):
        try:
            providers[name] = factory(name, "default")
        except ProviderError:
            continue  # reported by `vf plugins`; a broken plugin must not break the built-ins
    return Orchestrator(
        workspace_root=root,
        state_store=state,
        providers=providers,
        provider_factory=factory,
        registry=registry,
        jitter_range=(2.0, 5.0),
    )


def create_mcp_server(workspace_root: Path | None = None) -> MCPServer:
    root = workspace_root or default_workspace_root()
    server = MCPServer("videofactory", version=__version__)

    @server.tool()
    async def vf_doctor() -> str:
        """Check local ComfyUI, browser binaries, isolated venvs, Flow image usage, and circuit breakers."""

        def _sync() -> str:
            with StateStore(root / "state.sqlite") as state:
                orch = build_orchestrator(root, state)
                statuses = {}
                for name, prov in orch.providers.items():
                    st = prov.preflight()
                    statuses[name] = {"ready": st.ready, "detail": st.detail, "credits": st.credits}
                flow_prov = orch.providers.get("flow")
                try:
                    flow_usage = flow_prov.image_usage() if hasattr(flow_prov, "image_usage") else {"windows": []}
                except Exception:
                    flow_usage = {"windows": []}
                return json.dumps(
                    {
                        "workspace": str(root),
                        "providers": statuses,
                        "flow_image_usage": flow_usage,
                        "circuit_breakers": state.list_circuit_breakers(),
                    },
                    indent=2,
                )

        return await _run_tool(_sync)

    @server.tool()
    async def vf_comfy_status() -> str:
        """Read-only check of local ComfyUI GPU/VRAM and available model folders."""

        def _sync() -> str:
            st = ComfyUIProvider().preflight()
            return json.dumps({"ready": st.ready, "detail": st.detail, "extra": st.extra}, indent=2)

        return await _run_tool(_sync)

    @server.tool()
    async def vf_plan(manifest_path: str) -> str:
        """Validate a project.yaml manifest, check retiring models, and show execution plan."""

        def _sync() -> str:
            with StateStore(root / "state.sqlite") as state:
                orch = build_orchestrator(root, state)
                manifest = load_manifest(Path(manifest_path))
                planned = orch.plan(manifest)
                return json.dumps(
                    [
                        {
                            "name": p.name,
                            "step_id": p.step_id,
                            "backend": p.backend,
                            "model_id": p.model_id,
                            "cost_tier": p.cost_tier,
                            "cost_class": p.cost_class,
                            "cached": p.cached,
                            "provisional": p.provisional,
                            "fallback_models": p.fallback_models,
                            "dependencies": p.dependencies,
                        }
                        for p in planned
                    ],
                    indent=2,
                )

        return await _run_tool(_sync)

    @server.tool()
    async def vf_run(manifest_path: str) -> str:
        """Execute a project.yaml pipeline with write-ahead intent and budget protection."""

        def _sync() -> str:
            with StateStore(root / "state.sqlite") as state:
                orch = build_orchestrator(root, state)
                manifest = load_manifest(Path(manifest_path))
                outputs = orch.run(manifest)
                return json.dumps({k: [str(p) for p in v] for k, v in outputs.items()}, indent=2)

        return await _run_tool(_sync)

    @server.tool()
    async def vf_run_start(manifest_path: str, allow_credits: bool = False) -> str:
        """Start a project.yaml pipeline in the background and return its run_id right away.

        Use this for long renders and follow them with vf_run_status; the run goes on when this MCP
        client closes. If a step can spend credits, the run is refused and the steps are named: ask
        the user, and pass allow_credits=True only after they agree to spend credits on this run.
        """

        def _sync() -> str:
            with StateStore(root / "state.sqlite") as state:
                orch = build_orchestrator(root, state)
                return json.dumps(
                    start_background_run(orch, Path(manifest_path), allow_credits=allow_credits), indent=2
                )

        return await _run_tool(_sync)

    @server.tool()
    async def vf_run_status(run_id: str | None = None) -> str:
        """Progress of a vf_run_start run: state, finished/total steps, current step, error, output files.

        Without run_id, lists the 10 newest background runs.
        """

        def _sync() -> str:
            with StateStore(root / "state.sqlite") as state:
                if run_id is None:
                    return json.dumps({"runs": list_background_runs(root, state)}, indent=2)
                return json.dumps(read_background_run(root, state, run_id), indent=2)

        return await _run_tool(_sync)

    @server.tool()
    async def vf_status(project: str | None = None) -> str:
        """Inspect persisted pipeline step states, daily budget usage, and Flow 24h image pool usage."""

        def _sync() -> str:
            with StateStore(root / "state.sqlite") as state:
                try:
                    flow_usage = FlowProvider(
                        gflow_exe=default_gflow_exe(root),
                        work_dir=root / "outputs" / "flow",
                    ).image_usage()
                except Exception:
                    flow_usage = {"windows": []}
                return json.dumps(
                    {
                        "steps": state.list_steps(project),
                        "budgets": state.list_budgets(),
                        "flow_image_usage": flow_usage,
                        "circuit_breakers": state.list_circuit_breakers(),
                    },
                    indent=2,
                )

        return await _run_tool(_sync)

    @server.tool()
    async def vf_chatgpt_image(
        prompt: str,
        temporary: bool = False,
        reference_image: str | None = None,
        account: str = "default",
    ) -> str:
        """Generate an image via ChatGPT Web in strict CHAT-only mode through Orchestrator."""

        def _sync() -> str:
            with StateStore(root / "state.sqlite") as state:
                orch = build_orchestrator(root, state)
                inputs: dict[str, Any] = {"image": reference_image} if reference_image else {}
                daily_attempts = int(os.environ.get("VF_MCP_DAILY_ATTEMPTS", "30"))
                manifest = ProjectManifest(
                    name="mcp_chatgpt_image",
                    account=account,
                    daily_budgets={
                        "chatgpt_web": DailyBudgetConfig(max_attempts=daily_attempts, max_credits=0.0)
                    },
                    steps=[
                        StepManifest(
                            name="chatgpt_image",
                            type="image.generate",
                            backend="chatgpt_web",
                            model="chatgpt_web:image",
                            prompt=prompt,
                            inputs=inputs,
                            params={"temporary": temporary},
                        )
                    ],
                )
                outputs = orch.run(manifest)
                return json.dumps(
                    {"files": [str(p) for p in outputs.get("chatgpt_image", [])]},
                    indent=2,
                )

        return await _run_tool(_sync)

    @server.tool()
    async def vf_gemini_web(
        prompt: str,
        tool: str = "image",
        reference_image: str | None = None,
        account: str = "default",
    ) -> str:
        """Generate image, video, or music on gemini.google.com/app through Orchestrator."""

        def _sync() -> str:
            with StateStore(root / "state.sqlite") as state:
                orch = build_orchestrator(root, state)
                stype = (
                    "video.generate"
                    if tool == "video"
                    else "audio.music"
                    if tool == "music"
                    else "image.generate"
                )
                model_id = f"gemini_web:{tool}" if tool in ("image", "video", "music") else "gemini_web:image"
                inputs: dict[str, Any] = {"image": reference_image} if reference_image else {}
                daily_attempts = int(os.environ.get("VF_MCP_DAILY_ATTEMPTS", "30"))
                daily_credits = float(os.environ.get("VF_MCP_DAILY_CREDITS", "50.0"))
                manifest = ProjectManifest(
                    name="mcp_gemini_web",
                    account=account,
                    daily_budgets={
                        "gemini_web": DailyBudgetConfig(
                            max_attempts=daily_attempts, max_credits=daily_credits
                        )
                    },
                    steps=[
                        StepManifest(
                            name=f"gemini_{tool}",
                            type=stype,
                            backend="gemini_web",
                            model=model_id,
                            prompt=prompt,
                            inputs=inputs,
                            params={"tool": tool},
                            cost_class="metered" if tool == "video" else "free",
                        )
                    ],
                )
                outputs = orch.run(manifest)
                return json.dumps(
                    {"files": [str(p) for p in outputs.get(f"gemini_{tool}", [])]},
                    indent=2,
                )

        return await _run_tool(_sync)

    @server.tool()
    async def vf_flow_image(
        prompt: str,
        model: str = "flow:nano2",
        aspect: str = "16:9",
        reference_images: list[str] | None = None,
        out_file: str | None = None,
        character_profile: bool = False,
        allow_fallback: bool = False,
        allow_model_fallback: bool = False,
        account: str = "default",
        seed: int = 0,
        project: str | None = None,
    ) -> str:
        """Generate an image via Google Flow (0 credits, separate from Gemini app quota) through Orchestrator.

        Supports text-to-image and multi-reference image-to-image (up to 14 refs on flow:nano3,
        up to 10 refs on flow:nano2 / flow:nano-pro, up to 3 on flow:nano2-lite).
        Set allow_model_fallback=True to auto-switch across Flow's separate 0-credit daily
        image pools (e.g. flow:nano3 <-> flow:nano2) when the requested model hits its daily limit.
        """

        def _sync() -> str:
            payload = run_flow_image(
                root,
                prompt=prompt,
                model=model,
                aspect=aspect,
                reference_images=reference_images,
                out_file=out_file,
                character_profile=character_profile,
                allow_fallback=allow_fallback,
                allow_model_fallback=allow_model_fallback,
                account=account,
                seed=seed,
                project=project,
                orchestrator_builder=build_orchestrator,
            )
            return json.dumps(payload, indent=2)

        return await _run_tool(_sync)

    @server.tool()
    async def vf_muse_image(
        prompt: str,
        aspect: str = "16:9",
        reference_images: list[str] | None = None,
        out_file: str | None = None,
        character_profile: bool = False,
        allow_fallback: bool = False,
        account: str = "default",
        seed: int = 0,
    ) -> str:
        """Generate an image via Meta Muse Web (muse.ai, 0 credits) through Orchestrator.

        Supports text-to-image, multi-reference image composition (up to 10 refs), and
        4-panel character turnaround reference sheets, with cross-process pacing & cooldown
        rate-limit protection.
        """

        def _sync() -> str:
            payload = run_muse_image(
                root,
                prompt=prompt,
                aspect=aspect,
                reference_images=reference_images,
                out_file=out_file,
                character_profile=character_profile,
                allow_fallback=allow_fallback,
                account=account,
                seed=seed,
                orchestrator_builder=build_orchestrator,
            )
            return json.dumps(payload, indent=2)

        return await _run_tool(_sync)

    @server.tool()
    async def vf_comfy_image(
        prompt: str,
        model: str = "comfyui:qwen-image-2.1",
        aspect: str = "16:9",
        reference_images: list[str] | None = None,
        out_file: str | None = None,
        character_profile: bool = False,
        allow_fallback: bool = False,
        width: int | None = None,
        height: int | None = None,
        seed: int = 0,
    ) -> str:
        """Generate a 0-credit local ComfyUI image or 4-panel character sheet (Qwen-Image 2.1 Turbo).

        Uses local GPU heavily (2752x1536 default on 16:9, up to 16 refs); avoid running concurrently
        with Blender baking or other GPU workloads.
        """

        def _sync() -> str:
            payload = run_comfy_image(
                root,
                prompt=prompt,
                model=model,
                aspect=aspect,
                reference_images=reference_images,
                out_file=out_file,
                character_profile=character_profile,
                allow_fallback=allow_fallback,
                width=width,
                height=height,
                seed=seed,
                orchestrator_builder=build_orchestrator,
            )
            return json.dumps(payload, indent=2)

        return await _run_tool(_sync)

    @server.tool()
    async def vf_assemble(
        clips: list[str],
        out_file: str,
        voiceover: str | None = None,
        music: str | None = None,
        music_volume: float = 0.18,
    ) -> str:
        """Normalize and stitch heterogeneous clips + optional audio tracks via FFmpeg."""

        def _sync() -> str:
            out = assemble_video(
                [Path(c) for c in clips],
                Path(out_file),
                voiceover_path=Path(voiceover) if voiceover else None,
                music_path=Path(music) if music else None,
                music_volume=music_volume,
            )
            return json.dumps({"file": str(out)}, indent=2)

        return await _run_tool(_sync)

    @server.tool()
    async def vf_circuit_breaker_status() -> str:
        """List persistent circuit-breaker flags for web backends."""

        def _sync() -> str:
            with StateStore(root / "state.sqlite") as state:
                return json.dumps(state.list_circuit_breakers(), indent=2)

        return await _run_tool(_sync)

    return server


def run_mcp(workspace_root: Path | None = None) -> None:
    srv = create_mcp_server(workspace_root)
    srv.run(transport="stdio")
