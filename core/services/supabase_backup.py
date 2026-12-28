"""Offline Supabase backup (write-only; not a sync hub).

Serializes configured business models (never ``auth.User``), hashes the
payload locally, and uploads to ``supabase_backups`` only when the hash
differs from the last successful backup. Normal operation never reads
remote data back; restoration is a separate explicit command.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from django.apps import apps
from django.conf import settings
from django.core import serializers
from django.core.management.base import CommandError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .sync_git import _fingerprint
from .sync_supabase import apply_records_natural, serialize_local_natural

logger = logging.getLogger(__name__)

Record = dict[str, Any]

_BACKUP_TABLE = "supabase_backups"
_AUTH_USER_LABEL = "auth.user"


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SupabaseBackupConfig:
    enabled: bool
    db_url: str
    retention: int
    node_id: str
    models: list[str]
    state_file: Path

    @classmethod
    def from_settings(cls) -> "SupabaseBackupConfig":
        models = list(getattr(settings, "SUPABASE_BACKUP_MODELS", []))
        if not models:
            raise CommandError("SUPABASE_BACKUP_MODELS não configurado nas settings.")
        for label in models:
            if label.lower() == _AUTH_USER_LABEL:
                raise CommandError(
                    "SUPABASE_BACKUP_MODELS não pode incluir auth.User "
                    "(password hashes must not be backed up to Supabase)."
                )
        retention = int(getattr(settings, "SUPABASE_BACKUP_RETENTION", 30))
        if retention < 1:
            raise CommandError("SUPABASE_BACKUP_RETENTION deve ser >= 1.")
        return cls(
            enabled=bool(getattr(settings, "SUPABASE_BACKUP_ENABLED", False)),
            db_url=str(getattr(settings, "SUPABASE_DB_URL", "")).strip(),
            retention=retention,
            node_id=str(getattr(settings, "SYNC_NODE_ID", "node")).strip() or "node",
            models=models,
            state_file=Path(
                getattr(
                    settings,
                    "SUPABASE_BACKUP_STATE_FILE",
                    settings.BASE_DIR / ".supabase_backup_state.json",
                )
            ),
        )


@dataclass(frozen=True)
class SupabaseBackupResult:
    node_id: str
    enabled: bool
    dry_run: bool
    skipped_unchanged: bool
    uploaded: bool
    fingerprint: str
    record_count: int
    remote_id: int | None
    pruned: int
    message: str


@dataclass(frozen=True)
class RemoteBackupInfo:
    id: int
    node_id: str
    fingerprint: str
    record_count: int
    created_at: datetime | None


@dataclass(frozen=True)
class SupabaseRestoreResult:
    backup_id: int
    fingerprint: str
    record_count: int
    applied: int
    dry_run: bool
    dump_path: Path | None


# --------------------------------------------------------------------------- #
# Local state (hash of last successful upload — compared before connecting)
# --------------------------------------------------------------------------- #


def read_backup_state(config: SupabaseBackupConfig) -> dict[str, Any]:
    try:
        with open(config.state_file, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}


def write_backup_state(
    config: SupabaseBackupConfig,
    *,
    fingerprint: str,
    remote_id: int | None,
    record_count: int,
) -> None:
    state = {
        "last_hash": fingerprint,
        "last_backup_at": timezone.now().isoformat(),
        "last_remote_id": remote_id,
        "last_record_count": record_count,
        "node_id": config.node_id,
    }
    config.state_file.parent.mkdir(parents=True, exist_ok=True)
    with open(config.state_file, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, ensure_ascii=False)


def _parse_dt(raw: Any) -> datetime | None:
    if not raw:
        return None
    return parse_datetime(str(raw))


# --------------------------------------------------------------------------- #
# Serialization helpers
# --------------------------------------------------------------------------- #


def assert_no_auth_user(records: list[Record]) -> None:
    """Raise if any serialized row is auth.User (defense in depth)."""

    for record in records:
        if str(record.get("model", "")).lower() == _AUTH_USER_LABEL:
            raise CommandError(
                "Backup payload contains auth.User; refusing to upload password hashes."
            )


def build_backup_payload(models: list[str]) -> tuple[list[Record], str]:
    """Serialize business models and return (records, sha256 fingerprint)."""

    for label in models:
        if label.lower() == _AUTH_USER_LABEL:
            raise CommandError(
                "Cannot include auth.User in backup models (password hashes)."
            )
        # Fail fast if a label is wrong/missing.
        apps.get_model(label)

    records = serialize_local_natural(models)
    assert_no_auth_user(records)
    return records, _fingerprint(records)


# --------------------------------------------------------------------------- #
# Transport (psycopg)
# --------------------------------------------------------------------------- #


def _connect(db_url: str):
    import psycopg

    return psycopg.connect(db_url, connect_timeout=10)


def ensure_backup_table(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_BACKUP_TABLE} (
                id bigserial PRIMARY KEY,
                node_id text NOT NULL,
                data jsonb NOT NULL,
                hash text NOT NULL,
                record_count integer NOT NULL DEFAULT 0,
                created_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        cur.execute(
            f"""
            CREATE INDEX IF NOT EXISTS {_BACKUP_TABLE}_created_at_idx
            ON {_BACKUP_TABLE} (created_at DESC)
            """
        )
    conn.commit()


def insert_backup(
    conn,
    *,
    node_id: str,
    records: list[Record],
    fingerprint: str,
) -> int:
    payload = json.dumps(records, default=str)
    with conn.cursor() as cur:
        cur.execute(
            f"""
            INSERT INTO {_BACKUP_TABLE} (node_id, data, hash, record_count, created_at)
            VALUES (%s, %s::jsonb, %s, %s, now())
            RETURNING id
            """,
            (node_id, payload, fingerprint, len(records)),
        )
        row = cur.fetchone()
    conn.commit()
    if not row:
        raise CommandError("Insert into supabase_backups did not return an id.")
    return int(row[0])


def prune_old_backups(conn, *, retention: int) -> int:
    """Delete oldest rows beyond ``retention``; returns number deleted."""

    with conn.cursor() as cur:
        cur.execute(
            f"""
            DELETE FROM {_BACKUP_TABLE}
            WHERE id IN (
                SELECT id FROM {_BACKUP_TABLE}
                ORDER BY created_at DESC, id DESC
                OFFSET %s
            )
            """,
            (retention,),
        )
        deleted = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
    conn.commit()
    return int(deleted)


def list_remote_backups(conn, *, limit: int = 50) -> list[RemoteBackupInfo]:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT id, node_id, hash, record_count, created_at
            FROM {_BACKUP_TABLE}
            ORDER BY created_at DESC, id DESC
            LIMIT %s
            """,
            (limit,),
        )
        rows = cur.fetchall()
    result: list[RemoteBackupInfo] = []
    for backup_id, node_id, fingerprint, record_count, created_at in rows:
        result.append(
            RemoteBackupInfo(
                id=int(backup_id),
                node_id=str(node_id),
                fingerprint=str(fingerprint or ""),
                record_count=int(record_count or 0),
                created_at=created_at if isinstance(created_at, datetime) else _parse_dt(created_at),
            )
        )
    return result


