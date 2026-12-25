"""Durable render scheduling and subprocess lifecycle management.

The service is deliberately independent of FastAPI.  Both HTTP handlers and
agent tools can enqueue the same persisted job, inspect it after a restart,
and share a single process-group cancellation policy.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import signal
import sqlite3
import sys
import tempfile
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

JobStatus = Literal[
    "queued", "running", "cancelling", "cancelled", "succeeded", "failed", "orphaned",
]
_TERMINAL = frozenset({"cancelled", "succeeded", "failed", "orphaned"})

_log = logging.getLogger(__name__)
_FILE_CAPTURE = os.name == "nt"


@contextmanager
def _project_lease(project_path: Path):
    """Use a separate SQLite write lock to coordinate MCP/UI processes."""
    path = project_path / ".open_edit" / "render_lease.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=0)
    try:
        yield con
    finally:
        con.rollback()
        con.close()


def _try_lease(con: sqlite3.Connection) -> bool:
    try:
        con.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return False
        raise
    return True


@asynccontextmanager
async def _render_lease(project_path: Path):
    with _project_lease(project_path) as con:
        while not _try_lease(con):
            await asyncio.sleep(0.05)
        yield


@dataclass(frozen=True)
class RenderJob:
    job_id: str
    project_id: str
    mode: str
    status: JobStatus
    created_at: float
    updated_at: float
    output_path: str | None = None
    error: str | None = None
    result: dict | None = None
    qc_report: dict | None = None
    graph_revision: int | None = None
    edit_graph_hash: str | None = None
    params: dict | None = None


class RenderEnqueueError(ValueError):
    """Raised when a render cannot be accepted (invalid/stale graph)."""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS render_jobs (
    job_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('proxy', 'final', 'overlay', 'preview-chunks', 'graphics')),
    status TEXT NOT NULL CHECK (status IN
      ('queued', 'running', 'cancelling', 'cancelled', 'succeeded', 'failed', 'orphaned')),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    output_path TEXT,
    error TEXT,
    result_json TEXT,
    qc_report TEXT,
    graph_revision INTEGER,
    edit_graph_hash TEXT,
    params_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_render_jobs_project_created
    ON render_jobs(project_id, created_at DESC);
"""


