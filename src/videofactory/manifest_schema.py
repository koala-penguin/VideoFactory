"""JSON Schema for project manifests, with the step types, models and backends VideoFactory knows."""

from __future__ import annotations

from typing import Any

from .manifest import ProjectManifest
from .models import ModelRegistry
from .plugins import BUILTIN_BACKENDS

SCHEMA_ID = "https://github.com/koala-penguin/VideoFactory/raw/main/docs/manifest.schema.json"


def manifest_schema(registry: ModelRegistry | None = None) -> dict[str, Any]:
    """Pydantic's schema for ``ProjectManifest`` plus enums for ``type``, ``model`` and ``backend``.

    Retiring models stay listed (they can still be pinned with ``allow_retiring``).
    """
    registry = registry or ModelRegistry()
    schema = ProjectManifest.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = SCHEMA_ID
    schema["title"] = "VideoFactory project manifest"
    step = schema["$defs"]["StepManifest"]["properties"]
    step["type"] = {"title": "Type", "type": "string", "enum": sorted(registry.task_types())}
    model_refs = sorted(set(registry.models) | set(registry.aliases))
    step["model"] = {
        "title": "Model",
        "anyOf": [{"type": "string", "enum": model_refs}, {"type": "null"}],
        "default": None,
    }
    backends = sorted({"auto"} | BUILTIN_BACKENDS | {m.backend for m in registry.models.values()})
    step["backend"] = {"title": "Backend", "type": "string", "enum": backends, "default": "auto"}
    return schema
