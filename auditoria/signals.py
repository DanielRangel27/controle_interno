"""Signal handlers that persist audit log entries.

Auditable models are declared in :data:`AUDITABLE_MODELS` (label form
``"app_label.ModelName"``). For each one we connect:

* ``pre_save``  – capture the previous DB row so we can produce a per-field
  diff on update events.
* ``post_save`` – persist a CREATE or UPDATE log entry.
* ``post_delete`` – persist a DELETE log entry with the last known state.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_save

from .middleware import get_current_actor, get_current_ip

logger = logging.getLogger(__name__)


# Business models that should emit an audit trail. Keep this list explicit so
# infrastructure tables (sessions, contenttypes, etc.) do not pollute the log.
AUDITABLE_MODELS: tuple[str, ...] = (
    "core.Procurador",
    "core.Setor",
    "core.Assunto",
    "core.TipoParecer",
    "geral.ProcessoGeral",
    "fazendaria.ProcessoFazendaria",
)


AUDITABLE_M2M_FIELDS: tuple[tuple[str, str], ...] = (
    ("geral.ProcessoGeral", "tipos_parecer"),
    ("fazendaria.ProcessoFazendaria", "tipos_parecer"),
)


_PRE_SAVE_SNAPSHOT_ATTR = "_audit_previous_snapshot"
_RAW_SAVE_ATTR = "_audit_raw_save"
_LAST_LOG_ID_ATTR = "_audit_last_log_id"
_LAST_LOG_ACTION_ATTR = "_audit_last_log_action"


def _serialize_value(value: Any) -> Any:
    """Convert a model field value to something JSON friendly."""

    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, models.Model):
        return value.pk
    return str(value)


def _auto_managed_fields(model: type[models.Model]) -> set[str]:
    """Return field names whose values are managed automatically by Django.

    These fields (``auto_now``, ``auto_now_add``) change on every save even
    when nothing meaningful changed, so we exclude them from the update diff.
    """

    auto: set[str] = set()
    for field in model._meta.concrete_fields:
        if getattr(field, "auto_now", False) or getattr(field, "auto_now_add", False):
            auto.add(field.name)
    return auto


def _instance_snapshot(instance: models.Model) -> dict[str, Any]:
    """Snapshot the concrete (non-M2M) fields of ``instance`` as JSON-safe dict."""

    snapshot: dict[str, Any] = {}
    for field in instance._meta.concrete_fields:
        try:
            value = getattr(instance, field.attname, None)
        except Exception:  # pragma: no cover - defensive
            value = None
        snapshot[field.name] = _serialize_value(value)
    return snapshot


def _diff(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    ignore: set[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Return ``(before_changed, after_changed, changed_fields)`` for two snapshots."""

    ignore = ignore or set()
    changed: list[str] = []
    before_changed: dict[str, Any] = {}
    after_changed: dict[str, Any] = {}
    keys = (set(before) | set(after)) - ignore
    for key in keys:
        if before.get(key) != after.get(key):
            changed.append(key)
            before_changed[key] = before.get(key)
            after_changed[key] = after.get(key)
    return before_changed, after_changed, sorted(changed)


def _build_audit_log_entry(
    *,
    instance: models.Model,
    action: str,
    before: dict[str, Any],
    after: dict[str, Any],
    changed_fields: list[str],
):
    from .models import AuditLog

    actor = get_current_actor()
    ip = get_current_ip()
    return AuditLog(
        action=action,
        actor=actor,
        actor_username=getattr(actor, "username", "") if actor else "",
        content_type=ContentType.objects.get_for_model(instance.__class__),
        object_id=str(instance.pk) if instance.pk is not None else "",
        object_repr=str(instance)[:255],
        before=before,
        after=after,
        changed_fields=changed_fields,
        ip_address=ip,
    )


def _on_pre_save(sender: type[models.Model], instance: models.Model, **kwargs: Any) -> None:
    # Raw saves come from loaddata/fixtures (migrations, restores): not user edits.
    if kwargs.get("raw"):
        setattr(instance, _RAW_SAVE_ATTR, True)
        return
    setattr(instance, _RAW_SAVE_ATTR, False)
    setattr(instance, _LAST_LOG_ID_ATTR, None)
    setattr(instance, _LAST_LOG_ACTION_ATTR, None)
    if not instance.pk:
        setattr(instance, _PRE_SAVE_SNAPSHOT_ATTR, None)
        return
    try:
        previous = sender.objects.get(pk=instance.pk)
    except sender.DoesNotExist:
        setattr(instance, _PRE_SAVE_SNAPSHOT_ATTR, None)
        return
    setattr(instance, _PRE_SAVE_SNAPSHOT_ATTR, _instance_snapshot(previous))


