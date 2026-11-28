"""Shared provider protocol, job types, and error classifications."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Protocol


class ErrorClass(str, Enum):
    PRE_SUBMIT = "pre_submit"
    POST_SUBMIT = "post_submit"
    QUOTA = "quota"
    POLICY = "policy"
    GUARDRAIL = "guardrail"
    FATAL = "fatal"


class ProviderError(RuntimeError):
    """Structured provider failure carrying credit-safety error classification."""

    def __init__(
        self,
        message: str,
        *,
        error_class: ErrorClass = ErrorClass.FATAL,
        charged: str = "no",
        remote_ref: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error_class = error_class
        self.charged = charged  # "no" | "yes" | "maybe"
        self.remote_ref = remote_ref


@dataclass
class StepSpec:
    step_id: str
    name: str
    step_type: str
    backend: str
    model_id: str
    prompt: str = ""
    inputs: dict[str, Any] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    cost_class: str = "free"
    account: str = "default"
    allow_retiring: bool = False


@dataclass
class RemoteRef:
    backend: str
    ref_id: str
    url: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def serialize(self) -> str:
        import json

        return json.dumps(
            {
                "backend": self.backend,
                "ref_id": self.ref_id,
                "url": self.url,
                "metadata": self.metadata,
            },
            sort_keys=True,
        )

    @classmethod
    def deserialize(cls, raw: str) -> RemoteRef:
        import json

        data = json.loads(raw)
        return cls(
            backend=data["backend"],
            ref_id=data["ref_id"],
            url=data.get("url"),
            metadata=data.get("metadata", {}),
        )


@dataclass
class AccountStatus:
    backend: str
    ready: bool
    detail: str
    credits: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class JobStatus:
    state: str  # "running" | "done" | "failed"
    detail: str = ""
    outputs: list[dict[str, Any]] = field(default_factory=list)


class Provider(Protocol):
    name: str

    def preflight(self) -> AccountStatus: ...

    def submit(self, step: StepSpec) -> RemoteRef: ...

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None: ...

    def poll(self, ref: RemoteRef) -> JobStatus: ...

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]: ...
