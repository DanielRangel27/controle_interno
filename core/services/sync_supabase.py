"""Supabase hub synchronization (LEGACY / DEPRECATED).

.. deprecated::
    Supabase is now offline backup only (:mod:`core.services.supabase_backup`).
    Keep ``SUPABASE_SYNC_ENABLED=false``. This module and the ``sync_snapshots``
    table remain for legacy installs and emergency use; they are not removed yet.

Each node keeps its own local database (SQLite or PostgreSQL) and works fully
offline. When online and enabled, ``execute_supabase_sync`` exchanges data with
the other nodes through a single ``sync_snapshots`` table hosted on the shared
Supabase PostgreSQL instance:

1. Serialize this node's data using **natural keys** so records are matched by
   their business key (``numero_processo``+``ano``, ``username``, ``nome``...)
   instead of the per-database primary key. This is what lets independent
   databases converge without the ``pk`` collisions the Git sync suffers from.
2. Read the snapshots published by the other nodes, build a merge plan by
   business key and apply the non-conflicting remote changes locally.
3. Record conflicts as :class:`core.models.SyncConflict` rows (shared with the
   Git sync UI) and publish this node's refreshed snapshot back to Supabase.

Durability: local changes are also recorded in :class:`core.models.SyncOutbox`
so offline edits are never lost; the queue is marked synced after a successful
push. When the Supabase hub is unreachable and ``SUPABASE_SYNC_FALLBACK_GIT``
is on, the call transparently falls back to the Git sync.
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
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .sync_git import (
    ConflictInfo,
    MergePlan,
    SyncConfig as GitSyncConfig,
    _changed_since,
    _describe,
    _fingerprint,
    _record_conflicts,
    _record_updated_at,
    records_content_equal,
)
from .sync_git import execute_sync as execute_git_sync

logger = logging.getLogger(__name__)

Record = dict[str, Any]

# Business key (natural key) fields per model label, lowercased. Records are
# matched across databases by these fields instead of the primary key.
BUSINESS_KEYS: dict[str, tuple[str, ...]] = {
    "auth.user": ("username",),
    "core.procurador": ("nome",),
    "core.setor": ("nome",),
    "core.assunto": ("nome", "modulo"),
    "core.tipoparecer": ("codigo",),
    "fazendaria.processofazendaria": ("numero_processo", "ano"),
    "geral.processogeral": ("numero_processo", "ano"),
}

_SNAPSHOT_TABLE = "sync_snapshots"


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SupabaseSyncConfig:
    enabled: bool
    db_url: str
    interval_seconds: int
    fallback_git: bool
    node_id: str
    models: list[str]
    state_file: Path

    @classmethod
    def from_settings(cls) -> "SupabaseSyncConfig":
        models = list(getattr(settings, "SUPABASE_SYNC_MODELS", []))
        if not models:
            raise CommandError("SUPABASE_SYNC_MODELS não configurado nas settings.")
        return cls(
            enabled=bool(getattr(settings, "SUPABASE_SYNC_ENABLED", False)),
            db_url=str(getattr(settings, "SUPABASE_DB_URL", "")).strip(),
            interval_seconds=int(getattr(settings, "SUPABASE_SYNC_INTERVAL_SECONDS", 60)),
            fallback_git=bool(getattr(settings, "SUPABASE_SYNC_FALLBACK_GIT", True)),
            node_id=str(getattr(settings, "SYNC_NODE_ID", "node")).strip() or "node",
            models=models,
            state_file=Path(
                getattr(
                    settings,
                    "SUPABASE_SYNC_STATE_FILE",
                    settings.BASE_DIR / ".supabase_sync_state.json",
                )
            ),
        )


@dataclass(frozen=True)
class SupabaseSyncResult:
    node_id: str
    network_offline: bool
    applied: int
    conflicts: int
    auto_resolved: int
    pushed: bool
    used_fallback_git: bool
    remote_nodes_seen: list[str]
    pending_outbox: int


# --------------------------------------------------------------------------- #
# Serialization with natural (business) keys
# --------------------------------------------------------------------------- #


def serialize_local_natural(models: list[str]) -> list[Record]:
    """Serialize every configured model using natural foreign/primary keys."""

    records: list[Record] = []
    for label in models:
        model = apps.get_model(label)
        payload = serializers.serialize(
            "json",
            model.objects.all(),
            use_natural_foreign_keys=True,
            use_natural_primary_keys=True,
        )
        records.extend(json.loads(payload))
    return records


def _business_key(record: Record) -> tuple[str, tuple[str, ...]]:
    model = str(record["model"]).lower()
    fields = record.get("fields", {})
    key_fields = BUSINESS_KEYS.get(model)
    if not key_fields:
        return (model, ("__pk__", str(record.get("pk"))))
    return (model, tuple(str(fields.get(name)) for name in key_fields))


# --------------------------------------------------------------------------- #
# Pure merge logic by business key (unit-tested without any DB/IO)
# --------------------------------------------------------------------------- #


def build_merge_plan_by_key(
    local_records: list[Record],
    remote_records: list[Record],
    remote_node: str,
    last_sync_at: datetime | None,
) -> MergePlan:
    """Compare local and one remote node's records, matched by business key.

    Same conservative rules as the Git merge: a record changed only remotely is
    applied, one changed only locally is kept, a stale divergence (neither side
    changed since last sync) keeps local, and one changed on both sides (or
    when we cannot tell) becomes a manual conflict. Matching is by business
    key, so records created independently on two databases are recognized as
    the same instead of colliding on ``pk``.
    """

    plan = MergePlan()
    local_index = {_business_key(rec): rec for rec in local_records}

    for remote_rec in remote_records:
        key = _business_key(remote_rec)
        local_rec = local_index.get(key)
        remote_updated = _record_updated_at(remote_rec)

        if local_rec is None:
            plan.to_apply.append(remote_rec)
            continue

        if records_content_equal(local_rec, remote_rec):
            continue

        local_updated = _record_updated_at(local_rec)
        local_changed = _changed_since(local_updated, last_sync_at)
        remote_changed = _changed_since(remote_updated, last_sync_at)

        if remote_changed and not local_changed:
            plan.to_apply.append(remote_rec)
        elif local_changed and not remote_changed:
            continue
        elif not local_changed and not remote_changed:
            continue
        else:
            plan.conflicts.append(
                ConflictInfo(
                    model_label=remote_rec["model"],
                    object_pk=str(remote_rec.get("pk") or "|".join(key[1])),
                    object_repr=_describe(remote_rec),
                    remote_node=remote_node,
                    local_record=local_rec,
                    remote_record=remote_rec,
                    local_updated_at=local_updated,
                    remote_updated_at=remote_updated,
                )
            )

    return plan


def apply_records_natural(records: list[Record], model_order: list[str]) -> int:
    """Deserialize natural-key records respecting model dependency order.

    Catalog models are applied before processes so foreign keys resolve against
    already-saved parents. Foreign keys and the ``criado_por`` user are matched
    by their natural key against the local database, so mismatched primary keys
    between nodes never create duplicates or dangling references.
    """

    if not records:
        return 0
    order = {label.lower(): i for i, label in enumerate(model_order)}
    ordered = sorted(records, key=lambda r: order.get(str(r["model"]).lower(), len(order)))
    applied = 0
    with transaction.atomic():
        for obj in serializers.deserialize(
            "json",
            json.dumps(ordered, default=str),
            handle_forward_references=True,
        ):
            obj.save()
            applied += 1
    return applied


def _auto_resolve(conflicts: list[ConflictInfo], prefer: str, model_order: list[str]) -> int:
    if prefer == "remote":
        apply_records_natural([c.remote_record for c in conflicts], model_order)
    # 'local' keeps the current DB untouched.
    return len(conflicts)


# --------------------------------------------------------------------------- #
# Durable local outbox
# --------------------------------------------------------------------------- #


def _model_has_updated_field(model: type) -> bool:
    return any(f.name == "atualizado_em" for f in model._meta.concrete_fields)


def enqueue_pending_changes(config: SupabaseSyncConfig, last_sync_at: datetime | None) -> int:
    """Record local records changed since the last sync into the outbox."""

    from core.models import SyncOutbox

    created = 0
    for label in config.models:
        model = apps.get_model(label)
        qs = model.objects.all()
        if last_sync_at is not None and _model_has_updated_field(model):
            qs = qs.filter(atualizado_em__gt=last_sync_at)
        for obj in qs:
            already = SyncOutbox.objects.filter(
                model_label=label.lower(),
                object_pk=str(obj.pk),
                synced_at__isnull=True,
            ).exists()
            if already:
                continue
            payload = json.loads(
                serializers.serialize(
                    "json",
                    [obj],
                    use_natural_foreign_keys=True,
                    use_natural_primary_keys=True,
                )
            )[0]
            SyncOutbox.objects.create(
                node_id=config.node_id,
                model_label=label.lower(),
                object_pk=str(obj.pk),
                operation=SyncOutbox.Operation.UPSERT,
                payload=payload,
            )
            created += 1
    return created


def mark_outbox_synced(config: SupabaseSyncConfig) -> int:
    from core.models import SyncOutbox

    return SyncOutbox.objects.filter(
        node_id=config.node_id, synced_at__isnull=True
    ).update(synced_at=timezone.now())


def pending_outbox_count() -> int:
    from core.models import SyncOutbox

    try:
        return SyncOutbox.objects.filter(synced_at__isnull=True).count()
    except Exception:  # pragma: no cover - table missing before migration
        return 0


# --------------------------------------------------------------------------- #
# Supabase transport (snapshot table over psycopg)
# --------------------------------------------------------------------------- #


def _connect(db_url: str):
    import psycopg

    return psycopg.connect(db_url, connect_timeout=10)


def ensure_snapshot_table(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_SNAPSHOT_TABLE} (
                node_id text PRIMARY KEY,
                data jsonb NOT NULL,
                hash text,
                updated_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
    conn.commit()


def write_remote_snapshot(conn, node_id: str, records: list[Record], fingerprint: str) -> None:
    payload = json.dumps(records, default=str)
    with conn.cursor() as cur:
        cur.execute(
            f"""
            INSERT INTO {_SNAPSHOT_TABLE} (node_id, data, hash, updated_at)
            VALUES (%s, %s::jsonb, %s, now())
            ON CONFLICT (node_id)
            DO UPDATE SET data = EXCLUDED.data, hash = EXCLUDED.hash, updated_at = now()
            """,
            (node_id, payload, fingerprint),
        )
    conn.commit()


def read_remote_snapshots(conn, exclude_node: str) -> dict[str, list[Record]]:
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT node_id, data FROM {_SNAPSHOT_TABLE} WHERE node_id <> %s",
            (exclude_node,),
        )
        rows = cur.fetchall()
    result: dict[str, list[Record]] = {}
    for node_id, data in rows:
        if isinstance(data, (list, dict)):
            result[node_id] = data if isinstance(data, list) else [data]
        else:
            try:
                result[node_id] = json.loads(data)
            except (TypeError, json.JSONDecodeError):
                logger.warning("supabase: invalid snapshot", extra={"node": node_id})
    return result


# --------------------------------------------------------------------------- #
# Sync state
# --------------------------------------------------------------------------- #


def read_state(config: SupabaseSyncConfig) -> dict[str, Any]:
    try:
        with open(config.state_file, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}


def write_state(config: SupabaseSyncConfig, *, remote_hashes: dict[str, str]) -> None:
    state = {
        "last_sync_at": timezone.now().isoformat(),
        "remote_nodes": remote_hashes,
    }
    config.state_file.parent.mkdir(parents=True, exist_ok=True)
    with open(config.state_file, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, ensure_ascii=False)


def _parse_dt(raw: Any) -> datetime | None:
    if not raw:
        return None
    return parse_datetime(str(raw))


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


def execute_supabase_sync(
    config: SupabaseSyncConfig,
    *,
    apply: bool = True,
    prefer: str | None = None,
) -> SupabaseSyncResult:
    """Programmatic entry point used by the management command, UI and tests."""

    if not config.db_url:
        raise CommandError("SUPABASE_DB_URL não configurado no .env.")

    state = read_state(config)
    last_sync = _parse_dt(state.get("last_sync_at"))
    local_records = serialize_local_natural(config.models)

    if apply:
        enqueue_pending_changes(config, last_sync)

    try:
        conn = _connect(config.db_url)
    except Exception as exc:  # noqa: BLE001 - any connection failure = offline
        if config.fallback_git:
            logger.warning(
                "supabase unreachable; falling back to git sync",
                extra={"error": str(exc)},
            )
            git = execute_git_sync(
                GitSyncConfig.from_settings(), apply=apply, prefer=prefer
            )
            return SupabaseSyncResult(
                node_id=config.node_id,
                network_offline=True,
                applied=git.applied,
                conflicts=git.conflicts,
                auto_resolved=git.auto_resolved,
                pushed=git.pushed,
                used_fallback_git=True,
                remote_nodes_seen=git.remote_nodes_seen,
                pending_outbox=pending_outbox_count(),
            )
        raise CommandError(f"Não foi possível conectar ao Supabase: {exc}") from exc

    try:
        ensure_snapshot_table(conn)
        remote_nodes = read_remote_snapshots(conn, config.node_id)

        total_apply: list[Record] = []
        all_conflicts: list[ConflictInfo] = []
        for node_id, remote_records in remote_nodes.items():
            plan = build_merge_plan_by_key(
                local_records, remote_records, node_id, last_sync
            )
            total_apply.extend(plan.to_apply)
            all_conflicts.extend(plan.conflicts)

        applied = 0
        auto_resolved = 0
        conflicts_recorded = 0
        if apply:
            applied = apply_records_natural(total_apply, config.models)
            if prefer in {"local", "remote"} and all_conflicts:
                auto_resolved = _auto_resolve(all_conflicts, prefer, config.models)
            else:
                conflicts_recorded = _record_conflicts(all_conflicts)

            refreshed = serialize_local_natural(config.models)
            write_remote_snapshot(
                conn, config.node_id, refreshed, _fingerprint(refreshed)
            )
            mark_outbox_synced(config)
            write_state(
                config,
                remote_hashes={
                    node_id: _fingerprint(records)
                    for node_id, records in remote_nodes.items()
                },
            )

        return SupabaseSyncResult(
            node_id=config.node_id,
            network_offline=False,
            applied=applied,
            conflicts=conflicts_recorded,
            auto_resolved=auto_resolved,
            pushed=apply,
            used_fallback_git=False,
            remote_nodes_seen=list(remote_nodes.keys()),
            pending_outbox=pending_outbox_count(),
        )
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Status (network-free, safe on every request)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SupabaseSyncStatus:
    enabled: bool
    configured: bool
    last_sync_at: datetime | None
    pending_outbox: int
    interval_seconds: int


def get_supabase_sync_status() -> SupabaseSyncStatus:
    """Cheap status for the header badge and the sync page (no network)."""

    state_file = Path(
        getattr(
            settings,
            "SUPABASE_SYNC_STATE_FILE",
            settings.BASE_DIR / ".supabase_sync_state.json",
        )
    )
    last_sync_at: datetime | None = None
    try:
        with open(state_file, encoding="utf-8") as fh:
            last_sync_at = _parse_dt(json.load(fh).get("last_sync_at"))
    except (OSError, json.JSONDecodeError):
        last_sync_at = None

    return SupabaseSyncStatus(
        enabled=bool(getattr(settings, "SUPABASE_SYNC_ENABLED", False)),
        configured=bool(str(getattr(settings, "SUPABASE_DB_URL", "")).strip()),
        last_sync_at=last_sync_at,
        pending_outbox=pending_outbox_count(),
        interval_seconds=int(getattr(settings, "SUPABASE_SYNC_INTERVAL_SECONDS", 60)),
    )
