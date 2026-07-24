"""Tests for the Supabase hub synchronization (``core.services.sync_supabase``).

The merge-by-business-key logic is exercised with hand-built records (no DB),
while the natural-key apply, the outbox and the Git fallback use the test
database and mocks instead of a real Supabase instance.
"""

from __future__ import annotations

import datetime as dt
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings

from core.services.sync_supabase import (
    SupabaseSyncConfig,
    apply_records_natural,
    build_merge_plan_by_key,
    enqueue_pending_changes,
    execute_supabase_sync,
    get_supabase_sync_status,
    mark_outbox_synced,
    pending_outbox_count,
    serialize_local_natural,
)


def _rec(model: str, **fields: object) -> dict[str, object]:
    return {"model": model, "fields": dict(fields)}


class BuildMergePlanByKeyTests(SimpleTestCase):
    def setUp(self) -> None:
        self.last_sync = dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.timezone.utc)
        self.older = "2026-05-01T00:00:00+00:00"
        self.newer = "2026-06-15T00:00:00+00:00"

    def test_record_only_remote_is_imported(self) -> None:
        remote = [_rec("geral.processogeral", numero_processo="1/26", ano=2026, atualizado_em=self.newer)]
        plan = build_merge_plan_by_key([], remote, "estacao-a", self.last_sync)
        self.assertEqual(len(plan.to_apply), 1)
        self.assertEqual(plan.conflicts, [])

    def test_identical_records_do_nothing(self) -> None:
        rec = _rec("geral.processogeral", numero_processo="1/26", ano=2026, atualizado_em=self.newer)
        plan = build_merge_plan_by_key([rec], [dict(rec)], "estacao-a", self.last_sync)
        self.assertEqual(plan.to_apply, [])
        self.assertEqual(plan.conflicts, [])

    def test_matched_by_business_key_ignoring_pk(self) -> None:
        # Same business key (numero+ano) but the records would have different
        # primary keys on each node. Only remote changed -> apply, not import.
        local = [_rec("geral.processogeral", numero_processo="7/26", ano=2026, observacoes="old", atualizado_em=self.older)]
        remote = [_rec("geral.processogeral", numero_processo="7/26", ano=2026, observacoes="new", atualizado_em=self.newer)]
        plan = build_merge_plan_by_key(local, remote, "estacao-a", self.last_sync)
        self.assertEqual(len(plan.to_apply), 1)
        self.assertEqual(plan.conflicts, [])

    def test_changed_only_locally_keeps_local(self) -> None:
        local = [_rec("geral.processogeral", numero_processo="8/26", ano=2026, observacoes="mine", atualizado_em=self.newer)]
        remote = [_rec("geral.processogeral", numero_processo="8/26", ano=2026, observacoes="old", atualizado_em=self.older)]
        plan = build_merge_plan_by_key(local, remote, "estacao-a", self.last_sync)
        self.assertEqual(plan.to_apply, [])
        self.assertEqual(plan.conflicts, [])

    def test_changed_on_both_sides_is_a_conflict(self) -> None:
        local = [_rec("geral.processogeral", numero_processo="9/26", ano=2026, observacoes="mine", atualizado_em=self.newer)]
        remote = [_rec("geral.processogeral", numero_processo="9/26", ano=2026, observacoes="theirs", atualizado_em=self.newer)]
        plan = build_merge_plan_by_key(local, remote, "estacao-a", self.last_sync)
        self.assertEqual(plan.to_apply, [])
        self.assertEqual(len(plan.conflicts), 1)
        self.assertEqual(plan.conflicts[0].remote_node, "estacao-a")

    def test_user_conflict_without_pk_does_not_raise(self) -> None:
        # Natural-key snapshots omit ``pk``; auth.User has neither nome nor
        # codigo — _describe must still build object_repr without KeyError.
        local = [
            _rec(
                "auth.user",
                username="admin",
                email="a@local",
                password="x",
            )
        ]
        remote = [
            _rec(
                "auth.user",
                username="admin",
                email="a@remote",
                password="y",
            )
        ]
        plan = build_merge_plan_by_key(local, remote, "estacao-a", self.last_sync)
        self.assertEqual(len(plan.conflicts), 1)
        self.assertEqual(plan.conflicts[0].object_repr, "admin")
        self.assertEqual(plan.conflicts[0].object_pk, "admin")

    def test_user_last_login_only_is_not_a_conflict(self) -> None:
        local = [
            _rec(
                "auth.user",
                username="admin",
                email="a@x",
                password="same",
                last_login="2026-06-01T10:00:00+00:00",
            )
        ]
        remote = [
            _rec(
                "auth.user",
                username="admin",
                email="a@x",
                password="same",
                last_login="2026-06-20T10:00:00+00:00",
            )
        ]
        plan = build_merge_plan_by_key(local, remote, "estacao-a", self.last_sync)
        self.assertEqual(plan.conflicts, [])
        self.assertEqual(plan.to_apply, [])

    def test_stale_divergence_keeps_local(self) -> None:
        local = [
            _rec(
                "geral.processogeral",
                numero_processo="9/26",
                ano=2026,
                observacoes="mine",
                atualizado_em=self.older,
            )
        ]
        remote = [
            _rec(
                "geral.processogeral",
                numero_processo="9/26",
                ano=2026,
                observacoes="theirs",
                atualizado_em=self.older,
            )
        ]
        plan = build_merge_plan_by_key(local, remote, "estacao-a", self.last_sync)
        self.assertEqual(plan.to_apply, [])
        self.assertEqual(plan.conflicts, [])

