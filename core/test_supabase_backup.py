"""Tests for offline Supabase backup (``core.services.supabase_backup``).

Network I/O is mocked. Restoration is exercised against the Django test
database (a disposable copy), never against a live production database.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from core.services.supabase_backup import (
    SupabaseBackupConfig,
    apply_backup_records,
    assert_no_auth_user,
    build_backup_payload,
    execute_supabase_backup,
    execute_supabase_restore,
    write_backup_state,
)


class BackupPayloadTests(TestCase):
    def test_snapshot_excludes_auth_user(self) -> None:
        User = get_user_model()
        User.objects.create_user(username="admin", password="secret-not-in-backup")
        from core.models import Procurador

        Procurador.objects.create(nome="Dra. Backup")

        models = list(settings.SUPABASE_BACKUP_MODELS)
        self.assertNotIn("auth.User", models)

        records, fingerprint = build_backup_payload(models)
        self.assertTrue(fingerprint)
        assert_no_auth_user(records)
        for record in records:
            self.assertNotEqual(str(record["model"]).lower(), "auth.user")
            fields = record.get("fields") or {}
            self.assertNotIn("password", fields)

    def test_config_rejects_auth_user_in_models(self) -> None:
        with override_settings(
            SUPABASE_BACKUP_MODELS=["auth.User", "core.Procurador"],
        ):
            with self.assertRaises(CommandError):
                SupabaseBackupConfig.from_settings()


class HashSkipAndDryRunTests(TestCase):
    def setUp(self) -> None:
        from core.models import Procurador

        Procurador.objects.create(nome="Dra. Hash")
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)

    def _config(self, *, enabled: bool = True) -> SupabaseBackupConfig:
        return SupabaseBackupConfig(
            enabled=enabled,
            db_url="postgresql://u:p@localhost:5432/db",
            retention=30,
            node_id="test-node",
            models=list(settings.SUPABASE_BACKUP_MODELS),
            state_file=Path(self._tmpdir.name) / ".supabase_backup_state.json",
        )

    def test_unchanged_hash_skips_upload_without_connecting(self) -> None:
        config = self._config()
        records, fingerprint = build_backup_payload(config.models)
        write_backup_state(
            config,
            fingerprint=fingerprint,
            remote_id=1,
            record_count=len(records),
        )

        with patch(
            "core.services.supabase_backup._connect",
            side_effect=AssertionError("must not connect when hash unchanged"),
        ) as connect_mock:
            result = execute_supabase_backup(config, dry_run=False)

        self.assertTrue(result.skipped_unchanged)
        self.assertFalse(result.uploaded)
        self.assertEqual(result.fingerprint, fingerprint)
        connect_mock.assert_not_called()

    def test_dry_run_does_not_connect_or_write_state(self) -> None:
        config = self._config(enabled=True)

        with patch(
            "core.services.supabase_backup._connect",
            side_effect=AssertionError("dry-run must not connect"),
        ) as connect_mock:
            result = execute_supabase_backup(config, dry_run=True)

        self.assertTrue(result.dry_run)
        self.assertFalse(result.uploaded)
        self.assertFalse(result.skipped_unchanged)
        self.assertFalse(config.state_file.exists())
        connect_mock.assert_not_called()

    def test_upload_writes_state_and_prunes(self) -> None:
        config = self._config(enabled=True)

        fake_conn = MagicMock()
        with patch(
            "core.services.supabase_backup._connect", return_value=fake_conn
        ), patch(
            "core.services.supabase_backup.verify_backup_table_exists"
        ) as verify_table, patch(
            "core.services.supabase_backup.insert_backup", return_value=42
        ) as insert_backup, patch(
            "core.services.supabase_backup.prune_old_backups", return_value=2
        ) as prune:
            result = execute_supabase_backup(config, dry_run=False)

        self.assertTrue(result.uploaded)
        self.assertEqual(result.remote_id, 42)
        self.assertEqual(result.pruned, 2)
        verify_table.assert_called_once_with(fake_conn)
        insert_backup.assert_called_once()
        prune.assert_called_once_with(fake_conn, retention=30)
        fake_conn.close.assert_called_once()
        state = json.loads(config.state_file.read_text(encoding="utf-8"))
        self.assertEqual(state["last_hash"], result.fingerprint)
        self.assertEqual(state["last_remote_id"], 42)

    def test_missing_backup_table_raises_clear_error_without_insert(self) -> None:
        from core.services.supabase_backup import verify_backup_table_exists

        fake_conn = MagicMock()
        cursor = fake_conn.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (None,)

        with self.assertRaises(CommandError) as ctx:
            verify_backup_table_exists(fake_conn)

        self.assertIn("supabase_backup_rls.sql", str(ctx.exception))


class RestoreCopyTests(TestCase):
    def test_restore_requires_explicit_confirmation(self) -> None:
        config = SupabaseBackupConfig(
            enabled=False,
            db_url="postgresql://u:p@localhost:5432/db",
            retention=30,
            node_id="test-node",
            models=list(settings.SUPABASE_BACKUP_MODELS),
            state_file=Path(settings.BASE_DIR) / ".unused_backup_state.json",
        )
        fake_conn = MagicMock()
        from core.services.supabase_backup import RemoteBackupInfo

        info = RemoteBackupInfo(
            id=7,
            node_id="node",
            fingerprint="abc",
            record_count=1,
            created_at=timezone.now(),
        )
        records = [
            {
                "model": "core.procurador",
                "fields": {
                    "nome": "Dra. Restore",
                    "criado_em": "2026-01-01T00:00:00+00:00",
                    "atualizado_em": "2026-01-01T00:00:00+00:00",
                },
            }
        ]

        with patch(
            "core.services.supabase_backup._connect", return_value=fake_conn
        ), patch(
            "core.services.supabase_backup.fetch_remote_backup",
            return_value=(info, records),
        ):
            with self.assertRaises(CommandError) as ctx:
                execute_supabase_restore(config, backup_id=7, confirm=False, dry_run=False)
        self.assertIn("confirm", str(ctx.exception).lower())

    def test_restore_into_copy_via_dump_and_apply(self) -> None:
        """Simulate restore-to-copy: dump JSON then apply into the test DB."""

        from core.models import Procurador

        with tempfile.TemporaryDirectory() as tmp:
            dump_path = Path(tmp) / "copy.json"
            records = [
                {
                    "model": "core.procurador",
                    "fields": {
                        "nome": "Dra. Copia",
                        "modulo": "ambos",
                        "ativo": True,
                        "criado_em": "2026-01-01T00:00:00+00:00",
                        "atualizado_em": "2026-01-01T00:00:00+00:00",
                    },
                }
            ]
            dump_path.write_text(
                json.dumps(records, ensure_ascii=False), encoding="utf-8"
            )

            self.assertFalse(Procurador.objects.filter(nome="Dra. Copia").exists())
            applied = apply_backup_records(
                json.loads(dump_path.read_text(encoding="utf-8")),
                list(settings.SUPABASE_BACKUP_MODELS),
            )
            self.assertEqual(applied, 1)
            self.assertTrue(Procurador.objects.filter(nome="Dra. Copia").exists())

    def test_restore_dry_run_does_not_apply(self) -> None:
        from core.models import Procurador
        from core.services.supabase_backup import RemoteBackupInfo

        before = Procurador.objects.count()
        config = SupabaseBackupConfig(
            enabled=False,
            db_url="postgresql://u:p@localhost:5432/db",
            retention=30,
            node_id="test-node",
            models=list(settings.SUPABASE_BACKUP_MODELS),
            state_file=Path(settings.BASE_DIR) / ".unused_backup_state.json",
        )
        info = RemoteBackupInfo(
            id=9,
            node_id="node",
            fingerprint="def",
            record_count=1,
            created_at=timezone.now(),
        )
        records = [
            {
                "model": "core.procurador",
                "fields": {
                    "nome": "Dra. Dry",
                    "criado_em": "2026-01-01T00:00:00+00:00",
                    "atualizado_em": "2026-01-01T00:00:00+00:00",
                },
            }
        ]
        fake_conn = MagicMock()
        with patch(
            "core.services.supabase_backup._connect", return_value=fake_conn
        ), patch(
            "core.services.supabase_backup.fetch_remote_backup",
            return_value=(info, records),
        ), patch(
            "core.services.supabase_backup.apply_records_natural"
        ) as apply_mock:
            result = execute_supabase_restore(
                config, backup_id=9, confirm=False, dry_run=True
            )

        self.assertTrue(result.dry_run)
        self.assertEqual(result.applied, 0)
        apply_mock.assert_not_called()
        self.assertEqual(Procurador.objects.count(), before)
        fake_conn.close.assert_called_once()


class BackupCommandTests(TestCase):
    def test_command_dry_run_when_disabled(self) -> None:
        from core.models import Procurador

        Procurador.objects.create(nome="Dra. Cmd")
        with override_settings(SUPABASE_BACKUP_ENABLED=False):
            call_command("backup_supabase", dry_run=True)


class AssertNoAuthUserUnitTests(SimpleTestCase):
    def test_raises_on_auth_user_record(self) -> None:
        with self.assertRaises(CommandError):
            assert_no_auth_user(
                [{"model": "auth.user", "fields": {"username": "x", "password": "hash"}}]
            )
