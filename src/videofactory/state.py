"""SQLite WAL state store, credit budget ledger, circuit breakers, and atomic asset store."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any


class StepState(str, Enum):
    PENDING = "PENDING"
    READY = "READY"
    SUBMIT_INTENT = "SUBMIT_INTENT"
    SUBMITTED = "SUBMITTED"
    RUNNING = "RUNNING"
    DOWNLOADING = "DOWNLOADING"
    VERIFYING = "VERIFYING"
    DONE = "DONE"
    RETRYABLE = "RETRYABLE"
    QUOTA_BLOCKED = "QUOTA_BLOCKED"
    POLICY_BLOCKED = "POLICY_BLOCKED"
    UNKNOWN_SUBMIT = "UNKNOWN_SUBMIT"
    NEEDS_HUMAN = "NEEDS_HUMAN"
    FAILED = "FAILED"


class RunState(str, Enum):
    """State of one background run (`vf_run_start`)."""

    STARTING = "STARTING"
    RUNNING = "RUNNING"
    DONE = "DONE"
    FAILED = "FAILED"


ACTIVE_RUN_STATES: tuple[str, ...] = (RunState.STARTING.value, RunState.RUNNING.value)


INFLIGHT_STATES: frozenset[str] = frozenset(
    {
        StepState.SUBMIT_INTENT.value,
        StepState.SUBMITTED.value,
        StepState.RUNNING.value,
        StepState.DOWNLOADING.value,
        StepState.VERIFYING.value,
    }
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def utc_today_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def compute_step_id(
    *,
    step_type: str,
    backend: str,
    model_id: str,
    params: dict[str, Any],
    prompt_normalized: str,
    input_asset_hashes: list[str] | dict[str, Any],
    provider_schema_version: str = "1",
) -> str:
    """Compute a deterministic 16-hex-char content-addressed step ID."""
    if not input_asset_hashes:
        normalized_inputs: list[Any] | dict[str, Any] = []
    elif isinstance(input_asset_hashes, dict):
        # Preserve dict keys and list order inside values.
        normalized_inputs = input_asset_hashes
    elif all(isinstance(x, str) for x in input_asset_hashes):
        normalized_inputs = sorted(input_asset_hashes)
    else:
        normalized_inputs = list(input_asset_hashes)

    payload = {
        "type": step_type,
        "backend": backend,
        "model_id": model_id,
        "params": params,
        "prompt_normalized": " ".join(prompt_normalized.split()),
        "input_asset_hashes": normalized_inputs,
        "provider_schema_version": provider_schema_version,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class StateStore:
    """Thread-safe SQLite WAL persistence for orchestrator state, budgets, and circuit breakers."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def __enter__(self) -> StateStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA busy_timeout=10000;")
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=FULL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS steps (
                    step_id TEXT PRIMARY KEY,
                    project TEXT NOT NULL,
                    name TEXT NOT NULL,
                    step_type TEXT NOT NULL,
                    backend TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    nonce TEXT,
                    remote_ref TEXT,
                    output_paths_json TEXT NOT NULL DEFAULT '[]',
                    asset_hashes_json TEXT NOT NULL DEFAULT '[]',
                    paid_attempts INTEGER NOT NULL DEFAULT 0,
                    cost_class TEXT NOT NULL DEFAULT 'free',
                    error_json TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS budget_ledger (
                    backend TEXT NOT NULL,
                    account TEXT NOT NULL,
                    date_utc TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    credits_spent REAL NOT NULL DEFAULT 0.0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (backend, account, date_utc)
                );

                CREATE TABLE IF NOT EXISTS circuit_breakers (
                    backend TEXT PRIMARY KEY,
                    disabled INTEGER NOT NULL DEFAULT 0,
                    reason TEXT,
                    tripped_at TEXT
                );

                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    project TEXT NOT NULL,
                    manifest_path TEXT NOT NULL,
                    manifest_sha256 TEXT,
                    allow_credits INTEGER NOT NULL DEFAULT 0,
                    pid INTEGER,
                    state TEXT NOT NULL,
                    total_steps INTEGER NOT NULL,
                    current_step TEXT,
                    outputs_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT
                );
                """
            )
            run_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(runs)").fetchall()}
            if "manifest_sha256" not in run_cols:
                self._conn.execute("ALTER TABLE runs ADD COLUMN manifest_sha256 TEXT")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def get_step(self, step_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM steps WHERE step_id = ?", (step_id,)
            ).fetchone()
            return self._row_to_step(row) if row else None

    def list_steps(self, project: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if project:
                rows = self._conn.execute(
                    "SELECT * FROM steps WHERE project = ? ORDER BY updated_at ASC", (project,)
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM steps ORDER BY updated_at ASC").fetchall()
            return [self._row_to_step(r) for r in rows]

    @staticmethod
    def _row_to_step(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["output_paths"] = json.loads(d.pop("output_paths_json", "[]"))
        d["asset_hashes"] = json.loads(d.pop("asset_hashes_json", "[]"))
        d["error"] = json.loads(d.pop("error_json")) if d.get("error_json") else None
        return d

    def upsert_step(
        self,
        *,
        step_id: str,
        project: str,
        name: str,
        step_type: str,
        backend: str,
        model_id: str,
        cost_class: str,
        state: StepState = StepState.PENDING,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO steps (
                    step_id, project, name, step_type, backend, model_id,
                    state, cost_class, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    step_id,
                    project,
                    name,
                    step_type,
                    backend,
                    model_id,
                    state.value,
                    cost_class,
                    now,
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM steps WHERE step_id = ?", (step_id,)
            ).fetchone()
            assert row is not None
            return self._row_to_step(row)

    def transition_state(
        self,
        step_id: str,
        state: StepState,
        *,
        remote_ref: str | None = None,
        clear_remote_ref: bool = False,
        nonce: str | None = None,
        output_paths: list[str] | None = None,
        asset_hashes: list[str] | None = None,
        error: dict[str, Any] | None = None,
        increment_paid_attempts: bool = False,
    ) -> None:
        now = utc_now_iso()
        with self._lock:
            row = self._conn.execute(
                "SELECT paid_attempts, remote_ref, nonce, output_paths_json, asset_hashes_json, error_json "
                "FROM steps WHERE step_id = ?",
                (step_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown step_id '{step_id}'")
            paid_attempts = int(row["paid_attempts"]) + (1 if increment_paid_attempts else 0)
            if clear_remote_ref:
                new_ref = None
            elif remote_ref is not None:
                new_ref = remote_ref
            else:
                new_ref = row["remote_ref"]
            new_nonce = nonce if nonce is not None else row["nonce"]
            new_out = (
                json.dumps(output_paths)
                if output_paths is not None
                else row["output_paths_json"]
            )
            new_hashes = (
                json.dumps(asset_hashes)
                if asset_hashes is not None
                else row["asset_hashes_json"]
            )
            new_err = (
                json.dumps(error)
                if error is not None
                else (None if state in (StepState.DONE, StepState.PENDING) else row["error_json"])
            )
            self._conn.execute(
                """
                UPDATE steps
                SET state = ?, nonce = ?, remote_ref = ?, output_paths_json = ?,
                    asset_hashes_json = ?, paid_attempts = ?, error_json = ?, updated_at = ?
                WHERE step_id = ?
                """,
                (
                    state.value,
                    new_nonce,
                    new_ref,
                    new_out,
                    new_hashes,
                    paid_attempts,
                    new_err,
                    now,
                    step_id,
                ),
            )
            self._conn.commit()

    def decrement_paid_attempts(self, step_id: str) -> None:
        """Roll back a pre-submit paid_attempts increment when zero remote submission occurred."""
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                "UPDATE steps SET paid_attempts = MAX(0, paid_attempts - 1), updated_at = ? WHERE step_id = ?",
                (now, step_id),
            )
            self._conn.commit()

    def reset_step(self, step_id: str, *, reset_paid_attempts: bool = False) -> bool:
        """Reset a blocked/failed step back to PENDING so the user can re-run it intentionally."""
        now = utc_now_iso()
        with self._lock:
            if reset_paid_attempts:
                cur = self._conn.execute(
                    "UPDATE steps SET state = ?, remote_ref = NULL, error_json = NULL, "
                    "paid_attempts = 0, updated_at = ? WHERE step_id = ?",
                    (StepState.PENDING.value, now, step_id),
                )
            else:
                cur = self._conn.execute(
                    "UPDATE steps SET state = ?, remote_ref = NULL, error_json = NULL, "
                    "updated_at = ? WHERE step_id = ?",
                    (StepState.PENDING.value, now, step_id),
                )
            self._conn.commit()
            return cur.rowcount > 0

    def record_submit_intent(self, step_id: str, *, metered: bool) -> str:
        """Write-ahead SUBMIT_INTENT before invoking a provider."""
        nonce = uuid.uuid4().hex[:12]
        self.transition_state(
            step_id,
            StepState.SUBMIT_INTENT,
            clear_remote_ref=True,
            nonce=nonce,
            increment_paid_attempts=metered,
        )
        return nonce

    def recover_inflight_to_unknown(self, project: str | None = None) -> list[str]:
        """On startup/resume, move any unfinished in-flight steps to UNKNOWN_SUBMIT."""
        recovered: list[str] = []
        for step in self.list_steps(project):
            if step["state"] in INFLIGHT_STATES:
                self.transition_state(step["step_id"], StepState.UNKNOWN_SUBMIT)
                recovered.append(step["step_id"])
        return recovered

    # --- Background Runs ---
    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["allow_credits"] = bool(d["allow_credits"])
        d["outputs"] = json.loads(d.pop("outputs_json"))
        return d

    def create_run(
        self,
        *,
        project: str,
        manifest_path: str,
        total_steps: int,
        allow_credits: bool = False,
        manifest_sha256: str | None = None,
    ) -> str:
        run_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._conn.execute(
                "INSERT INTO runs (run_id, project, manifest_path, manifest_sha256, allow_credits, state, total_steps, started_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    project,
                    manifest_path,
                    manifest_sha256,
                    int(allow_credits),
                    RunState.STARTING.value,
                    total_steps,
                    utc_now_iso(),
                ),
            )
            self._conn.commit()
        return run_id

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            return self._row_to_run(row) if row else None

    def list_runs(self, limit: int = 10) -> list[dict[str, Any]]:
        """Newest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM runs ORDER BY started_at DESC, rowid DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def update_run(
        self,
        run_id: str,
        *,
        state: RunState | None = None,
        pid: int | None = None,
        current_step: str | None = None,
        outputs: dict[str, list[str]] | None = None,
        error: str | None = None,
    ) -> bool:
        """Update a run that is still active; False when it already finished (or doesn't exist).

        Omitted fields keep their value, except that a run that ends DONE has no current step.
        """
        finished = state is not None and state.value not in ACTIVE_RUN_STATES
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE runs
                SET state = COALESCE(?, state), pid = COALESCE(?, pid),
                    current_step = CASE WHEN ? THEN NULL ELSE COALESCE(?, current_step) END,
                    outputs_json = COALESCE(?, outputs_json), error = COALESCE(?, error),
                    finished_at = COALESCE(?, finished_at)
                WHERE run_id = ? AND state IN (?, ?)
                """,
                (
                    state.value if state else None,
                    pid,
                    state == RunState.DONE,
                    current_step,
                    json.dumps(outputs) if outputs is not None else None,
                    error,
                    utc_now_iso() if finished else None,
                    run_id,
                    *ACTIVE_RUN_STATES,
                ),
            )
            self._conn.commit()
            return cur.rowcount > 0

    # --- Budget Ledger ---
    def get_budget_usage(
        self, backend: str, account: str, date_utc: str | None = None
    ) -> tuple[int, float]:
        day = date_utc or utc_today_str()
        with self._lock:
            row = self._conn.execute(
                "SELECT attempts, credits_spent FROM budget_ledger "
                "WHERE backend = ? AND account = ? AND date_utc = ?",
                (backend, account, day),
            ).fetchone()
            if row is None:
                return (0, 0.0)
            return (int(row["attempts"]), float(row["credits_spent"]))

    def check_budget(
        self,
        backend: str,
        account: str,
        *,
        max_attempts: int | None = None,
        max_credits: float | None = None,
        estimated_credits: float = 0.0,
        metered: bool = False,
        date_utc: str | None = None,
    ) -> tuple[bool, str]:
        attempts, credits = self.get_budget_usage(backend, account, date_utc=date_utc)
        if max_attempts is not None and attempts >= max_attempts:
            return (False, f"Daily attempt cap reached ({attempts}/{max_attempts}) for {backend}/{account}")
        if max_credits is not None and (
            (estimated_credits > 0.0 and credits + estimated_credits > max_credits)
            or (metered and max_credits > 0.0 and credits >= max_credits)
        ):
            return (
                False,
                f"Daily credit cap would be exceeded ({credits:.1f} + {estimated_credits:.1f} > {max_credits:.1f}) for {backend}/{account}",
            )
        return (True, "ok")

    def reserve_budget(
        self,
        backend: str,
        account: str,
        *,
        max_attempts: int | None = None,
        max_credits: float | None = None,
        estimated_credits: float = 0.0,
        metered: bool = False,
        date_utc: str | None = None,
    ) -> tuple[bool, str]:
        """Atomically check and reserve budget inside a single BEGIN IMMEDIATE transaction."""
        day = date_utc or utc_today_str()
        now = utc_now_iso()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                row = self._conn.execute(
                    "SELECT attempts, credits_spent FROM budget_ledger "
                    "WHERE backend = ? AND account = ? AND date_utc = ?",
                    (backend, account, day),
                ).fetchone()
                attempts = int(row["attempts"]) if row else 0
                credits = float(row["credits_spent"]) if row else 0.0
                if max_attempts is not None and attempts >= max_attempts:
                    self._conn.rollback()
                    return (False, f"Daily attempt cap reached ({attempts}/{max_attempts}) for {backend}/{account}")
                if max_credits is not None and (
                    (estimated_credits > 0.0 and credits + estimated_credits > max_credits)
                    or (metered and max_credits > 0.0 and credits >= max_credits)
                ):
                    self._conn.rollback()
                    return (
                        False,
                        f"Daily credit cap would be exceeded ({credits:.1f} + {estimated_credits:.1f} > {max_credits:.1f}) for {backend}/{account}",
                    )
                self._conn.execute(
                    """
                    INSERT INTO budget_ledger (backend, account, date_utc, attempts, credits_spent, updated_at)
                    VALUES (?, ?, ?, 1, ?, ?)
                    ON CONFLICT(backend, account, date_utc) DO UPDATE SET
                        attempts = attempts + 1,
                        credits_spent = credits_spent + excluded.credits_spent,
                        updated_at = excluded.updated_at
                    """,
                    (backend, account, day, estimated_credits, now),
                )
                self._conn.commit()
                return (True, "ok")
            except BaseException:
                self._conn.rollback()
                raise

    def record_spend(
        self,
        backend: str,
        account: str,
        *,
        attempts_delta: int = 1,
        credits_delta: float = 0.0,
        date_utc: str | None = None,
    ) -> None:
        day = date_utc or utc_today_str()
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO budget_ledger (backend, account, date_utc, attempts, credits_spent, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(backend, account, date_utc) DO UPDATE SET
                    attempts = attempts + excluded.attempts,
                    credits_spent = credits_spent + excluded.credits_spent,
                    updated_at = excluded.updated_at
                """,
                (backend, account, day, attempts_delta, credits_delta, now),
            )
            self._conn.commit()

    def refund_spend(
        self,
        backend: str,
        account: str,
        *,
        attempts_delta: int = 1,
        credits_delta: float = 0.0,
        date_utc: str | None = None,
    ) -> None:
        """Roll back ledger spend on confirmed PRE_SUBMIT (charged='no') failure."""
        day = date_utc or utc_today_str()
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE budget_ledger
                SET attempts = MAX(0, attempts - ?),
                    credits_spent = MAX(0.0, credits_spent - ?),
                    updated_at = ?
                WHERE backend = ? AND account = ? AND date_utc = ?
                """,
                (attempts_delta, credits_delta, now, backend, account, day),
            )
            self._conn.commit()

    def list_budgets(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM budget_ledger ORDER BY date_utc DESC, backend ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Circuit Breakers ---
    def trip_circuit_breaker(self, backend: str, reason: str) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO circuit_breakers (backend, disabled, reason, tripped_at)
                VALUES (?, 1, ?, ?)
                ON CONFLICT(backend) DO UPDATE SET
                    disabled = 1,
                    reason = excluded.reason,
                    tripped_at = excluded.tripped_at
                """,
                (backend, reason, now),
            )
            self._conn.commit()

    def is_circuit_broken(self, backend: str) -> tuple[bool, str | None]:
        with self._lock:
            row = self._conn.execute(
                "SELECT disabled, reason FROM circuit_breakers WHERE backend = ?", (backend,)
            ).fetchone()
            if row and int(row["disabled"]) == 1:
                return (True, row["reason"])
            return (False, None)

    def reset_circuit_breaker(self, backend: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE circuit_breakers SET disabled = 0, reason = NULL, tripped_at = NULL WHERE backend = ?",
                (backend,),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def list_circuit_breakers(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM circuit_breakers ORDER BY backend ASC").fetchall()
            return [dict(r) for r in rows]


class AssetStore:
    """Content-addressed atomic file store under assets/sha256/<prefix>/<hash><ext>."""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = Path(root_dir)
        self.sha_dir = self.root_dir / "sha256"
        self.sha_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def sha256_file(path: Path) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    def ingest_file(
        self,
        src_path: Path,
        *,
        step_id: str,
        backend: str,
        remote_ref: str | None = None,
    ) -> tuple[Path, str]:
        src = Path(src_path)
        if not src.is_file():
            raise FileNotFoundError(f"Asset source does not exist: {src}")
        digest = self.sha256_file(src)
        ext = src.suffix.lower() or ".bin"
        dest_dir = self.sha_dir / digest[:2]
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{digest}{ext}"
        if not dest.exists():
            tmp = dest_dir / f".{digest}.{uuid.uuid4().hex[:8]}.tmp"
            try:
                with open(src, "rb") as rfh, open(tmp, "wb") as wfh:
                    shutil.copyfileobj(rfh, wfh)
                    wfh.flush()
                    os.fsync(wfh.fileno())
                if not dest.exists():
                    os.replace(tmp, dest)
                else:
                    tmp.unlink(missing_ok=True)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise

        meta_path = dest.with_suffix(dest.suffix + ".meta.json")
        meta = {
            "sha256": digest,
            "step_id": step_id,
            "backend": backend,
            "remote_ref": remote_ref,
            "original_name": src.name,
            "stored_at": utc_now_iso(),
        }
        tmp_meta = dest_dir / f".{digest}.{uuid.uuid4().hex[:8]}.meta.tmp"
        try:
            tmp_meta.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            os.replace(tmp_meta, meta_path)
        except BaseException:
            tmp_meta.unlink(missing_ok=True)
            raise
        return dest, digest
