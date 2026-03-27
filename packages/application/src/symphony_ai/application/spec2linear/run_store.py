from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any

from symphony_ai.contracts.spec2linear.manifest import LinearMappingEntity, LinearMappingV1
from symphony_ai.shared.errors import InputError
from symphony_ai.shared.json import write_json_file

from .runtime_paths import REPOSITORY_ROOT, runtime_home


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def resolve_store_path(dsn: str) -> Path:
    path = Path(dsn)
    if not path.is_absolute():
        path = REPOSITORY_ROOT / path
    return path


@dataclass(frozen=True, slots=True)
class RunRecord:
    run_id: str
    import_key: str
    spec_path: str
    spec_sha256: str
    artifacts_dir: str
    status: str
    last_phase: str
    project_slug: str
    project_title: str
    config_snapshot_path: str
    validation_report_path: str | None = None
    mapping_path: str | None = None
    manifest_path: str | None = None
    verification_path: str | None = None
    created_at: str | None = None
    updated_at: str | None = None

    def to_payload(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "import_key": self.import_key,
            "spec_path": self.spec_path,
            "spec_sha256": self.spec_sha256,
            "artifacts_dir": self.artifacts_dir,
            "status": self.status,
            "last_phase": self.last_phase,
            "project_slug": self.project_slug,
            "project_title": self.project_title,
            "config_snapshot_path": self.config_snapshot_path,
            "validation_report_path": self.validation_report_path,
            "mapping_path": self.mapping_path,
            "manifest_path": self.manifest_path,
            "verification_path": self.verification_path,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "RunRecord":
        return cls(
            run_id=str(payload["run_id"]),
            import_key=str(payload["import_key"]),
            spec_path=str(payload["spec_path"]),
            spec_sha256=str(payload["spec_sha256"]),
            artifacts_dir=str(payload["artifacts_dir"]),
            status=str(payload["status"]),
            last_phase=str(payload["last_phase"]),
            project_slug=str(payload["project_slug"]),
            project_title=str(payload["project_title"]),
            config_snapshot_path=str(payload["config_snapshot_path"]),
            validation_report_path=_optional_string(payload.get("validation_report_path")),
            mapping_path=_optional_string(payload.get("mapping_path")),
            manifest_path=_optional_string(payload.get("manifest_path")),
            verification_path=_optional_string(payload.get("verification_path")),
            created_at=_optional_string(payload.get("created_at")),
            updated_at=_optional_string(payload.get("updated_at")),
        )


def save_run_record(record: RunRecord, *, db_path: Path) -> RunRecord:
    path = db_path
    _ensure_store(path)
    with _connect(path) as conn:
        now = _utc_now()
        created_at = record.created_at or now
        updated_at = now
        conn.execute(
            """
            INSERT INTO runs (
                run_id,
                import_key,
                spec_path,
                spec_sha256,
                artifacts_dir,
                status,
                last_phase,
                project_slug,
                project_title,
                config_snapshot_path,
                validation_report_path,
                mapping_path,
                manifest_path,
                verification_path,
                created_at,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id) DO UPDATE SET
                import_key=excluded.import_key,
                spec_path=excluded.spec_path,
                spec_sha256=excluded.spec_sha256,
                artifacts_dir=excluded.artifacts_dir,
                status=excluded.status,
                last_phase=excluded.last_phase,
                project_slug=excluded.project_slug,
                project_title=excluded.project_title,
                config_snapshot_path=excluded.config_snapshot_path,
                validation_report_path=excluded.validation_report_path,
                mapping_path=excluded.mapping_path,
                manifest_path=excluded.manifest_path,
                verification_path=excluded.verification_path,
                updated_at=excluded.updated_at
            """,
            (
                record.run_id,
                record.import_key,
                record.spec_path,
                record.spec_sha256,
                record.artifacts_dir,
                record.status,
                record.last_phase,
                record.project_slug,
                record.project_title,
                record.config_snapshot_path,
                record.validation_report_path,
                record.mapping_path,
                record.manifest_path,
                record.verification_path,
                created_at,
                updated_at,
            ),
        )
        conn.execute(
            """
            INSERT INTO imports (
                import_key,
                latest_run_id,
                spec_sha256,
                project_slug,
                project_title,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(import_key) DO UPDATE SET
                latest_run_id=excluded.latest_run_id,
                spec_sha256=excluded.spec_sha256,
                project_slug=excluded.project_slug,
                project_title=excluded.project_title,
                updated_at=excluded.updated_at
            """,
            (
                record.import_key,
                record.run_id,
                record.spec_sha256,
                record.project_slug,
                record.project_title,
                updated_at,
            ),
        )
    _write_locator(record.run_id, record.import_key, path)
    persisted = record.to_payload()
    persisted["created_at"] = created_at
    persisted["updated_at"] = updated_at
    result = RunRecord.from_payload(persisted)
    _write_run_state(result, db_path=path)
    return result


def load_run_record(run_id: str) -> RunRecord:
    db_path = _lookup_store_path(run_id=run_id)
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
    if row is None:
        raise InputError(f"Run is not registered: {run_id}")
    return RunRecord.from_payload(dict(row))


def update_run_record(run_id: str, **changes: Any) -> RunRecord:
    db_path = _lookup_store_path(run_id=run_id)
    current = load_run_record(run_id).to_payload()
    current.update(changes)
    return save_run_record(RunRecord.from_payload(current), db_path=db_path)


def find_latest_run_for_import(import_key: str) -> RunRecord | None:
    db_path = _lookup_store_path(import_key=import_key)
    if db_path is None:
        return None
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT runs.*
            FROM imports
            JOIN runs ON runs.run_id = imports.latest_run_id
            WHERE imports.import_key = ?
            """,
            (import_key,),
        ).fetchone()
    if row is None:
        return None
    return RunRecord.from_payload(dict(row))


def save_import_mapping(
    mapping: LinearMappingV1,
    *,
    project_linear_id: str | None = None,
    project_linear_slug: str | None = None,
) -> None:
    db_path = _lookup_store_path(import_key=mapping.import_key)
    if db_path is None:
        raise InputError(f"Import is not registered: {mapping.import_key}")
    _ensure_store(db_path)
    with _connect(db_path) as conn:
        conn.execute(
            """
            UPDATE imports
            SET latest_run_id = ?,
                project_linear_id = COALESCE(?, project_linear_id),
                project_linear_slug = COALESCE(?, project_linear_slug),
                updated_at = ?
            WHERE import_key = ?
            """,
            (
                mapping.run_id,
                project_linear_id,
                project_linear_slug,
                _utc_now(),
                mapping.import_key,
            ),
        )
        for entity in mapping.entities:
            conn.execute(
                """
                INSERT INTO entity_mappings (
                    import_key,
                    entity_type,
                    temp_id,
                    linear_id,
                    payload_sha256,
                    phase_name,
                    run_id,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(import_key, entity_type, temp_id) DO UPDATE SET
                    linear_id=excluded.linear_id,
                    payload_sha256=excluded.payload_sha256,
                    phase_name=excluded.phase_name,
                    run_id=excluded.run_id,
                    updated_at=excluded.updated_at
                """,
                (
                    mapping.import_key,
                    entity.entity_type,
                    entity.temp_id,
                    entity.linear_id,
                    entity.payload_sha256,
                    entity.phase_name,
                    mapping.run_id,
                    _utc_now(),
                ),
            )


def load_import_mapping(import_key: str) -> LinearMappingV1 | None:
    db_path = _lookup_store_path(import_key=import_key)
    if db_path is None:
        return None
    with _connect(db_path) as conn:
        import_row = conn.execute(
            """
            SELECT import_key, latest_run_id, project_linear_slug
            FROM imports
            WHERE import_key = ?
            """,
            (import_key,),
        ).fetchone()
        rows = conn.execute(
            """
            SELECT entity_type, temp_id, linear_id, payload_sha256, phase_name
            FROM entity_mappings
            WHERE import_key = ?
            ORDER BY entity_type, temp_id
            """,
            (import_key,),
        ).fetchall()
    if import_row is None or not rows:
        return None
    return LinearMappingV1(
        run_id=str(import_row["latest_run_id"]),
        import_key=str(import_row["import_key"]),
        project_slug=_optional_string(import_row["project_linear_slug"]),
        entities=[
            LinearMappingEntity(
                entity_type=str(row["entity_type"]),
                temp_id=str(row["temp_id"]),
                linear_id=str(row["linear_id"]),
                payload_sha256=str(row["payload_sha256"]),
                phase_name=str(row["phase_name"]),
            )
            for row in rows
        ],
    )


def record_artifact(
    run_id: str,
    artifact_name: str,
    artifact_path: Path,
) -> None:
    db_path = _lookup_store_path(run_id=run_id)
    _ensure_store(db_path)
    digest = sha256(artifact_path.read_bytes()).hexdigest() if artifact_path.exists() else None
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO artifacts (
                run_id,
                artifact_name,
                artifact_path,
                payload_sha256,
                created_at
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(run_id, artifact_name) DO UPDATE SET
                artifact_path=excluded.artifact_path,
                payload_sha256=excluded.payload_sha256
            """,
            (run_id, artifact_name, str(artifact_path), digest, _utc_now()),
        )


def record_phase_event(
    *,
    run_id: str,
    import_key: str,
    phase: str,
    subphase: str | None,
    code: str,
    status: str,
    message: str | None = None,
    entity_kind: str | None = None,
    temp_id: str | None = None,
    linear_id: str | None = None,
    attempt: int = 1,
    duration_ms: int | None = None,
    error_category: str | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    db_path = _lookup_store_path(run_id=run_id)
    _ensure_store(db_path)
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO phase_events (
                run_id,
                import_key,
                phase,
                subphase,
                code,
                status,
                message,
                entity_kind,
                temp_id,
                linear_id,
                attempt,
                duration_ms,
                error_category,
                payload_json,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                import_key,
                phase,
                subphase,
                code,
                status,
                message,
                entity_kind,
                temp_id,
                linear_id,
                attempt,
                duration_ms,
                error_category,
                json.dumps(payload or {}, sort_keys=True),
                _utc_now(),
            ),
        )


def record_llm_call(
    *,
    run_id: str,
    import_key: str,
    pass_name: str,
    call_index: int,
    attempt: int,
    model: str,
    schema_name: str,
    prompt_digest: str,
    request_digest: str,
    response_digest: str,
    prompt_snapshot_path: str,
    request_path: str,
    response_path: str,
    usage: dict[str, Any] | None,
    duration_ms: int | None,
    timeout_seconds: float | None = None,
    payload_bytes: int | None = None,
    estimated_input_tokens: int | None = None,
    schema_bytes: int | None = None,
    max_output_tokens: int | None = None,
    status: str = "success",
    error_code: str | None = None,
    error_type: str | None = None,
    retry_reason: str | None = None,
    failure_kind: str | None = None,
    profile: dict[str, Any] | None = None,
    cache_key: str | None = None,
    response_id: str | None = None,
    response_status: str | None = None,
    incomplete_details: dict[str, Any] | None = None,
    timeout_source: str | None = None,
    poll_count: int | None = None,
    cancel_requested: bool | None = None,
) -> None:
    db_path = _lookup_store_path(run_id=run_id)
    _ensure_store(db_path)
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO llm_calls (
                run_id,
                import_key,
                pass_name,
                call_index,
                attempt,
                model,
                schema_name,
                prompt_digest,
                request_digest,
                response_digest,
                prompt_snapshot_path,
                request_path,
                response_path,
                usage_json,
                duration_ms,
                timeout_seconds,
                payload_bytes,
                estimated_input_tokens,
                schema_bytes,
                max_output_tokens,
                status,
                error_code,
                error_type,
                retry_reason,
                failure_kind,
                profile_json,
                cache_key,
                response_id,
                response_status,
                incomplete_details_json,
                timeout_source,
                poll_count,
                cancel_requested,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, pass_name, call_index) DO UPDATE SET
                attempt=excluded.attempt,
                model=excluded.model,
                schema_name=excluded.schema_name,
                prompt_digest=excluded.prompt_digest,
                request_digest=excluded.request_digest,
                response_digest=excluded.response_digest,
                prompt_snapshot_path=excluded.prompt_snapshot_path,
                request_path=excluded.request_path,
                response_path=excluded.response_path,
                usage_json=excluded.usage_json,
                duration_ms=excluded.duration_ms,
                timeout_seconds=excluded.timeout_seconds,
                payload_bytes=excluded.payload_bytes,
                estimated_input_tokens=excluded.estimated_input_tokens,
                schema_bytes=excluded.schema_bytes,
                max_output_tokens=excluded.max_output_tokens,
                status=excluded.status,
                error_code=excluded.error_code,
                error_type=excluded.error_type,
                retry_reason=excluded.retry_reason,
                failure_kind=excluded.failure_kind,
                profile_json=excluded.profile_json,
                cache_key=excluded.cache_key,
                response_id=excluded.response_id,
                response_status=excluded.response_status,
                incomplete_details_json=excluded.incomplete_details_json,
                timeout_source=excluded.timeout_source,
                poll_count=excluded.poll_count,
                cancel_requested=excluded.cancel_requested
            """,
            (
                run_id,
                import_key,
                pass_name,
                call_index,
                attempt,
                model,
                schema_name,
                prompt_digest,
                request_digest,
                response_digest,
                prompt_snapshot_path,
                request_path,
                response_path,
                json.dumps(usage or {}, sort_keys=True),
                duration_ms,
                timeout_seconds,
                payload_bytes,
                estimated_input_tokens,
                schema_bytes,
                max_output_tokens,
                status,
                error_code,
                error_type,
                retry_reason,
                failure_kind,
                json.dumps(profile or {}, sort_keys=True),
                cache_key,
                response_id,
                response_status,
                json.dumps(incomplete_details or {}, sort_keys=True),
                timeout_source,
                poll_count,
                int(bool(cancel_requested)) if cancel_requested is not None else None,
                _utc_now(),
            ),
        )


def llm_call_exists(
    *,
    run_id: str,
    pass_name: str,
    call_index: int,
) -> bool:
    db_path = _lookup_store_path(run_id=run_id)
    _ensure_store(db_path)
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT 1
            FROM llm_calls
            WHERE run_id = ? AND pass_name = ? AND call_index = ?
            LIMIT 1
            """,
            (run_id, pass_name, call_index),
        ).fetchone()
    return row is not None