class RenderJobService:
    """Persist render jobs under each project and execute them centrally.

    A RenderJobService instance may schedule multiple projects, but only one
    render is active per project.  The global semaphore bounds the remaining
    cross-project concurrency.  Running processes themselves remain in memory
    because a PID cannot safely survive a server restart; recovery marks those
    durable records as ``orphaned``.
    """

    def __init__(self, *, max_concurrency: int | None = None, timeout_s: float | None = None,
                 cancel_grace_s: float = 5.0) -> None:
        configured = max_concurrency or int(os.environ.get("OPEN_EDIT_RENDER_CONCURRENCY", "1"))
        self._semaphore = asyncio.Semaphore(max(1, configured))
        # Final 1080p + overlay burn for ~30 min timelines needs far more than
        # 30 minutes wall clock; align with serve RENDER_TIMEOUT_S (4h).
        if timeout_s is None:
            env_t = os.environ.get("OPEN_EDIT_RENDER_TIMEOUT_S")
            timeout_s = float(env_t) if env_t and env_t.strip() else 14400.0
        self.timeout_s = float(timeout_s)
        self.cancel_grace_s = cancel_grace_s
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._project_locks: dict[str, asyncio.Lock] = {}
        self._processes: dict[str, asyncio.subprocess.Process] = {}

    @staticmethod
    def db_path(project_path: Path) -> Path:
        return project_path / ".open_edit" / "render_jobs.db"

    def _connect(self, project_path: Path) -> sqlite3.Connection:
        path = self.db_path(project_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path)
        con.execute("PRAGMA journal_mode=WAL")
        self._ensure_schema(con)
        return con

    @staticmethod
    def _ensure_schema(con: sqlite3.Connection) -> None:
        con.executescript(_SCHEMA)
        cols = {row[1] for row in con.execute("PRAGMA table_info(render_jobs)")}
        if "graph_revision" not in cols:
            con.execute("ALTER TABLE render_jobs ADD COLUMN graph_revision INTEGER")
        if "edit_graph_hash" not in cols:
            con.execute("ALTER TABLE render_jobs ADD COLUMN edit_graph_hash TEXT")
        if "qc_report" not in cols:
            con.execute("ALTER TABLE render_jobs ADD COLUMN qc_report TEXT")
        if "params_json" not in cols:
            con.execute("ALTER TABLE render_jobs ADD COLUMN params_json TEXT")
        # Older installs rejected overlay and/or preview-chunks in the CHECK
        # constraint. Rebuild once while preserving the current row columns.
        create_sql = con.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='render_jobs'"
        ).fetchone()
        create_sql_text = str(create_sql[0]).lower() if create_sql and create_sql[0] else ""
        if create_sql_text and (
            "overlay" not in create_sql_text
            or "preview-chunks" not in create_sql_text
            or "graphics" not in create_sql_text
        ):
            con.execute("DROP INDEX IF EXISTS idx_render_jobs_project_created")
            con.execute("ALTER TABLE render_jobs RENAME TO render_jobs_legacy")
            con.executescript(_SCHEMA)
            legacy_cols = {row[1] for row in con.execute("PRAGMA table_info(render_jobs_legacy)")}
            current_cols = [
                "job_id", "project_id", "mode", "status", "created_at", "updated_at",
                "output_path", "error", "result_json", "qc_report",
                "graph_revision", "edit_graph_hash", "params_json",
            ]
            copied_cols = [column for column in current_cols if column in legacy_cols]
            columns_sql = ", ".join(copied_cols)
            con.execute(
                f"INSERT INTO render_jobs ({columns_sql}) "
                f"SELECT {columns_sql} FROM render_jobs_legacy"
            )
            con.execute("DROP TABLE render_jobs_legacy")

    @staticmethod
    def _row(row: sqlite3.Row) -> RenderJob:
        keys = set(row.keys())
        return RenderJob(
            job_id=row["job_id"], project_id=row["project_id"], mode=row["mode"],
            status=row["status"], created_at=row["created_at"], updated_at=row["updated_at"],
            output_path=row["output_path"], error=row["error"],
            result=json.loads(row["result_json"]) if row["result_json"] else None,
            qc_report=json.loads(row["qc_report"]) if "qc_report" in keys and row["qc_report"] else None,
            graph_revision=row["graph_revision"] if "graph_revision" in keys else None,
            edit_graph_hash=row["edit_graph_hash"] if "edit_graph_hash" in keys else None,
            params=json.loads(row["params_json"]) if "params_json" in keys and row["params_json"] else None,
        )

    def recover(self, project_path: Path) -> int:
        """Mark jobs interrupted by a prior service process as orphaned."""
        now = time.time()
        with _project_lease(project_path) as lease:
            if not _try_lease(lease):
                return 0  # Another process still owns this project's worker.
            with self._connect(project_path) as con:
                cur = con.execute(
                    "UPDATE render_jobs SET status='orphaned', error=?, updated_at=? "
                    "WHERE status IN ('queued', 'running', 'cancelling')",
                    ("render service restarted before completion", now),
                )
        self._cleanup_terminal_exports(project_path)
        return cur.rowcount

    def _cleanup_terminal_exports(self, project_path: Path) -> None:
        from open_edit.kernel.export_service import _discard_export_snapshot

        try:
            for job in self.list_jobs(project_path):
                if job.status in _TERMINAL and isinstance(job.params, dict):
                    payload = job.params.get("export")
                    if isinstance(payload, dict):
                        _discard_export_snapshot(project_path, payload, output_path=job.output_path)
        except (OSError, sqlite3.Error, ValueError) as error:
            _log.warning("Could not inspect terminal export staging: %s", error)

    def get(self, project_path: Path, job_id: str) -> RenderJob | None:
        with self._connect(project_path) as con:
            con.row_factory = sqlite3.Row
            row = con.execute("SELECT * FROM render_jobs WHERE job_id=?", (job_id,)).fetchone()
        return self._row(row) if row else None

    def list_jobs(self, project_path: Path) -> list[RenderJob]:
        with self._connect(project_path) as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT * FROM render_jobs ORDER BY created_at DESC"
            ).fetchall()
        return [self._row(row) for row in rows]

    def latest_succeeded(self, project_path: Path, mode: str) -> RenderJob | None:
        """Read one last-good preview without loading the whole durable history."""
        with self._connect(project_path) as con:
            con.row_factory = sqlite3.Row
            row = con.execute('SELECT * FROM render_jobs WHERE mode=? AND status=\'succeeded\' '
                              'ORDER BY updated_at DESC LIMIT 1', (mode,)).fetchone()
        return self._row(row) if row else None

    def _update(self, project_path: Path, job_id: str, status: JobStatus, *,
                output_path: str | None = None, error: str | None = None,
                result: dict | None = None, qc_report: dict | None = None) -> bool:
        # Transition history only from a state that can still reach it. A late
        # Cancel must not erase an already published output or its QC report.
        allowed = {
            "running": ("queued", "running"),
            "cancelling": ("queued", "running", "cancelling"),
            "cancelled": ("queued", "running", "cancelling"),
            "succeeded": ("running",),
            "failed": ("queued", "running"),
        }[status]
        fields = ",".join("?" for _ in allowed)
        with self._connect(project_path) as con:
            updated = con.execute(
                "UPDATE render_jobs SET status=?, updated_at=?, output_path=?, error=?, "
                f"result_json=?, qc_report=? WHERE job_id=? AND status IN ({fields})",
                (status, time.time(), output_path, error,
                 json.dumps(result, sort_keys=True) if result is not None else None,
                 json.dumps(qc_report, sort_keys=True) if qc_report is not None else None,
                 job_id, *allowed),
            )
            return updated.rowcount == 1

    @staticmethod
    def _graph_fingerprint(project_path: Path) -> tuple[int, str, str]:
        """Return (revision, hash, timeline_status) for the current edit graph."""
        db = project_path / ".open_edit" / "edit_graph.db"
        if not db.exists():
            # Fresh / uninitialized graph: allow renders; hash is empty.
            return 0, hashlib.sha256(b"[]").hexdigest(), "valid"
        from open_edit.storage.edit_graph import EditGraphStore

        store = EditGraphStore(db)
        revision, ops = store.read_snapshot()
        # Must match serve/projects.py — otherwise the UI never auto-loads the
        # proxy that was just rendered for this graph.
        from open_edit.ir.hash import compute_edit_graph_hash

        digest = compute_edit_graph_hash(ops)
        timeline_status = "valid"
        try:
            from open_edit.ir.derive import derive_timeline
            from open_edit.ir.types import Project as IRProject
            from open_edit.storage.assets import list_assets_from_disk

            assets = {a.asset_hash: a for a in list_assets_from_disk(project_path)}
            derive_timeline(IRProject(
                project_id=store.project_id,
                name=project_path.name,
                workdir=project_path,
                assets=assets,
                edit_graph=ops,
            ))
        except Exception:
            timeline_status = "invalid"
        return revision, digest, timeline_status

    def enqueue(
        self,
        project_id: str,
        project_path: Path,
        mode: str,
        *,
        expected_revision: int | None = None,
        allow_invalid_timeline: bool = False,
        encoder_backend: str | None = None,
        params: dict | None = None,
    ) -> RenderJob:
        if mode not in ("proxy", "final", "overlay", "preview-chunks", "graphics"):
            raise ValueError(
                "mode must be 'proxy', 'final', 'overlay', 'preview-chunks', or 'graphics'"
            )
        revision, graph_hash, timeline_status = self._graph_fingerprint(project_path)
        if timeline_status == "invalid" and not allow_invalid_timeline:
            raise RenderEnqueueError(
                "timeline_status=invalid; refuse render until the edit graph derives cleanly"
            )
        if expected_revision is not None and expected_revision != revision:
            raise RenderEnqueueError(
                f"stale graph revision: expected {expected_revision}, current {revision}"
            )
        now = time.time()
        params = dict(params or {})
        if mode == 'graphics':
            from open_edit.integrations.diffusion.graphics import validate_params

            params = validate_params(params)
            if expected_revision is None:
                raise RenderEnqueueError('Graphics preview requires expected_revision')
        if encoder_backend in ("gpu", "cpu"):
            # Persist the requested backend so resumed jobs retain it.
            params["encoder_backend"] = encoder_backend
        params = params or None
        # Coalesce: if a queued/running job already covers this graph+mode, reuse it.
        # If the in-memory worker task was lost (process restart / other process
        # wrote the row), re-attach a runner so the job does not sit forever.
        existing: RenderJob | None = None
        params_json = json.dumps(params, sort_keys=True) if params is not None else None
        with self._connect(project_path) as con:
            con.execute("BEGIN IMMEDIATE")
            query = (
                "SELECT job_id, status, created_at, updated_at, graph_revision, "
                "edit_graph_hash, params_json "
                "FROM render_jobs WHERE project_id = ? AND mode = ? "
                "AND edit_graph_hash = ? AND status IN ('queued', 'running') "
            )
            query_params: list[object] = [project_id, mode, graph_hash]
            query += "AND params_json IS ? "
            query_params.append(params_json)
            query += "ORDER BY created_at DESC LIMIT 1"
            row = con.execute(query, query_params).fetchone()
            created_here = row is None
            if row is not None:
                existing_params = json.loads(row[6]) if row[6] else None
                existing = RenderJob(
                    row[0], project_id, mode, row[1], row[2], row[3],
                    graph_revision=row[4], edit_graph_hash=row[5], params=existing_params,
                )
            else:
                existing = None
                job = RenderJob(
                    uuid.uuid4().hex, project_id, mode, "queued", now, now,
                    graph_revision=revision, edit_graph_hash=graph_hash,
                    params=params,
                )
                con.execute(
                    "INSERT INTO render_jobs (job_id, project_id, mode, status, created_at, updated_at, "
                    "graph_revision, edit_graph_hash, params_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        job.job_id, job.project_id, job.mode, job.status, job.created_at,
                        job.updated_at, job.graph_revision, job.edit_graph_hash,
                        json.dumps(params, sort_keys=True) if params is not None else None,
                    ),
                )
                existing = job

        job = existing
        assert job is not None
        task = self._tasks.get(job.job_id)
        if task is None or task.done():
            self._tasks[job.job_id] = asyncio.create_task(self._run(project_path, job.job_id))
            def finished(task: asyncio.Task, jid: str = job.job_id) -> None:
                if task.cancelled() and created_here:
                    current = self.get(project_path, jid)
                    if current is not None and current.status == "queued":
                        self._update(project_path, jid, "cancelled", error="cancelled")
                self._cleanup_terminal_exports(project_path)
                if self._tasks.get(jid) is task:
                    self._tasks.pop(jid, None)
            self._tasks[job.job_id].add_done_callback(finished)
        return job

    async def wait(self, project_path: Path, job_id: str) -> RenderJob:
        task = self._tasks.get(job_id)
        if task is not None:
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                # The job task was cancelled via ``cancel()``; the durable row
                # is (or is about to be) terminal. Distinguish that from the
                # *caller's own* cancellation: if the job is not in a cancel
                # state, re-raise so the caller's cancellation propagates.
                job = self.get(project_path, job_id)
                if job is None or job.status not in ("cancelling", "cancelled"):
                    raise
                # Give ``_run`` a bounded moment to finish its CancelledError
                # handler so the row reaches the terminal ``cancelled`` status.
                with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError):
                    await asyncio.wait_for(task, timeout=self.cancel_grace_s)
        job = self.get(project_path, job_id)
        if job is None:
            raise LookupError(f"render job not found: {job_id}")
        return job

    async def cancel(self, project_path: Path, job_id: str) -> RenderJob | None:
        job = self.get(project_path, job_id)
        if job is None or job.status in _TERMINAL:
            return job
        if not self._update(project_path, job_id, "cancelling"):
            return self.get(project_path, job_id)
        proc = self._processes.get(job_id)
        if proc is not None:
            await self._terminate_process_group(proc)
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._update(project_path, job_id, "cancelled", error="cancelled by user")
        self._cleanup_terminal_exports(project_path)
        return self.get(project_path, job_id)

    async def _terminate_process_group(self, proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGTERM)
            else:
                # Windows has no POSIX process groups; terminate the whole tree.
                killer = await asyncio.create_subprocess_exec(
                    'taskkill', '/PID', str(proc.pid), '/T', '/F',
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(killer.wait(), timeout=max(1.0, self.cancel_grace_s))
            await asyncio.wait_for(proc.wait(), timeout=self.cancel_grace_s)
            return
        except (TimeoutError, ProcessLookupError):
            pass
        try:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except ProcessLookupError:
            return
        await asyncio.wait_for(proc.wait(), timeout=max(1.0, self.cancel_grace_s))

    async def _run(self, project_path: Path, job_id: str) -> None:
        initial = self.get(project_path, job_id)
        if initial is None:
            return
        lock = self._project_locks.setdefault(str(project_path.resolve()), asyncio.Lock())
        owns_lease = False
        try:
            async with lock, _render_lease(project_path), self._semaphore:
                current = self.get(project_path, job_id)
                if current is None or current.status not in ("queued", "running"):
                    return
                owns_lease = True
                if not self._update(project_path, job_id, "running"):
                    return
                result = await self._launch(project_path, job_id, initial.mode)
                current = self.get(project_path, job_id)
                if current is not None and current.status in ("cancelling", "cancelled"):
                    raise asyncio.CancelledError
                if initial.mode not in ("preview-chunks", "graphics") and not (initial.params or {}).get('export'):
                    result = await self._attach_qc(result, project_path)
                self._update(
                    project_path, job_id, "succeeded",
                    output_path=result["output_path"], result=result,
                    qc_report=result.get("qc_report"),
                )
        except asyncio.CancelledError:
            job = self.get(project_path, job_id)
            if owns_lease and job is not None and job.status not in _TERMINAL:
                self._update(project_path, job_id, "cancelled", error="cancelled")
            raise
        except Exception as exc:
            self._update(project_path, job_id, "failed", error=str(exc))
        finally:
            self._processes.pop(job_id, None)
            self._cleanup_terminal_exports(project_path)

    async def shutdown(self) -> None:
        """Cancel owned workers before their event loop closes."""
        loop = asyncio.get_running_loop()
        tasks = [task for task in self._tasks.values() if task.get_loop() is loop]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _attach_qc(self, result: dict, project_path: Path) -> dict:
        """Run the deterministic QC gate on a finished render and attach the
        report to the job result. QC findings are diagnostic: they never
        flip the job status (the render itself succeeded).
        """
        from collections.abc import Mapping

        from open_edit.qc.policy import resolve_qc_policy
        from open_edit.render.diagnostics import (
            LEGACY_STAGE_ALIASES,
            StageRecorder,
        )

        out = dict(result)
        raw_diagnostics = out.get("diagnostics")
        diagnostics = (
            dict(raw_diagnostics)
            if isinstance(raw_diagnostics, Mapping) else {}
        )
        recorder = StageRecorder()
        raw_stages = diagnostics.get("stages", {})
        if isinstance(raw_stages, Mapping):
            for name, entry in raw_stages.items():
                if not isinstance(entry, Mapping) or name == "qc":
                    continue
                status = entry.get("status", "completed")
                fields = {
                    key: value
                    for key, value in entry.items()
                    if key not in {"elapsed_sec", "status"}
                }
                recorder.record(
                    name,
                    entry.get("elapsed_sec", 0.0),
                    status=status,
                    **fields,
                )

        cache_hit_value = out.get("cache_hit")
        if isinstance(cache_hit_value, bool):
            cache_hit = cache_hit_value
        else:
            cache_hit = False
            cache_info = diagnostics.get("cache")
            if isinstance(cache_info, Mapping):
                cache_hit = bool(cache_info.get("hit"))
            if not cache_hit and isinstance(raw_stages, Mapping):
                cache_stage = raw_stages.get("render_cache_lookup")
                if isinstance(cache_stage, Mapping):
                    cache_hit = bool(cache_stage.get("hit"))

        policy = resolve_qc_policy(
            out.get("mode"),
            cache_hit=cache_hit,
        )
        out["qc_policy"] = policy.mode
        diagnostics["qc_policy"] = policy.mode
        qc_t0 = time.monotonic()
        output_path = result.get("output_path")
        if not isinstance(output_path, str) or not output_path:
            out["qc_report"] = {
                "passed": False,
                "policy": policy.mode,
                "complete": False,
                "elapsed_sec": 0.0,
                "reason": "missing_output_path",
                "checks": [{
                    "name": "qc_gate",
                    "passed": False,
                    "detail": "missing output path",
                }],
            }
            diagnostics["qc_report"] = out["qc_report"]
            recorder.record(
                "qc",
                time.monotonic() - qc_t0,
                status="failed",
                error="missing_output_path",
                policy=policy.mode,
                complete=False,
                reason="missing_output_path",
            )
            diagnostics["stages"] = recorder.stages
            diagnostics["legacy_stage_aliases"] = dict(LEGACY_STAGE_ALIASES)
            out["diagnostics"] = diagnostics
            return out

        from open_edit.qc.gate import run_qc_gate

        try:
            target = result.get("duration_sec") or result.get("duration_s")
            qc = await asyncio.to_thread(
                run_qc_gate,
                output_path,
                project_path / "thumbs",
                target_duration_s=float(target) if target is not None else None,
                mode=out.get("mode"),
                source_baseline=diagnostics.get("source_baseline"),
                policy=policy,
            )
            if policy.mode == "skip":
                reason = "deliverable_cache_hit" if cache_hit else "policy_never"
                qc.reason = reason
                for check in qc.checks:
                    check.detail = f"skipped by policy=skip; {reason}"
            out["qc_report"] = qc.model_dump(mode="json")
            diagnostics["qc_report"] = out["qc_report"]
            recorder.record(
                "qc",
                time.monotonic() - qc_t0,
                status="skipped" if policy.mode == "skip" else "completed",
                passed=bool(out["qc_report"].get("passed")),
                policy=policy.mode,
                complete=bool(out["qc_report"].get("complete", False)),
                reason=out["qc_report"].get("reason", ""),
            )
        except Exception as exc:
            out["qc_report"] = {
                "passed": False,
                "policy": policy.mode,
                "complete": False,
                "reason": f"qc gate failed: {exc}",
                "checks": [
                    {"name": "qc_gate", "passed": False, "detail": f"qc gate failed: {exc}"},
                ],
            }
            diagnostics["qc_report"] = out["qc_report"]
            recorder.record(
                "qc",
                time.monotonic() - qc_t0,
                status="failed",
                error=str(exc),
                policy=policy.mode,
                complete=False,
                reason=f"qc gate failed: {exc}",
            )
        diagnostics["stages"] = recorder.stages
        diagnostics["legacy_stage_aliases"] = dict(LEGACY_STAGE_ALIASES)
        for alias, canonical in LEGACY_STAGE_ALIASES.items():
            if canonical in diagnostics["stages"]:
                diagnostics["stages"][alias] = dict(diagnostics["stages"][canonical])
        out["diagnostics"] = diagnostics
        return out

    async def _launch(self, project_path: Path, job_id: str, mode: str) -> dict:
        """Run an isolated render worker and consume its JSON result."""
        job = self.get(project_path, job_id)
        params = (job.params if job is not None else None) or {}
        if mode=='final' and params.get('export'):
            command=[sys.executable,'-I','-m','open_edit.kernel.export_worker','--project',str(project_path),'--job-id',job_id]
        elif mode == 'graphics':
            command = [sys.executable, '-I', '-m', 'open_edit.integrations.diffusion.render_job',
                       '--project', str(project_path), '--job-id', job_id]
        elif mode == "overlay":
            command = [
                sys.executable, "-I", "-m", "open_edit.kernel.render_overlay",
                "--project", str(project_path),
            ]
        elif mode == "preview-chunks":
            command = [
                sys.executable, "-I", "-m", "open_edit.cli", "preview-chunks",
                "--job-id", job_id, "--json",
            ]
        else:
            command = [
                sys.executable, "-I", "-m", "open_edit.cli", "render",
                "--mode", mode, "--json",
            ]
        if mode not in ("overlay", "preview-chunks", "graphics") and not params.get('export'):
            for key, flag in (("profile", "--profile"), ("quality", "--quality"),
                              ("crf", "--crf"), ("vb", "--vb"), ("preset", "--preset"),
                              ("scale", "--scale"), ("codec", "--codec"),
                              ("frame_rate_num", "--fps-num"), ("frame_rate_den", "--fps-den")):
                value = params.get(key)
                if value is not None:
                    command += [flag, str(value)]
            if params.get("force_remotion"):
                command.append("--force-remotion")
            remotion_uids = params.get("remotion_uids") or ()
            if isinstance(remotion_uids, str):
                remotion_uids = (remotion_uids,)
            for composition_uid in remotion_uids:
                command += ["--remotion-uid", str(composition_uid)]
            encoder = params.get("encoder_backend") or os.environ.get(
                "OPEN_EDIT_RENDER_BACKEND", "gpu"
            )
            if encoder in ("gpu", "cpu"):
                command += ["--encoder", encoder]
        with contextlib.ExitStack() as captures:
            kwargs: dict = {
                "cwd": str(project_path), "stdout": asyncio.subprocess.PIPE,
                "stdin": asyncio.subprocess.DEVNULL,
                "stderr": asyncio.subprocess.PIPE, "limit": 16 * 1024 * 1024,
            }
            if _FILE_CAPTURE:
                stdout_file = captures.enter_context(tempfile.TemporaryFile())
                stderr_file = captures.enter_context(tempfile.TemporaryFile())
                kwargs.update(stdout=stdout_file, stderr=stderr_file)
            if os.name == "posix":
                kwargs["start_new_session"] = True
            # Shield process creation so cancellation cannot abandon a child
            # between spawn and registration (a shutdown race in asyncio).
            spawn = asyncio.create_task(asyncio.create_subprocess_exec(*command, **kwargs))
            try:
                proc = await asyncio.shield(spawn)
            except asyncio.CancelledError:
                with contextlib.suppress(OSError):
                    proc = await spawn
                    cleanup = asyncio.create_task(proc.communicate())
                    try:
                        await self._terminate_process_group(proc)
                        await asyncio.wait_for(cleanup, timeout=max(1.0, self.cancel_grace_s))
                    finally:
                        cleanup.cancel()
                        await asyncio.gather(cleanup, return_exceptions=True)
                raise
            self._processes[job_id] = proc
            async def collect_output():
                if not _FILE_CAPTURE:
                    return await proc.communicate()
                # Windows descendants can retain pipe handles after the worker exits.
                # Wait for the owned process, then read its complete file-backed logs.
                await proc.wait()
                stdout_file.seek(0)
                stderr_file.seek(0)
                stdout = stdout_file.read(16 * 1024 * 1024 + 1)
                if len(stdout) > 16 * 1024 * 1024:
                    raise RuntimeError('Renderer response exceeds 16 MiB')
                stderr_file.seek(0, 2)
                stderr_file.seek(max(0, stderr_file.tell() - 4 * 1024 * 1024))
                return stdout, stderr_file.read()

            communication = asyncio.create_task(collect_output())
            try:
                deadline = asyncio.get_running_loop().time() + self.timeout_s
                while not communication.done():
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        raise TimeoutError("render timed out")
                    await asyncio.wait({communication}, timeout=min(0.25, remaining))
                    current = self.get(project_path, job_id)
                    if current is not None and current.status in ("cancelling", "cancelled"):
                        raise asyncio.CancelledError
                stdout, stderr = await communication
            except (TimeoutError, asyncio.CancelledError) as exc:
                detail = ''
                try:
                    # Keep draining while terminating. Cancelling communicate
                    # first can strand wait() behind a full stdout/stderr pipe.
                    await self._terminate_process_group(proc)
                    _stdout, stderr = await asyncio.wait_for(communication, timeout=max(1.0, self.cancel_grace_s))
                    detail = stderr.decode('utf-8', errors='replace')[-4000:]
                finally:
                    communication.cancel()
                    await asyncio.gather(communication, return_exceptions=True)
                if isinstance(exc, TimeoutError) and detail:
                    raise TimeoutError(f'render timed out:\n{detail}') from exc
                raise
            if proc.returncode != 0:
                stdout_text = stdout.decode("utf-8", errors="replace").strip()
                stderr_text = stderr.decode("utf-8", errors="replace").strip()
                try:
                    failed_result = json.loads(stdout_text)
                except json.JSONDecodeError:
                    failed_result = {}
                raise RuntimeError(
                    failed_result.get("error")
                    or stderr_text
                    or stdout_text
                    or f"renderer exited {proc.returncode}"
                )
            try:
                result = json.loads(stdout.decode("utf-8"))
            except json.JSONDecodeError as exc:
                raise RuntimeError("renderer did not emit a structured JSON result") from exc
            output_path = result.get("output_path")
            if not result.get("ok") or not isinstance(output_path, str) or not output_path:
                raise RuntimeError(result.get("error") or "renderer reported no output")
            return result


def public_job(job: RenderJob, *, include_details: bool = True) -> dict:
    """Stable JSON-friendly job representation for REST and WebSocket callers."""
    data = asdict(job)
    if include_details:
        return data
    if data.get('mode') == 'graphics':
        params = data.get('params') or {}
        data['params'] = {k: v for k, v in params.items() if k != 'source'}
    result = data.get("result")
    if isinstance(result, dict):
        data["result"] = {key: value for key, value in result.items() if key not in {
            "stdout", "stderr", "diagnostics", "verification", "qc_report", "source", "elements",
        }}
    qc = data.get("qc_report")
    if isinstance(qc, dict):
        data["qc_report"] = {key: value for key, value in qc.items() if key in {
            "passed", "complete", "policy", "reason",
        }}
        data["qc_report"]["failed_checks"] = [
            check for check in qc.get("checks", []) if not check.get("passed")
        ]
    return data


# The service is process-wide by design: it owns the global concurrency limit.
DEFAULT_RENDER_JOB_SERVICE = RenderJobService()