def _on_post_save(
    sender: type[models.Model],
    instance: models.Model,
    created: bool,
    **kwargs: Any,
) -> None:
    if kwargs.get("raw"):
        setattr(instance, _RAW_SAVE_ATTR, True)
        return
    after = _instance_snapshot(instance)
    if created:
        entry = _build_audit_log_entry(
            instance=instance,
            action="create",
            before={},
            after=after,
            changed_fields=sorted(after.keys()),
        )
        entry.save()
        setattr(instance, _LAST_LOG_ID_ATTR, entry.pk)
        setattr(instance, _LAST_LOG_ACTION_ATTR, "create")
        return

    previous: dict[str, Any] | None = getattr(instance, _PRE_SAVE_SNAPSHOT_ATTR, None)
    if previous is None:
        return
    before_changed, after_changed, changed = _diff(
        previous, after, ignore=_auto_managed_fields(sender)
    )
    if not changed:
        return
    entry = _build_audit_log_entry(
        instance=instance,
        action="update",
        before=before_changed,
        after=after_changed,
        changed_fields=changed,
    )
    entry.save()
    setattr(instance, _LAST_LOG_ID_ATTR, entry.pk)
    setattr(instance, _LAST_LOG_ACTION_ATTR, "update")


def _current_m2m_ids(instance: models.Model, field_name: str) -> list[int]:
    manager = getattr(instance, field_name)
    return sorted(manager.values_list("pk", flat=True))


def _make_m2m_handler(field_name: str):
    before_attr = f"_audit_m2m_before_{field_name}"

    def _on_m2m_changed(
        sender: type[models.Model],
        instance: models.Model,
        action: str,
        reverse: bool,
        **kwargs: Any,
    ) -> None:
        if reverse or not instance.pk or getattr(instance, _RAW_SAVE_ATTR, False):
            return
        if action in {"pre_add", "pre_remove", "pre_clear"}:
            setattr(instance, before_attr, _current_m2m_ids(instance, field_name))
            return
        if action not in {"post_add", "post_remove", "post_clear"}:
            return

        before_ids: list[int] | None = getattr(instance, before_attr, None)
        setattr(instance, before_attr, None)
        if before_ids is None:
            return

        after_ids = _current_m2m_ids(instance, field_name)
        if before_ids == after_ids:
            return

        from .models import AuditLog

        last_log_id = getattr(instance, _LAST_LOG_ID_ATTR, None)
        last_log_action = getattr(instance, _LAST_LOG_ACTION_ATTR, None)

        if last_log_id is not None:
            entry = AuditLog.objects.filter(pk=last_log_id).first()
            if entry is not None:
                if last_log_action == "create" and not before_ids:
                    after = dict(entry.after or {})
                    after[field_name] = after_ids
                    changed = sorted(set(entry.changed_fields or []) | {field_name})
                    entry.after = after
                    entry.changed_fields = changed
                    entry.save(update_fields=["after", "changed_fields"])
                    setattr(instance, _LAST_LOG_ID_ATTR, None)
                    setattr(instance, _LAST_LOG_ACTION_ATTR, None)
                    return

                if last_log_action == "update":
                    before = dict(entry.before or {})
                    after = dict(entry.after or {})
                    if field_name not in before:
                        before[field_name] = before_ids
                    after[field_name] = after_ids
                    if before.get(field_name) == after.get(field_name):
                        before.pop(field_name, None)
                        after.pop(field_name, None)
                        changed = [
                            f for f in (entry.changed_fields or []) if f != field_name
                        ]
                        if not changed:
                            entry.delete()
                            setattr(instance, _LAST_LOG_ID_ATTR, None)
                            setattr(instance, _LAST_LOG_ACTION_ATTR, None)
                            return
                    else:
                        changed = sorted(set(entry.changed_fields or []) | {field_name})
                    entry.before = before
                    entry.after = after
                    entry.changed_fields = changed
                    entry.save(update_fields=["before", "after", "changed_fields"])
                    return

        entry = _build_audit_log_entry(
            instance=instance,
            action="update",
            before={field_name: before_ids},
            after={field_name: after_ids},
            changed_fields=[field_name],
        )
        entry.save()
        setattr(instance, _LAST_LOG_ID_ATTR, entry.pk)
        setattr(instance, _LAST_LOG_ACTION_ATTR, "update")

    return _on_m2m_changed


def _on_post_delete(sender: type[models.Model], instance: models.Model, **kwargs: Any) -> None:
    snapshot = _instance_snapshot(instance)
    entry = _build_audit_log_entry(
        instance=instance,
        action="delete",
        before=snapshot,
        after={},
        changed_fields=sorted(snapshot.keys()),
    )
    entry.save()


def connect_auditable_signals() -> None:
    """Connect pre/post save and post delete signals for every audited model."""

    for label in AUDITABLE_MODELS:
        try:
            model = apps.get_model(label)
        except LookupError:
            logger.warning("audit model not found", extra={"label": label})
            continue
        if model is None:
            continue
        dispatch_uid = f"auditoria-{label}"
        pre_save.connect(_on_pre_save, sender=model, dispatch_uid=f"{dispatch_uid}-pre")
        post_save.connect(_on_post_save, sender=model, dispatch_uid=f"{dispatch_uid}-post")
        post_delete.connect(
            _on_post_delete, sender=model, dispatch_uid=f"{dispatch_uid}-del"
        )

    for label, field_name in AUDITABLE_M2M_FIELDS:
        try:
            model = apps.get_model(label)
        except LookupError:
            logger.warning("audit m2m model not found", extra={"label": label})
            continue
        if model is None:
            continue
        through = getattr(model, field_name).through
        m2m_changed.connect(
            _make_m2m_handler(field_name),
            sender=through,
            dispatch_uid=f"auditoria-{label}-{field_name}-m2m",
            weak=False,
        )
