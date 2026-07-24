"""Multi-node data synchronization over the private Git backup repository.

Every installation (server or workstation) runs the app locally against its
own SQLite database and works fully offline. When online, ``execute_sync``
exchanges data with the other nodes through the shared Git repository:

1. Ensure the backup repo is present/updated (reusing ``git_backup``).
2. Write this node's snapshot to ``<subdir>/nodes/<NODE_ID>/`` (a JSON dump,
   a binary SQLite copy and a ``meta.json`` fingerprint).
3. Read the snapshots published by the other nodes and build a merge plan
   using ``atualizado_em`` timestamps and the timestamp of the last sync:
     - record present only on a remote node   -> import it;
     - record changed only remotely           -> apply the remote version;
     - record changed only locally             -> keep local (already there);
     - neither side changed but still differ   -> keep local (stale divergence);
     - record changed on both sides            -> conflict (never overwrite).
4. Apply the non-conflicting remote changes inside a transaction, persist the
   conflicts as :class:`core.models.SyncConflict` rows for manual resolution,
   then commit and push the refreshed snapshot.

Deletes are intentionally not propagated in this MVP: a record that exists
only locally is treated as a local creation, and one that exists only on a
remote node is imported. This keeps the merge conservative (no silent data
loss) at the cost of not garbage-collecting rows deleted elsewhere.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from dataclasses import dataclass, field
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

from .git_backup import (
    BackupConfig,
    GitError,
    count_unpushed_commits,
    ensure_repo,
    is_network_error,
    run_git,
)

logger = logging.getLogger(__name__)

UPDATED_FIELD = "atualizado_em"

# Serialized record shape produced by Django's "python" serializer:
# {"model": "geral.processogeral", "pk": 1, "fields": {...}}
Record = dict[str, Any]


@dataclass(frozen=True)
class SyncConfig:
    node_id: str
    node_role: str
    nodes_subdir: str
    state_file: Path
    models: list[str]
    backup: BackupConfig

    @classmethod
    def from_settings(cls) -> "SyncConfig":
        node_id = str(getattr(settings, "SYNC_NODE_ID", "node")).strip() or "node"
        node_role = str(getattr(settings, "SYNC_NODE_ROLE", "workstation")).strip()
        nodes_subdir = str(getattr(settings, "SYNC_NODES_SUBDIR", "nodes")).strip() or "nodes"
        state_file = Path(
            getattr(settings, "SYNC_STATE_FILE", settings.BASE_DIR / ".sync_state.json")
        )
        models = list(getattr(settings, "SYNC_MODELS", []))
        if not models:
            raise CommandError("SYNC_MODELS não configurado nas settings.")
        return cls(
            node_id=node_id,
            node_role=node_role or "workstation",
            nodes_subdir=nodes_subdir,
            state_file=state_file,
            models=models,
            backup=BackupConfig.from_settings(),
        )

    @property
    def nodes_dir(self) -> Path:
        return self.backup.repo_dir / self.backup.target_subdir / self.nodes_subdir

    def node_dir(self, node_id: str) -> Path:
        return self.nodes_dir / node_id


@dataclass(frozen=True)
class ConflictInfo:
    model_label: str
    object_pk: str
    object_repr: str
    remote_node: str
    local_record: Record
    remote_record: Record
    local_updated_at: datetime | None
    remote_updated_at: datetime | None


@dataclass
class MergePlan:
    to_apply: list[Record] = field(default_factory=list)
    conflicts: list[ConflictInfo] = field(default_factory=list)


@dataclass(frozen=True)
class SyncResult:
    node_id: str
    network_offline: bool
    applied: int
    conflicts: int
    auto_resolved: int
    pushed: bool
    committed: bool
    remote_nodes_seen: list[str]


# --------------------------------------------------------------------------- #
# Serialization helpers
# --------------------------------------------------------------------------- #


def serialize_local(models: list[str]) -> list[Record]:
    """Serialize every configured model into JSON-safe records.

    We go through the JSON serializer (and back) so dates become ISO strings.
    This keeps local and remote records comparable and safe to store in the
    ``SyncConflict`` JSON fields.
    """

    records: list[Record] = []
    for label in models:
        model = apps.get_model(label)
        payload = serializers.serialize("json", model.objects.all())
        records.extend(json.loads(payload))
    return records


def _record_key(record: Record) -> tuple[str, str]:
    return (record["model"], str(record["pk"]))


def _record_updated_at(record: Record) -> datetime | None:
    raw = record.get("fields", {}).get(UPDATED_FIELD)
    if not raw:
        return None
    if isinstance(raw, datetime):
        return raw
    return parse_datetime(str(raw))


def _index_by_key(records: list[Record]) -> dict[tuple[str, str], Record]:
    return {_record_key(rec): rec for rec in records}


def _fingerprint(records: list[Record]) -> str:
    payload = json.dumps(records, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


# Fields that change without representing a real business edit. Comparing them
# would re-open conflicts on every sync (e.g. auth.User.last_login).
_MERGE_IGNORED_FIELDS: frozenset[str] = frozenset(
    {
        "atualizado_em",
        "criado_em",
        "last_login",
        "date_joined",
    }
)


def fields_for_merge(fields: dict[str, Any] | None) -> dict[str, Any]:
    """Return the subset of fields that matter for merge equality."""

    if not fields:
        return {}
    return {k: v for k, v in fields.items() if k not in _MERGE_IGNORED_FIELDS}


def records_content_equal(left: Record, right: Record) -> bool:
    """True when both records carry the same business payload."""

    return fields_for_merge(left.get("fields")) == fields_for_merge(right.get("fields"))


# --------------------------------------------------------------------------- #
# Pure merge logic (unit-tested without any Git/IO)
# --------------------------------------------------------------------------- #


def build_merge_plan(
    local_records: list[Record],
    remote_records: list[Record],
    remote_node: str,
    last_sync_at: datetime | None,
) -> MergePlan:
    """Compare local and a single remote node's records into a merge plan.

    ``last_sync_at`` is the moment this pair was last reconciled. A record is
    considered "changed" on a side when its ``atualizado_em`` is newer than
    that moment. When we cannot tell (missing timestamp or no previous sync)
    we err on the side of flagging a conflict rather than overwriting data.

    When neither side changed since ``last_sync_at`` but the payloads still
    differ (typical after the user already chose "keep local"), keep local
    instead of re-opening a conflict on every sync.
    """

    plan = MergePlan()
    local_index = _index_by_key(local_records)
    remote_index = _index_by_key(remote_records)

    for key, remote_rec in remote_index.items():
        local_rec = local_index.get(key)
        remote_updated = _record_updated_at(remote_rec)

        if local_rec is None:
            # Present only remotely: treat as a remote creation and import it.
            plan.to_apply.append(remote_rec)
            continue

        local_updated = _record_updated_at(local_rec)
        if records_content_equal(local_rec, remote_rec):
            continue  # Identical business content, nothing to do.

        local_changed = _changed_since(local_updated, last_sync_at)
        remote_changed = _changed_since(remote_updated, last_sync_at)

        if remote_changed and not local_changed:
            plan.to_apply.append(remote_rec)
        elif local_changed and not remote_changed:
            continue  # Local is newer; keep it and let it be pushed out.
        elif not local_changed and not remote_changed:
            # Stale divergence after a prior resolution: keep local.
            continue
        else:
            # Both sides changed (or we cannot tell): manual resolution.
            plan.conflicts.append(
                ConflictInfo(
                    model_label=remote_rec["model"],
                    object_pk=str(remote_rec["pk"]),
                    object_repr=_describe(remote_rec),
                    remote_node=remote_node,
                    local_record=local_rec,
                    remote_record=remote_rec,
                    local_updated_at=local_updated,
                    remote_updated_at=remote_updated,
                )
            )

    return plan


def _changed_since(updated_at: datetime | None, last_sync_at: datetime | None) -> bool:
    if updated_at is None:
        # No timestamp to reason about: assume it may have changed.
        return True
    if last_sync_at is None:
        return True
    return updated_at > last_sync_at


def _describe(record: Record) -> str:
    """Human-readable label for a serialized record (Git or Supabase).

    Supabase snapshots use natural primary keys, so ``pk`` may be absent;
    fall back to username / business-key fields before the numeric id.
    """

    fields = record.get("fields", {})
    for candidate in ("numero_processo", "nome", "codigo", "username"):
        if fields.get(candidate):
            return str(fields[candidate])[:255]
    pk = record.get("pk")
    if pk is not None:
        return f"{record['model']}#{pk}"
    return str(record.get("model", "?"))[:255]


# --------------------------------------------------------------------------- #
# Applying changes
# --------------------------------------------------------------------------- #


def apply_records(records: list[Record], model_order: list[str]) -> int:
    """Deserialize and save ``records`` respecting model dependency order."""

    if not records:
        return 0
    order = {label.lower(): i for i, label in enumerate(model_order)}
    ordered = sorted(records, key=lambda r: order.get(r["model"], len(order)))
    applied = 0
    with transaction.atomic():
        for obj in serializers.deserialize("json", json.dumps(ordered, default=str)):
            obj.save()
            applied += 1
    return applied


# --------------------------------------------------------------------------- #
# Snapshot IO
# --------------------------------------------------------------------------- #


def write_node_snapshot(config: SyncConfig, records: list[Record]) -> str:
    """Persist this node's snapshot into the backup repo. Returns the hash."""

    node_dir = config.node_dir(config.node_id)
    node_dir.mkdir(parents=True, exist_ok=True)

    data_path = node_dir / "data.json"
    with open(data_path, "w", encoding="utf-8") as fh:
        json.dump(records, fh, indent=2, ensure_ascii=False, default=str)

    fingerprint = _fingerprint(records)
    meta = {
        "node_id": config.node_id,
        "node_role": config.node_role,
        "updated_at": timezone.now().isoformat(),
        "hash": fingerprint,
        "record_count": len(records),
    }
    with open(node_dir / "meta.json", "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2, ensure_ascii=False)

    if config.backup.db_path.exists() and config.backup.db_path.suffix in {
        ".sqlite",
        ".sqlite3",
        ".db",
    }:
        shutil.copy2(config.backup.db_path, node_dir / "db.sqlite3")

    return fingerprint


def read_remote_nodes(config: SyncConfig) -> dict[str, list[Record]]:
    """Load ``data.json`` from every node except this one."""

    result: dict[str, list[Record]] = {}
    if not config.nodes_dir.exists():
        return result
    for node_path in sorted(config.nodes_dir.iterdir()):
        if not node_path.is_dir() or node_path.name == config.node_id:
            continue
        data_file = node_path / "data.json"
        if not data_file.exists():
            continue
        try:
            with open(data_file, encoding="utf-8") as fh:
                result[node_path.name] = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning(
                "sync: could not read remote node data",
                extra={"node": node_path.name, "error": str(exc)},
            )
    return result


# --------------------------------------------------------------------------- #
# Sync state
# --------------------------------------------------------------------------- #


def read_state(config: SyncConfig) -> dict[str, Any]:
    try:
        with open(config.state_file, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}


def write_state(config: SyncConfig, *, remote_hashes: dict[str, str]) -> None:
    state = {
        "last_sync_at": timezone.now().isoformat(),
        "remote_nodes": remote_hashes,
    }
    config.state_file.parent.mkdir(parents=True, exist_ok=True)
    with open(config.state_file, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, ensure_ascii=False)


def _last_sync_at(state: dict[str, Any]) -> datetime | None:
    raw = state.get("last_sync_at")
    if not raw:
        return None
    return parse_datetime(str(raw))


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


def _record_conflicts(conflicts: list[ConflictInfo]) -> int:
    """Persist conflicts as SyncConflict rows, skipping duplicates.

    Also skips a conflict when the same pair was already resolved and the
    remote payload has not changed since then — otherwise every sync would
    recreate the row after the user clicked "Manter local" / "Aplicar remota".
    """

    from core.models import SyncConflict, SyncResolution

    created = 0
    for c in conflicts:
        pending = SyncConflict.objects.filter(
            model_label=c.model_label,
            object_pk=c.object_pk,
            remote_node=c.remote_node,
            resolved=False,
        ).exists()
        if pending:
            continue

        already_resolved = (
            SyncConflict.objects.filter(
                model_label=c.model_label,
                object_pk=c.object_pk,
                remote_node=c.remote_node,
                resolved=True,
            )
            .order_by("-resolved_at", "-id")
            .first()
        )
        if already_resolved is not None and records_content_equal(
            already_resolved.remote_data or {},
            c.remote_record,
        ):
            continue

        SyncConflict.objects.create(
            model_label=c.model_label,
            object_pk=c.object_pk,
            object_repr=c.object_repr,
            remote_node=c.remote_node,
            local_data=c.local_record,
            remote_data=c.remote_record,
            local_updated_at=c.local_updated_at,
            remote_updated_at=c.remote_updated_at,
            resolution=SyncResolution.PENDING,
        )
        created += 1
    return created


def _auto_resolve(conflicts: list[ConflictInfo], prefer: str, model_order: list[str]) -> int:
    """Resolve conflicts automatically toward ``prefer`` ('local'|'remote')."""

    if prefer == "remote":
        apply_records([c.remote_record for c in conflicts], model_order)
    # 'local' keeps the current DB untouched. Either way the conflict is
    # considered resolved and won't be recorded.
    return len(conflicts)


def execute_sync(
    config: SyncConfig,
    *,
    apply: bool = True,
    prefer: str | None = None,
) -> SyncResult:
    """Programmatic entry point used by the management command, UI and tests."""

    network_ok = ensure_repo(config.backup)

    local_records = serialize_local(config.models)
    state = read_state(config)
    last_sync = _last_sync_at(state)

    remote_nodes = read_remote_nodes(config)
    total_apply: list[Record] = []
    all_conflicts: list[ConflictInfo] = []
    for node_id, remote_records in remote_nodes.items():
        plan = build_merge_plan(local_records, remote_records, node_id, last_sync)
        total_apply.extend(plan.to_apply)
        all_conflicts.extend(plan.conflicts)

    applied = 0
    auto_resolved = 0
    conflicts_recorded = 0

    if apply:
        applied = apply_records(total_apply, config.models)
        if prefer in {"local", "remote"} and all_conflicts:
            auto_resolved = _auto_resolve(all_conflicts, prefer, config.models)
        else:
            conflicts_recorded = _record_conflicts(all_conflicts)

    # Re-serialize after applying so the pushed snapshot reflects the merge.
    committed = False
    pushed = False
    network_offline = not network_ok
    remote_hashes: dict[str, str] = {}

    if apply:
        refreshed = serialize_local(config.models)
        write_node_snapshot(config, refreshed)
        remote_hashes = {
            node_id: _fingerprint(records) for node_id, records in remote_nodes.items()
        }

        run_git(
            ["add", "-A"],
            cwd=config.backup.repo_dir,
            config=config.backup,
        )
        status = run_git(
            ["status", "--porcelain"],
            cwd=config.backup.repo_dir,
            config=config.backup,
        )
        if status.stdout.strip():
            run_git(
                ["commit", "-m", f"sync[{config.node_id}]: {timezone.now():%Y-%m-%d %H:%M}"],
                cwd=config.backup.repo_dir,
                config=config.backup,
            )
            committed = True

        if network_ok and count_unpushed_commits(config.backup) > 0:
            try:
                run_git(
                    ["push", "-u", "origin", config.backup.branch],
                    cwd=config.backup.repo_dir,
                    config=config.backup,
                )
                pushed = True
            except GitError as exc:
                if is_network_error(exc):
                    logger.warning(
                        "sync offline during push: keeping commit local",
                        extra={"error": str(exc)},
                    )
                    network_offline = True
                else:
                    raise

        write_state(config, remote_hashes=remote_hashes)

    return SyncResult(
        node_id=config.node_id,
        network_offline=network_offline,
        applied=applied,
        conflicts=conflicts_recorded,
        auto_resolved=auto_resolved,
        pushed=pushed,
        committed=committed,
        remote_nodes_seen=list(remote_nodes.keys()),
    )


@dataclass(frozen=True)
class SyncStatus:
    enabled: bool
    node_id: str
    node_role: str
    last_sync_at: datetime | None
    pending_conflicts: int
    interval_minutes: int


def get_sync_status() -> SyncStatus:
    """Cheap, network-free status for the header badge and the sync page.

    Reads settings, the local state file and a single indexed count. Never
    touches Git, so it is safe to call on every request.
    """

    from core.models import SyncConflict

    state_file = Path(
        getattr(settings, "SYNC_STATE_FILE", settings.BASE_DIR / ".sync_state.json")
    )
    last_sync_at: datetime | None = None
    try:
        with open(state_file, encoding="utf-8") as fh:
            raw = json.load(fh).get("last_sync_at")
        if raw:
            last_sync_at = parse_datetime(str(raw))
    except (OSError, json.JSONDecodeError):
        last_sync_at = None

    try:
        pending = SyncConflict.objects.filter(resolved=False).count()
    except Exception:  # pragma: no cover - table missing before migration
        pending = 0

    return SyncStatus(
        enabled=bool(getattr(settings, "SYNC_ENABLED", False)),
        node_id=str(getattr(settings, "SYNC_NODE_ID", "node")),
        node_role=str(getattr(settings, "SYNC_NODE_ROLE", "workstation")),
        last_sync_at=last_sync_at,
        pending_conflicts=pending,
        interval_minutes=int(getattr(settings, "SYNC_INTERVAL_MINUTES", 15)),
    )


def _is_natural_key_record(record: Record | None) -> bool:
    """True for Django natural-key fixtures (no numeric ``pk``)."""

    if not record:
        return False
    if "pk" not in record:
        return True
    pk = record.get("pk")
    return isinstance(pk, (list, tuple))


def _touch_local_record(conflict: Any) -> None:
    """Bump ``atualizado_em`` so "keep local" wins on other nodes next sync."""

    local_data = conflict.local_data or {}
    model_label = str(conflict.model_label)
    try:
        model = apps.get_model(model_label)
    except LookupError:
        return

    obj = None
    pk = local_data.get("pk")
    if pk is not None and not isinstance(pk, (list, tuple)):
        obj = model.objects.filter(pk=pk).first()
    if obj is None and str(conflict.object_pk).isdigit():
        obj = model.objects.filter(pk=int(conflict.object_pk)).first()
    if obj is None:
        # Natural-key lookup from the stored local payload.
        fields = local_data.get("fields") or {}
        if model_label.lower() == "auth.user" and fields.get("username"):
            obj = model.objects.filter(username=fields["username"]).first()
        elif hasattr(model, "natural_key") or hasattr(model.objects, "get_by_natural_key"):
            try:
                from core.services.sync_supabase import BUSINESS_KEYS

                key_fields = BUSINESS_KEYS.get(model_label.lower())
                if key_fields:
                    lookup = {name: fields.get(name) for name in key_fields}
                    if all(v is not None for v in lookup.values()):
                        obj = model.objects.filter(**lookup).first()
            except Exception:  # pragma: no cover - defensive
                obj = None

    if obj is None:
        return
    # ``auto_now`` on TimestampedModel bumps ``atualizado_em``.
    obj.save()


def resolve_conflict(conflict_id: int, resolution: str) -> bool:
    """Apply a manual conflict resolution and mark the row as resolved.

    ``resolution`` is ``'local'`` (keep current DB) or ``'remote'`` (apply the
    stored remote version). Returns ``True`` when a pending conflict was
    resolved.

    Supabase conflicts use natural-key fixtures (no numeric ``pk``); those are
    applied with :func:`apply_records_natural`. Choosing local also touches the
    row so the next hub sync publishes a fresher timestamp and other nodes can
    converge.
    """

    from core.models import SyncConflict, SyncResolution

    if resolution not in {SyncResolution.LOCAL, SyncResolution.REMOTE}:
        raise ValueError(f"invalid resolution: {resolution}")

    try:
        conflict = SyncConflict.objects.get(pk=conflict_id, resolved=False)
    except SyncConflict.DoesNotExist:
        return False

    if resolution == SyncResolution.REMOTE:
        remote = conflict.remote_data or {}
        if _is_natural_key_record(remote):
            from core.services.sync_supabase import apply_records_natural

            model_order = list(
                getattr(settings, "SUPABASE_SYNC_MODELS", None)
                or getattr(settings, "SYNC_MODELS", [])
            )
            apply_records_natural([remote], model_order)
        else:
            model_order = list(getattr(settings, "SYNC_MODELS", []))
            apply_records([remote], model_order)
    else:
        _touch_local_record(conflict)

    conflict.resolution = resolution
    conflict.resolved = True
    conflict.resolved_at = timezone.now()
    conflict.save(update_fields=["resolution", "resolved", "resolved_at"])
    logger.info(
        "sync conflict resolved",
        extra={"conflict_id": conflict_id, "resolution": resolution},
    )
    return True