class NaturalKeyApplyTests(TestCase):
    def test_serialize_uses_natural_keys(self) -> None:
        from core.models import Procurador
        from geral.models import ProcessoGeral

        proc = Procurador.objects.create(nome="Dra. Ana")
        ProcessoGeral.objects.create(
            numero_processo="100/26", ano=2026, responsavel=proc
        )
        records = serialize_local_natural(["geral.ProcessoGeral"])
        self.assertEqual(len(records), 1)
        rec = records[0]
        # Natural primary key: no numeric pk; FK is serialized as a natural key.
        self.assertIsNone(rec.get("pk"))
        self.assertEqual(rec["fields"]["responsavel"], ["Dra. Ana"])

    def test_apply_matches_existing_by_business_key_without_duplicating(self) -> None:
        from core.models import Procurador
        from geral.models import ProcessoGeral

        proc = Procurador.objects.create(nome="Dra. Ana")
        ProcessoGeral.objects.create(
            numero_processo="200/26", ano=2026, responsavel=proc, observacoes="old"
        )

        # A realistic snapshot always carries criado_em/atualizado_em because
        # they are concrete fields; raw deserialization requires them.
        remote = [
            _rec(
                "geral.processogeral",
                numero_processo="200/26",
                ano=2026,
                responsavel=["Dra. Ana"],
                observacoes="new",
                situacao="andamento",
                criado_em="2026-06-01T00:00:00+00:00",
                atualizado_em="2026-06-15T00:00:00+00:00",
            )
        ]
        applied = apply_records_natural(remote, list(settings.SUPABASE_SYNC_MODELS))
        self.assertEqual(applied, 1)
        # No duplicate: still a single process, updated in place.
        self.assertEqual(ProcessoGeral.objects.filter(numero_processo="200/26").count(), 1)
        self.assertEqual(
            ProcessoGeral.objects.get(numero_processo="200/26").observacoes, "new"
        )


class OutboxTests(TestCase):
    def _config(self) -> SupabaseSyncConfig:
        return SupabaseSyncConfig.from_settings()

    def test_enqueue_and_mark_synced(self) -> None:
        from core.models import Procurador, SyncOutbox

        Procurador.objects.create(nome="Dra. Bia")
        config = self._config()
        created = enqueue_pending_changes(config, last_sync_at=None)
        self.assertGreaterEqual(created, 1)
        self.assertGreaterEqual(pending_outbox_count(), 1)

        # Enqueuing again does not duplicate pending rows for the same object.
        again = enqueue_pending_changes(config, last_sync_at=None)
        self.assertEqual(again, 0)

        marked = mark_outbox_synced(config)
        self.assertGreaterEqual(marked, 1)
        self.assertEqual(pending_outbox_count(), 0)
        self.assertTrue(SyncOutbox.objects.filter(synced_at__isnull=False).exists())