def record_apply_attempt(
    *,
    run_id: str,
    import_key: str,
    phase_name: str,
    entity_type: str | None,
    temp_id: str | None,
    linear_id: str | None,
    attempt: int,
    status: str,
    error_category: str | None = None,
    error_message: str | None = None,
) -> None:
    db_path = _lookup_store_path(run_id=run_id)
    _ensure_store(db_path)
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO apply_attempts (
                run_id,
                import_key,
                phase_name,
                entity_type,
                temp_id,
                linear_id,
                attempt,
                status,
                error_category,
                error_message,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                import_key,
                phase_name,
                entity_type,
                temp_id,
                linear_id,
                attempt,
                status,
                error_category,
                error_message,
                _utc_now(),
            ),
        )


def load_llm_calls(run_id: str) -> list[dict[str, Any]]:
    db_path = _lookup_store_path(run_id=run_id)
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM llm_calls
            WHERE run_id = ?
            ORDER BY pass_name, call_index
            """,
            (run_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def load_phase_events(run_id: str) -> list[dict[str, Any]]:
    db_path = _lookup_store_path(run_id=run_id)
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM phase_events
            WHERE run_id = ?
            ORDER BY id
            """,
            (run_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    return connection


def _ensure_store(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                import_key TEXT NOT NULL,
                spec_path TEXT NOT NULL,
                spec_sha256 TEXT NOT NULL,
                artifacts_dir TEXT NOT NULL,
                status TEXT NOT NULL,
                last_phase TEXT NOT NULL,
                project_slug TEXT NOT NULL,
                project_title TEXT NOT NULL,
                config_snapshot_path TEXT NOT NULL,
                validation_report_path TEXT,
                mapping_path TEXT,
                manifest_path TEXT,
                verification_path TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS imports (
                import_key TEXT PRIMARY KEY,
                latest_run_id TEXT NOT NULL,
                spec_sha256 TEXT NOT NULL,
                project_slug TEXT,
                project_title TEXT,
                project_linear_id TEXT,
                project_linear_slug TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS entity_mappings (
                import_key TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                temp_id TEXT NOT NULL,
                linear_id TEXT NOT NULL,
                payload_sha256 TEXT NOT NULL,
                phase_name TEXT NOT NULL,
                run_id TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (import_key, entity_type, temp_id)
            );
            CREATE TABLE IF NOT EXISTS artifacts (
                run_id TEXT NOT NULL,
                artifact_name TEXT NOT NULL,
                artifact_path TEXT NOT NULL,
                payload_sha256 TEXT,
                created_at TEXT NOT NULL,
                PRIMARY KEY (run_id, artifact_name)
            );
            CREATE TABLE IF NOT EXISTS phase_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                import_key TEXT NOT NULL,
                phase TEXT NOT NULL,
                subphase TEXT,
                code TEXT NOT NULL,
                status TEXT NOT NULL,
                message TEXT,
                entity_kind TEXT,
                temp_id TEXT,
                linear_id TEXT,
                attempt INTEGER NOT NULL,
                duration_ms INTEGER,
                error_category TEXT,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS llm_calls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                import_key TEXT NOT NULL,
                pass_name TEXT NOT NULL,
                call_index INTEGER NOT NULL,
                attempt INTEGER NOT NULL DEFAULT 1,
                model TEXT NOT NULL,
                schema_name TEXT NOT NULL,
                prompt_digest TEXT NOT NULL,
                request_digest TEXT NOT NULL,
                response_digest TEXT NOT NULL,
                prompt_snapshot_path TEXT NOT NULL,
                request_path TEXT NOT NULL,
                response_path TEXT NOT NULL,
                usage_json TEXT NOT NULL,
                duration_ms INTEGER,
                timeout_seconds REAL,
                payload_bytes INTEGER,
                estimated_input_tokens INTEGER,
                schema_bytes INTEGER,
                max_output_tokens INTEGER,
                status TEXT NOT NULL DEFAULT 'success',
                error_code TEXT,
                error_type TEXT,
                retry_reason TEXT,
                failure_kind TEXT,
                profile_json TEXT NOT NULL DEFAULT '{}',
                cache_key TEXT,
                response_id TEXT,
                response_status TEXT,
                incomplete_details_json TEXT NOT NULL DEFAULT '{}',
                timeout_source TEXT,
                poll_count INTEGER,
                cancel_requested INTEGER,
                created_at TEXT NOT NULL,
                UNIQUE (run_id, pass_name, call_index)
            );
            CREATE TABLE IF NOT EXISTS apply_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                import_key TEXT NOT NULL,
                phase_name TEXT NOT NULL,
                entity_type TEXT,
                temp_id TEXT,
                linear_id TEXT,
                attempt INTEGER NOT NULL,
                status TEXT NOT NULL,
                error_category TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL
            );
            """
        )
        _ensure_column(conn, "llm_calls", "attempt", "INTEGER NOT NULL DEFAULT 1")
        _ensure_column(conn, "llm_calls", "timeout_seconds", "REAL")
        _ensure_column(conn, "llm_calls", "payload_bytes", "INTEGER")
        _ensure_column(conn, "llm_calls", "estimated_input_tokens", "INTEGER")
        _ensure_column(conn, "llm_calls", "schema_bytes", "INTEGER")
        _ensure_column(conn, "llm_calls", "max_output_tokens", "INTEGER")
        _ensure_column(conn, "llm_calls", "status", "TEXT NOT NULL DEFAULT 'success'")
        _ensure_column(conn, "llm_calls", "error_code", "TEXT")
        _ensure_column(conn, "llm_calls", "error_type", "TEXT")
        _ensure_column(conn, "llm_calls", "retry_reason", "TEXT")
        _ensure_column(conn, "llm_calls", "failure_kind", "TEXT")
        _ensure_column(conn, "llm_calls", "profile_json", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_column(conn, "llm_calls", "cache_key", "TEXT")
        _ensure_column(conn, "llm_calls", "response_id", "TEXT")
        _ensure_column(conn, "llm_calls", "response_status", "TEXT")
        _ensure_column(
            conn,
            "llm_calls",
            "incomplete_details_json",
            "TEXT NOT NULL DEFAULT '{}'",
        )
        _ensure_column(conn, "llm_calls", "timeout_source", "TEXT")
        _ensure_column(conn, "llm_calls", "poll_count", "INTEGER")
        _ensure_column(conn, "llm_calls", "cancel_requested", "INTEGER")
    _ensure_locator_store()


def _locator_path() -> Path:
    return runtime_home() / "locator.sqlite"


def _ensure_locator_store() -> None:
    path = _locator_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS run_locations (
                run_id TEXT PRIMARY KEY,
                import_key TEXT NOT NULL,
                db_path TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS import_locations (
                import_key TEXT PRIMARY KEY,
                db_path TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )


def _write_locator(run_id: str, import_key: str, db_path: Path) -> None:
    _ensure_locator_store()
    with _connect(_locator_path()) as conn:
        conn.execute(
            """
            INSERT INTO run_locations (run_id, import_key, db_path, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(run_id) DO UPDATE SET
                import_key=excluded.import_key,
                db_path=excluded.db_path,
                updated_at=excluded.updated_at
            """,
            (run_id, import_key, str(db_path), _utc_now()),
        )
        conn.execute(
            """
            INSERT INTO import_locations (import_key, db_path, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(import_key) DO UPDATE SET
                db_path=excluded.db_path,
                updated_at=excluded.updated_at
            """,
            (import_key, str(db_path), _utc_now()),
        )


def _lookup_store_path(
    *,
    run_id: str | None = None,
    import_key: str | None = None,
) -> Path | None:
    _ensure_locator_store()
    with _connect(_locator_path()) as conn:
        if run_id is not None:
            row = conn.execute(
                "SELECT db_path FROM run_locations WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                raise InputError(f"Run is not registered: {run_id}")
            return Path(str(row["db_path"]))
        if import_key is not None:
            row = conn.execute(
                "SELECT db_path FROM import_locations WHERE import_key = ?",
                (import_key,),
            ).fetchone()
            if row is None:
                return None
            return Path(str(row["db_path"]))
    return None


def _write_run_state(record: RunRecord, *, db_path: Path) -> None:
    state_path = Path(record.artifacts_dir) / "run_state.json"
    payload = record.to_payload()
    payload["store_path"] = str(db_path)
    write_json_file(state_path, payload)


def _optional_string(value: Any) -> str | None:
    if value in (None, ""):
        return None
    return str(value)


def _ensure_column(
    connection: sqlite3.Connection,
    table_name: str,
    column_name: str,
    definition: str,
) -> None:
    existing_columns = {
        str(row["name"])
        for row in connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    }
    if column_name in existing_columns:
        return
    connection.execute(
        f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}"
    )
