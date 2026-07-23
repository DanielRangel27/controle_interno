"""Tests for the database engine helpers and the ``migrate_db_engine`` command.

These run entirely on SQLite (the test database) so they need no PostgreSQL
server. They cover the helper detection, the dry-run report, the safety guards
and the target-config builder.
"""

from __future__ import annotations

import importlib.util
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from core.management.commands.migrate_db_engine import Command
from core.services.db import get_engine, is_postgres, is_sqlite, sqlite_path

_HAS_PSYCOPG = importlib.util.find_spec("psycopg") is not None


class DbHelpersTests(TestCase):
    def test_detects_sqlite_under_tests(self) -> None:
        self.assertEqual(get_engine(), "sqlite")
        self.assertTrue(is_sqlite())
        self.assertFalse(is_postgres())

    def test_sqlite_path_returns_none_for_memory_or_file(self) -> None:
        # Under tests the NAME may be ":memory:"; the helper must not raise.
        path = sqlite_path()
        self.assertTrue(path is None or str(path))


class MigrateDbEngineGuardsTests(TestCase):
    def test_same_engine_is_rejected(self) -> None:
        with self.assertRaises(CommandError):
            call_command("migrate_db_engine", source="sqlite", target="sqlite")

    def test_source_must_match_active_engine(self) -> None:
        # Active engine is sqlite under tests; declaring postgres as source fails.
        with self.assertRaises(CommandError):
            call_command("migrate_db_engine", source="postgres", target="sqlite")

    def test_dry_run_reports_counts_and_changes_nothing(self) -> None:
        from core.models import Procurador

        Procurador.objects.create(nome="Dra. Teste")
        out = StringIO()
        call_command("migrate_db_engine", "--dry-run", stdout=out)
        text = out.getvalue()
        self.assertIn("core.Procurador", text)
        self.assertIn("[dry-run]", text)
        # Nothing was created or removed.
        self.assertEqual(Procurador.objects.count(), 1)


class TargetConfigTests(TestCase):
    @override_settings()
    def test_build_postgres_target_from_env(self) -> None:
        import os
        from unittest.mock import patch

        env = {
            "DB_NAME": "controle_interno",
            "DB_HOST": "db.example.com",
            "DB_USER": "app",
            "DB_PASSWORD": "secret",
            "DB_PORT": "6543",
            "DB_SSLMODE": "require",
        }
        with patch.dict(os.environ, env, clear=False):
            config = Command()._build_target_config("postgres")
        self.assertEqual(config["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(config["NAME"], "controle_interno")
        self.assertEqual(config["HOST"], "db.example.com")
        self.assertEqual(config["PORT"], "6543")
        self.assertEqual(config["OPTIONS"]["sslmode"], "require")

    def test_build_sqlite_target(self) -> None:
        config = Command()._build_target_config("sqlite")
        self.assertEqual(config["ENGINE"], "django.db.backends.sqlite3")
        self.assertTrue(str(config["NAME"]).endswith(".sqlite3"))
