"""Lightweight local FastAPI Web UI and API for VideoFactory (`vf studio`)."""

from __future__ import annotations

import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .browser_guard import resolve_browser_executable
from .providers.comfyui import ComfyUIProvider
from .state import StateStore

DASHBOARD_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>VideoFactory Studio</title>
<style>
  body { font-family: system-ui, sans-serif; background: #0f1115; color: #e6e8ec; margin: 24px; }
  h1 { margin-top: 0; font-size: 1.5rem; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 16px; }
  .card { background: #181c24; border: 1px solid #2b3140; border-radius: 10px; padding: 16px; }
  pre { background: #101319; padding: 10px; border-radius: 6px; overflow: auto; font-size: 12px; }
</style>
</head>
<body>
  <h1>VideoFactory Frugal Studio</h1>
  <div class="grid">
    <div class="card"><h3>System &amp; Backends</h3><pre id="health">Loading...</pre></div>
    <div class="card"><h3>ComfyUI GPU &amp; Models</h3><pre id="comfy">Loading...</pre></div>
    <div class="card"><h3>Budget Ledger</h3><pre id="budget">Loading...</pre></div>
    <div class="card"><h3>Circuit Breakers</h3><pre id="breakers">Loading...</pre></div>
  </div>
  <div class="card" style="margin-top:16px"><h3>Pipeline Steps</h3><pre id="steps">Loading...</pre></div>
<script>
const VF_TOKEN = "__VF_TOKEN__";
let inFlight = false;
let activeController = null;
async function refresh() {
  if (inFlight) return;
  inFlight = true;
  if (activeController) activeController.abort();
  activeController = new AbortController();
  try {
    for (const [id, url] of [
      ['health', '/api/health'],
      ['comfy', '/api/comfy'],
      ['budget', '/api/budget'],
      ['breakers', '/api/breakers'],
      ['steps', '/api/state']
    ]) {
      try {
        const r = await fetch(url, {
          headers: { 'X-VF-Token': VF_TOKEN },
          signal: activeController.signal
        });
        document.getElementById(id).textContent = JSON.stringify(await r.json(), null, 2);
      } catch (e) {
        if (e.name !== 'AbortError') document.getElementById(id).textContent = String(e);
      }
    }
  } finally {
    inFlight = false;
  }
}
refresh();
setInterval(refresh, 5000);
</script>
</body>
</html>
"""


def create_app(workspace_root: Path, *, token: str | None = None) -> FastAPI:
    root = Path(workspace_root)
    studio_token = token or os.environ.get("VF_STUDIO_TOKEN") or secrets.token_urlsafe(24)
    state = StateStore(root / "state.sqlite")
    comfy = ComfyUIProvider()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            state.close()

    app = FastAPI(title="VideoFactory Studio", version="0.1.0", lifespan=lifespan)
    app.state.token = studio_token
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "localhost", "testserver"],
    )

    def _require_token(
        request: Request,
        x_vf_token: str | None = Header(default=None),
        token_q: str | None = Query(default=None, alias="token"),
    ) -> None:
        supplied = x_vf_token or token_q
        if not supplied or not secrets.compare_digest(supplied, request.app.state.token):
            raise HTTPException(status_code=401, detail="Missing or invalid X-VF-Token")

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return DASHBOARD_HTML_TEMPLATE.replace("__VF_TOKEN__", studio_token)

    @app.get("/api/health", dependencies=[Depends(_require_token)])
    def health() -> dict[str, Any]:
        exe, kind = resolve_browser_executable("chrome")
        return {
            "workspace": str(root),
            "browser_detected": kind,
            "browser_path": exe,
            "venvs": {
                "core": (root / ".venv").is_dir(),
                "notebooklm": (root / ".venv-nlm").is_dir(),
                "gemini_pro": (root / ".venv-gemini-pro").is_dir(),
            },
        }

    @app.get("/api/comfy", dependencies=[Depends(_require_token)])
    def comfy_status() -> dict[str, Any]:
        st = comfy.preflight()
        return {"ready": st.ready, "detail": st.detail, "extra": st.extra}

    @app.get("/api/state", dependencies=[Depends(_require_token)])
    def pipeline_state() -> list[dict[str, Any]]:
        return state.list_steps()

    @app.get("/api/budget", dependencies=[Depends(_require_token)])
    def budget() -> list[dict[str, Any]]:
        return state.list_budgets()

    @app.get("/api/breakers", dependencies=[Depends(_require_token)])
    def breakers() -> list[dict[str, Any]]:
        return state.list_circuit_breakers()

    @app.get("/api/assets", dependencies=[Depends(_require_token)])
    def assets() -> list[str]:
        sha_dir = root / "assets" / "sha256"
        if not sha_dir.is_dir():
            return []
        return [
            str(p)
            for p in sorted(sha_dir.rglob("*"))
            if p.is_file() and not p.name.endswith(".meta.json")
        ]

    return app