class StatusTests(TestCase):
    @override_settings(
        SUPABASE_SYNC_ENABLED=True,
        SUPABASE_DB_URL="postgresql://u:p@localhost:5432/db",
        SUPABASE_SYNC_INTERVAL_SECONDS=30,
    )
    def test_status_reports_settings(self) -> None:
        status = get_supabase_sync_status()
        self.assertTrue(status.enabled)
        self.assertTrue(status.configured)
        self.assertEqual(status.interval_seconds, 30)


class FallbackTests(TestCase):
    @override_settings(
        SUPABASE_SYNC_ENABLED=True,
        SUPABASE_DB_URL="postgresql://u:p@localhost:5432/db",
        SUPABASE_SYNC_FALLBACK_GIT=True,
    )
    def test_connection_failure_falls_back_to_git(self) -> None:
        from core.services.sync_git import SyncResult

        fake_git = SyncResult(
            node_id="node",
            network_offline=True,
            applied=3,
            conflicts=1,
            auto_resolved=0,
            pushed=False,
            committed=False,
            remote_nodes_seen=["estacao-a"],
        )
        config = SupabaseSyncConfig.from_settings()
        with patch(
            "core.services.sync_supabase._connect", side_effect=OSError("no route")
        ), patch(
            "core.services.sync_supabase.execute_git_sync", return_value=fake_git
        ):
            result = execute_supabase_sync(config)
        self.assertTrue(result.used_fallback_git)
        self.assertEqual(result.applied, 3)

    @override_settings(
        SUPABASE_SYNC_ENABLED=True,
        SUPABASE_DB_URL="postgresql://u:p@localhost:5432/db",
        SUPABASE_SYNC_FALLBACK_GIT=False,
    )
    def test_connection_failure_without_fallback_raises(self) -> None:
        from django.core.management.base import CommandError

        config = SupabaseSyncConfig.from_settings()
        with patch(
            "core.services.sync_supabase._connect", side_effect=OSError("no route")
        ):
            with self.assertRaises(CommandError):
                execute_supabase_sync(config)


class AutoSyncLoopTests(TestCase):
    def tearDown(self) -> None:
        from core.services.supabase_auto_sync import reset_auto_sync_state

        reset_auto_sync_state()
        super().tearDown()

    @override_settings(SUPABASE_SYNC_ENABLED=False, SUPABASE_DB_URL="")
    def test_disabled_does_not_start(self) -> None:
        from core.services import supabase_auto_sync as auto

        auto.reset_auto_sync_state()
        self.assertFalse(auto.start_auto_sync())
        self.assertFalse(auto.is_auto_sync_running())

    @override_settings(
        SUPABASE_SYNC_ENABLED=True,
        SUPABASE_DB_URL="postgresql://u:p@localhost:5432/db",
        SUPABASE_SYNC_INTERVAL_SECONDS=5,
    )
    def test_start_is_idempotent(self) -> None:
        from core.services import supabase_auto_sync as auto

        auto.reset_auto_sync_state()
        with patch.object(auto, "_should_start", return_value=True), patch.object(
            auto, "_run_once"
        ):
            self.assertTrue(auto.start_auto_sync())
            self.assertTrue(auto.is_auto_sync_running())
            self.assertFalse(auto.start_auto_sync())
            auto.stop_auto_sync()
        self.assertFalse(auto.is_auto_sync_running())

    @override_settings(
        SUPABASE_SYNC_ENABLED=True,
        SUPABASE_DB_URL="postgresql://u:p@localhost:5432/db",
    )
    def test_should_start_skips_management_commands(self) -> None:
        from core.services import supabase_auto_sync as auto

        with patch.object(auto, "_management_command", return_value="migrate"):
            self.assertFalse(auto._should_start())
