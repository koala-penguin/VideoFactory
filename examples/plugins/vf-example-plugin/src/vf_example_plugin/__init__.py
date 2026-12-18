"""Minimal VideoFactory provider plugin: flat-colour PNG cards rendered locally with Pillow.

The work finishes inside ``submit()``, so ``poll()`` only reports it. A real provider would
start a remote job in ``submit()``, return its id in a ``RemoteRef``, and check on it in
``poll()``. See docs/PLUGINS.md in the VideoFactory repository.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from PIL import Image

from videofactory.providers.base import (
    AccountStatus,
    ErrorClass,
    JobStatus,
    ProviderError,
    RemoteRef,
    StepSpec,
)

BACKEND = "solid_card"
_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
_STEP_ID = re.compile(r"[^A-Za-z0-9_.-]+")


class SolidCardProvider:
    name = BACKEND

    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.out_dir = Path(ctx.work_dir)

    def preflight(self) -> AccountStatus:
        return AccountStatus(backend=self.name, ready=True, detail="local Pillow renderer, no account needed")

    def _path(self, step: StepSpec) -> Path:
        return self.out_dir / f"{_STEP_ID.sub('_', step.step_id)}.png"

    def submit(self, step: StepSpec) -> RemoteRef:
        color = str(step.params.get("color", "#000000"))
        width = step.params.get("width", 1280)
        height = step.params.get("height", 720)
        if not _COLOR.match(color):
            raise ProviderError(f"color must look like #RRGGBB, got {color!r}", error_class=ErrorClass.PRE_SUBMIT)
        if not all(isinstance(v, int) and not isinstance(v, bool) and 16 <= v <= 4096 for v in (width, height)):
            raise ProviderError("width and height must be whole numbers from 16 to 4096", error_class=ErrorClass.PRE_SUBMIT)
        path = self._path(step)
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (width, height), color).save(path)
        return RemoteRef(backend=self.name, ref_id=step.step_id, metadata={"path": str(path)})

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        # After a crash, reuse the card if it was already rendered; otherwise submit again.
        path = self._path(step)
        if path.is_file():
            return RemoteRef(backend=self.name, ref_id=step.step_id, metadata={"path": str(path)})
        return None

    def poll(self, ref: RemoteRef) -> JobStatus:
        if Path(ref.metadata.get("path", "")).is_file():
            return JobStatus(state="done")
        return JobStatus(state="failed", detail="rendered card is missing")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        dest_dir.mkdir(parents=True, exist_ok=True)
        src = Path(ref.metadata["path"])
        return [Path(shutil.copy2(src, dest_dir / src.name))]


def create_provider(ctx) -> SolidCardProvider:
    return SolidCardProvider(ctx)


# Models this plugin adds to VideoFactory's router (same keys as models.yaml).
create_provider.vf_models = {
    "solid_card:flat": {
        "task_types": ["image.generate"],
        "cost_tier": "TIER_0_LOCAL_FREE",
        "cost_class": "free",
        "cli_model": "solid-flat",
        "notes": "Example plugin: flat-colour PNG card rendered locally",
    },
}
