"""Read-side helpers to present audit logs as human-readable process history.

``AuditLog`` stores compact JSON snapshots with raw database values (FK primary
keys, choice codes, ISO dates). This module translates those entries into
display-ready structures without triggering N+1 queries.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist
from django.db import models
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from .models import AuditAction, AuditLog

EMPTY_DISPLAY = "—"
DEFAULT_HISTORY_LIMIT = 50


@dataclass(frozen=True)
class FieldChange:
    """Single formatted field modification within an audit event."""

    field_name: str
    field_label: str
    before_display: str
    after_display: str
    is_multiline: bool = False


@dataclass(frozen=True)
class HistoryEntry:
    """Display-ready audit event for a model instance."""

    id: int
    action: str
    action_label: str
    timestamp: datetime
    actor_display: str
    ip_address: str | None
    changes: list[FieldChange]


@dataclass(frozen=True)
class InstanceHistory:
    """Bundle returned to detail views for rendering the edit history."""

    entries: list[HistoryEntry]
    total_count: int
    has_more: bool

    @property
    def last_edit(self) -> HistoryEntry | None:
        return self.entries[0] if self.entries else None


def _capitalize_label(text: str) -> str:
    text = text.strip()
    if not text:
        return text
    return text[0].upper() + text[1:]


def _format_user(user: Any) -> str:
    full_name = (getattr(user, "get_full_name", lambda: "")() or "").strip()
    username = getattr(user, "get_username", lambda: str(user))()
    if full_name and full_name.lower() != username.lower():
        return f"{full_name} ({username})"
    return username or str(user)


def _format_actor(log: AuditLog) -> str:
    if log.actor is not None:
        return _format_user(log.actor)
    if log.actor_username:
        return log.actor_username
    return "Sistema"


def _get_model_field(
    model: type[models.Model], field_name: str
) -> models.Field[Any, Any] | models.ManyToManyField[Any, Any] | None:
    try:
        field = model._meta.get_field(field_name)
    except FieldDoesNotExist:
        return None
    if isinstance(field, (models.Field, models.ManyToManyField)):
        return field
    return None


def _is_relation_field(field: Any) -> bool:
    return isinstance(
        field, (models.ForeignKey, models.OneToOneField, models.ManyToManyField)
    )


def _iter_log_fields(log: AuditLog) -> list[str]:
    if log.changed_fields:
        return list(log.changed_fields)
    before = log.before if isinstance(log.before, dict) else {}
    after = log.after if isinstance(log.after, dict) else {}
    return sorted(set(before) | set(after))


def _collect_related_pks(
    model: type[models.Model], logs: list[AuditLog]
) -> dict[type[models.Model], set[Any]]:
    pks_by_model: dict[type[models.Model], set[Any]] = defaultdict(set)
    for log in logs:
        before = log.before if isinstance(log.before, dict) else {}
        after = log.after if isinstance(log.after, dict) else {}
        for field_name in _iter_log_fields(log):
            field = _get_model_field(model, field_name)
            if field is None or not _is_relation_field(field):
                continue
            rel_model = field.related_model
            if rel_model is None or isinstance(rel_model, str):
                continue
            pk_field = rel_model._meta.pk
            for raw in (before.get(field_name), after.get(field_name)):
                values = (
                    raw
                    if isinstance(field, models.ManyToManyField)
                    and isinstance(raw, (list, tuple))
                    else [raw]
                )
                for item in values:
                    if item in (None, ""):
                        continue
                    try:
                        converted = pk_field.to_python(item)
                    except Exception:
                        continue
                    if converted is not None:
                        pks_by_model[rel_model].add(converted)
    return pks_by_model


def _resolve_related_labels(
    pks_by_model: dict[type[models.Model], set[Any]],
) -> dict[type[models.Model], dict[str, str]]:
    user_model = get_user_model()
    resolved: dict[type[models.Model], dict[str, str]] = {}
    for rel_model, pks in pks_by_model.items():
        if not pks:
            resolved[rel_model] = {}
            continue
        objs = rel_model.objects.in_bulk(pks)
        if rel_model is user_model:
            resolved[rel_model] = {
                str(pk): _format_user(obj) for pk, obj in objs.items()
            }
        else:
            resolved[rel_model] = {str(pk): str(obj) for pk, obj in objs.items()}
    return resolved


def _format_single_related(
    rel_model: type[models.Model],
    raw: Any,
    resolved: dict[type[models.Model], dict[str, str]],
) -> str:
    label_map = resolved.get(rel_model, {})
    key = str(raw)
    if key in label_map:
        return label_map[key]
    if isinstance(raw, int) or key.isdigit():
        return f"Registro #{key} (removido)"
    return key


def _format_value(
    field: Any,
    raw: Any,
    resolved: dict[type[models.Model], dict[str, str]],
) -> str:
    if raw is None or raw == "":
        return EMPTY_DISPLAY

    if isinstance(field, models.ManyToManyField):
        if isinstance(raw, (list, tuple)):
            if not raw:
                return EMPTY_DISPLAY
            rel_model = field.related_model
            if rel_model is not None and not isinstance(rel_model, str):
                return ", ".join(
                    _format_single_related(rel_model, item, resolved)
                    for item in raw
                    if item not in (None, "")
                ) or EMPTY_DISPLAY
            return ", ".join(str(item) for item in raw)
        return str(raw)

    if isinstance(field, (models.ForeignKey, models.OneToOneField)):
        rel_model = field.related_model
        if rel_model is not None and not isinstance(rel_model, str):
            return _format_single_related(rel_model, raw, resolved)
        return str(raw)

    if field is not None and getattr(field, "choices", None):
        choice_map = {str(k): str(v) for k, v in field.flatchoices}
        return choice_map.get(str(raw), str(raw))

    if isinstance(field, models.DateTimeField):
        dt = raw if isinstance(raw, datetime) else parse_datetime(str(raw))
        if dt is not None:
            if timezone.is_aware(dt):
                dt = timezone.localtime(dt)
            return dt.strftime("%d/%m/%Y %H:%M")
        return str(raw)

    if isinstance(field, models.DateField):
        if isinstance(raw, datetime):
            return raw.strftime("%d/%m/%Y")
        if isinstance(raw, date):
            return raw.strftime("%d/%m/%Y")
        parsed = parse_date(str(raw)[:10])
        if parsed is not None:
            return parsed.strftime("%d/%m/%Y")
        return str(raw)

    if isinstance(field, models.BooleanField):
        if isinstance(raw, bool):
            return "Sim" if raw else "Não"
        lowered = str(raw).strip().lower()
        if lowered in {"true", "1", "sim"}:
            return "Sim"
        if lowered in {"false", "0", "nao", "não"}:
            return "Não"
        return str(raw)

    return str(raw)


def _field_label(field: Any, field_name: str) -> str:
    if field is not None and getattr(field, "verbose_name", None):
        return _capitalize_label(str(field.verbose_name))
    return _capitalize_label(field_name.replace("_", " "))


def build_instance_history(
    instance: models.Model,
    *,
    limit: int = DEFAULT_HISTORY_LIMIT,
) -> InstanceHistory:
    """Return formatted UPDATE audit history for ``instance``, newest first."""

    if instance.pk is None:
        return InstanceHistory(entries=[], total_count=0, has_more=False)

    model = instance.__class__
    ct = ContentType.objects.get_for_model(model)
    base_qs = AuditLog.objects.filter(
        content_type=ct,
        object_id=str(instance.pk),
        action=AuditAction.UPDATE,
    )

    fetched = list(base_qs.select_related("actor").order_by("-timestamp")[: limit + 1])
    has_more = len(fetched) > limit
    logs = fetched[:limit]
    total_count = base_qs.count() if has_more else len(logs)

    if not logs:
        return InstanceHistory(entries=[], total_count=0, has_more=False)

    pks_by_model = _collect_related_pks(model, logs)
    resolved = _resolve_related_labels(pks_by_model)

    entries: list[HistoryEntry] = []
    for log in logs:
        before = log.before if isinstance(log.before, dict) else {}
        after = log.after if isinstance(log.after, dict) else {}
        changes: list[FieldChange] = []
        for field_name in _iter_log_fields(log):
            field = _get_model_field(model, field_name)
            before_display = _format_value(field, before.get(field_name), resolved)
            after_display = _format_value(field, after.get(field_name), resolved)
            is_multiline = isinstance(field, models.TextField) or (
                "\n" in before_display or "\n" in after_display
            )
            changes.append(
                FieldChange(
                    field_name=field_name,
                    field_label=_field_label(field, field_name),
                    before_display=before_display,
                    after_display=after_display,
                    is_multiline=is_multiline,
                )
            )
        entries.append(
            HistoryEntry(
                id=log.pk,
                action=log.action,
                action_label=log.get_action_display(),
                timestamp=log.timestamp,
                actor_display=_format_actor(log),
                ip_address=log.ip_address,
                changes=changes,
            )
        )

    return InstanceHistory(
        entries=entries,
        total_count=total_count,
        has_more=has_more,
    )