def list_backups(config: SupabaseBackupConfig, *, limit: int = 50) -> list[RemoteBackupInfo]:
    """Connect, list recent backups, and close (used by the restore command)."""

    if not config.db_url:
        raise CommandError("SUPABASE_DB_URL não configurado no .env.")
    try:
        conn = _connect(config.db_url)
    except Exception as exc:  # noqa: BLE001
        raise CommandError(f"Não foi possível conectar ao Supabase: {exc}") from exc
    try:
        return list_remote_backups(conn, limit=limit)
    finally:
        conn.close()


def fetch_remote_backup(conn, backup_id: int) -> tuple[RemoteBackupInfo, list[Record]]:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT id, node_id, hash, record_count, created_at, data
            FROM {_BACKUP_TABLE}
            WHERE id = %s
            """,
            (backup_id,),
        )
        row = cur.fetchone()
    if not row:
        raise CommandError(f"Backup id={backup_id} não encontrado em {_BACKUP_TABLE}.")

    backup_id_v, node_id, fingerprint, record_count, created_at, data = row
    if isinstance(data, list):
        records = data
    elif isinstance(data, dict):
        records = [data]
    else:
        try:
            records = json.loads(data)
        except (TypeError, json.JSONDecodeError) as exc:
            raise CommandError(f"Payload inválido no backup id={backup_id}.") from exc
        if not isinstance(records, list):
            raise CommandError(f"Payload do backup id={backup_id} não é uma lista.")

    assert_no_auth_user(records)
    info = RemoteBackupInfo(
        id=int(backup_id_v),
        node_id=str(node_id),
        fingerprint=str(fingerprint or ""),
        record_count=int(record_count or len(records)),
        created_at=created_at if isinstance(created_at, datetime) else _parse_dt(created_at),
    )
    return info, records


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


def execute_supabase_backup(
    config: SupabaseBackupConfig,
    *,
    dry_run: bool = False,
) -> SupabaseBackupResult:
    """Build payload, skip upload when hash unchanged, optionally upload."""

    records, fingerprint = build_backup_payload(config.models)
    state = read_backup_state(config)
    last_hash = str(state.get("last_hash") or "")

    if last_hash and last_hash == fingerprint:
        logger.info(
            "supabase backup skipped (unchanged hash)",
            extra={"fingerprint": fingerprint, "record_count": len(records)},
        )
        return SupabaseBackupResult(
            node_id=config.node_id,
            enabled=config.enabled,
            dry_run=dry_run,
            skipped_unchanged=True,
            uploaded=False,
            fingerprint=fingerprint,
            record_count=len(records),
            remote_id=None,
            pruned=0,
            message="Hash unchanged since last successful backup; upload skipped.",
        )

    if dry_run:
        logger.info(
            "supabase backup dry-run (would upload)",
            extra={"fingerprint": fingerprint, "record_count": len(records)},
        )
        return SupabaseBackupResult(
            node_id=config.node_id,
            enabled=config.enabled,
            dry_run=True,
            skipped_unchanged=False,
            uploaded=False,
            fingerprint=fingerprint,
            record_count=len(records),
            remote_id=None,
            pruned=0,
            message="Dry-run: would upload a new backup (nothing sent).",
        )

    if not config.enabled:
        raise CommandError(
            "SUPABASE_BACKUP_ENABLED=false. Ligue no .env do servidor para enviar backups."
        )
    if not config.db_url:
        raise CommandError("SUPABASE_DB_URL não configurado no .env.")

    try:
        conn = _connect(config.db_url)
    except Exception as exc:  # noqa: BLE001 - surface connection failures clearly
        raise CommandError(f"Não foi possível conectar ao Supabase: {exc}") from exc

    try:
        ensure_backup_table(conn)
        remote_id = insert_backup(
            conn,
            node_id=config.node_id,
            records=records,
            fingerprint=fingerprint,
        )
        pruned = prune_old_backups(conn, retention=config.retention)
        write_backup_state(
            config,
            fingerprint=fingerprint,
            remote_id=remote_id,
            record_count=len(records),
        )
        logger.info(
            "supabase backup uploaded",
            extra={
                "remote_id": remote_id,
                "fingerprint": fingerprint,
                "record_count": len(records),
                "pruned": pruned,
            },
        )
        return SupabaseBackupResult(
            node_id=config.node_id,
            enabled=True,
            dry_run=False,
            skipped_unchanged=False,
            uploaded=True,
            fingerprint=fingerprint,
            record_count=len(records),
            remote_id=remote_id,
            pruned=pruned,
            message=f"Backup uploaded (id={remote_id}).",
        )
    finally:
        conn.close()


def execute_supabase_restore(
    config: SupabaseBackupConfig,
    *,
    backup_id: int,
    confirm: bool = False,
    dry_run: bool = False,
    dump_path: Path | None = None,
    model_order: list[str] | None = None,
) -> SupabaseRestoreResult:
    """Fetch a remote backup and optionally apply it locally.

    Applying to the live database requires ``confirm=True``. Prefer
    ``dump_path`` (write JSON copy) or a disposable database for tests.
    """

    if not config.db_url:
        raise CommandError("SUPABASE_DB_URL não configurado no .env.")

    try:
        conn = _connect(config.db_url)
    except Exception as exc:  # noqa: BLE001
        raise CommandError(f"Não foi possível conectar ao Supabase: {exc}") from exc

    try:
        info, records = fetch_remote_backup(conn, backup_id)
    finally:
        conn.close()

    written: Path | None = None
    if dump_path is not None:
        dump_path.parent.mkdir(parents=True, exist_ok=True)
        with open(dump_path, "w", encoding="utf-8") as fh:
            json.dump(records, fh, indent=2, ensure_ascii=False, default=str)
        written = dump_path
        logger.info(
            "supabase backup dumped to file",
            extra={"backup_id": backup_id, "path": str(dump_path)},
        )

    if dry_run:
        return SupabaseRestoreResult(
            backup_id=info.id,
            fingerprint=info.fingerprint,
            record_count=len(records),
            applied=0,
            dry_run=True,
            dump_path=written,
        )

    if not confirm:
        raise CommandError(
            "Restauração recusada: passe --confirm-restore para aplicar no banco "
            "atual, ou --dump-file para gravar uma cópia JSON sem alterar o vivo."
        )

    order = list(model_order or config.models)
    applied = apply_records_natural(records, order)
    logger.warning(
        "supabase backup restored into local database",
        extra={"backup_id": backup_id, "applied": applied},
    )
    return SupabaseRestoreResult(
        backup_id=info.id,
        fingerprint=info.fingerprint,
        record_count=len(records),
        applied=applied,
        dry_run=False,
        dump_path=written,
    )


def dump_records_to_path(records: list[Record], path: Path) -> Path:
    """Write serialized records to a JSON file (for restore-to-copy tests)."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(records, fh, indent=2, ensure_ascii=False, default=str)
    return path


def load_records_from_path(path: Path) -> list[Record]:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise CommandError(f"Arquivo {path} não contém uma lista de registros.")
    assert_no_auth_user(data)
    return data


def apply_backup_records(
    records: list[Record],
    model_order: list[str],
) -> int:
    """Apply backup records to the current database (caller must confirm)."""

    assert_no_auth_user(records)
    return apply_records_natural(records, model_order)
