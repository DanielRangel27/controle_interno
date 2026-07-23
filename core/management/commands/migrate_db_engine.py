"""Migrate all data between database engines (SQLite <-> PostgreSQL/Supabase).

This command never touches production data destructively: it reads from the
currently active database (the ``default`` connection) and writes into a target
connection built on the fly from the ``DB_*`` environment variables. The source
database is left intact so a rollback is always a matter of pointing
``DB_ENGINE`` back to it.

Typical use (SQLite -> Postgres/Supabase)::

    # 1. keep DB_ENGINE=sqlite, set DB_HOST/DB_NAME/DB_USER/DB_PASSWORD to the
    #    Postgres/Supabase target in the .env
    python manage.py migrate_db_engine --dry-run
    python manage.py migrate_db_engine --source sqlite --target postgres
    # 2. only after the counts match, flip DB_ENGINE=postgres in the .env

The flow: snapshot the source with ``dumpdata`` (natural keys), run ``migrate``
on the empty target, ``loaddata`` into it, then compare per-model counts.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

logger = logging.getLogger(__name__)

# Same infrastructure tables excluded by the Git backup dump: they are rebuilt
# by ``migrate`` on the target and resolved via natural keys on load.
_DUMP_EXCLUDES = (
    "contenttypes",
    "auth.permission",
    "admin.logentry",
    "sessions.session",
)

# Models whose counts are compared after the migration as a sanity check.
_VALIDATED_MODELS = (
    "auth.User",
    "core.Procurador",
    "core.Setor",
    "core.Assunto",
    "core.TipoParecer",
    "fazendaria.ProcessoFazendaria",
    "geral.ProcessoGeral",
    "auditoria.AuditLog",
)

_TARGET_ALIAS = "migration_target"


class Command(BaseCommand):
    help = "Migra todos os dados entre motores de banco (SQLite <-> PostgreSQL)."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--source",
            choices=["sqlite", "postgres"],
            default="sqlite",
            help="Motor de origem (o banco ativo atual). Padrão: sqlite.",
        )
        parser.add_argument(
            "--target",
            choices=["sqlite", "postgres"],
            default="postgres",
            help="Motor de destino. Padrão: postgres.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Apenas conta os registros da origem; não altera nada.",
        )
        parser.add_argument(
            "--no-backup",
            action="store_true",
            help="Não copiar o db.sqlite3 para backups_local/ antes de migrar.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Prossegue mesmo que o destino já contenha dados.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        from core.services.db import get_engine

        source = options["source"]
        target = options["target"]
        if source == target:
            raise CommandError("Origem e destino não podem ser o mesmo motor.")

        active = get_engine()
        if active != source:
            raise CommandError(
                f"O banco ativo é '{active}', mas --source é '{source}'. "
                "Ajuste DB_ENGINE no .env para que a origem seja o banco ativo."
            )

        self._report_source_counts()

        if options["dry_run"]:
            self.stdout.write(
                self.style.WARNING("[dry-run] Nenhuma alteração feita.")
            )
            return

        if source == "sqlite" and not options["no_backup"]:
            self._backup_sqlite()

        target_config = self._build_target_config(target)
        connections.databases[_TARGET_ALIAS] = target_config
        try:
            self._check_target_connectivity()
            self._ensure_target_empty(force=options["force"])
            dump_path = self._dump_source()
            try:
                self.stdout.write("Aplicando migrations no destino...")
                call_command(
                    "migrate", database=_TARGET_ALIAS, interactive=False, verbosity=1
                )
                self.stdout.write("Carregando dados no destino...")
                call_command("loaddata", str(dump_path), database=_TARGET_ALIAS)
            finally:
                self._cleanup_dump(dump_path)
            self._validate_counts()
        finally:
            connections[_TARGET_ALIAS].close()
            connections.databases.pop(_TARGET_ALIAS, None)

        self.stdout.write(
            self.style.SUCCESS(
                f"Migração {source} -> {target} concluída. "
                "A origem foi preservada. Ajuste DB_ENGINE no .env para usar o destino."
            )
        )

    # ---------------------------------------------------------------- helpers

    def _build_target_config(self, target: str) -> dict[str, Any]:
        if target == "postgres":
            name = os.getenv("DB_NAME", "controle_interno")
            host = os.getenv("DB_HOST", "127.0.0.1")
            if not name or not host:
                raise CommandError(
                    "Configure DB_NAME e DB_HOST (e demais DB_*) no .env para o "
                    "destino PostgreSQL."
                )
            return {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": name,
                "USER": os.getenv("DB_USER", "postgres"),
                "PASSWORD": os.getenv("DB_PASSWORD", ""),
                "HOST": host,
                "PORT": os.getenv("DB_PORT", "5432"),
                "CONN_MAX_AGE": 0,
                "OPTIONS": {
                    "sslmode": os.getenv("DB_SSLMODE", "prefer"),
                    "connect_timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "10")),
                },
                "TIME_ZONE": None,
                "AUTOCOMMIT": True,
                "ATOMIC_REQUESTS": False,
            }
        # target == sqlite (rollback direction)
        sqlite_target = os.getenv(
            "DB_SQLITE_TARGET", str(settings.BASE_DIR / "db.sqlite3")
        )
        return {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": sqlite_target,
            "OPTIONS": {"timeout": 20},
            "CONN_MAX_AGE": 0,
            "TIME_ZONE": None,
            "AUTOCOMMIT": True,
            "ATOMIC_REQUESTS": False,
        }

    def _check_target_connectivity(self) -> None:
        try:
            connections[_TARGET_ALIAS].ensure_connection()
        except Exception as exc:  # noqa: BLE001 - surface a clear message
            raise CommandError(
                f"Não foi possível conectar ao banco de destino: {exc}"
            ) from exc

    def _ensure_target_empty(self, *, force: bool) -> None:
        """Warn/abort if the target already has business data."""

        from django.apps import apps
        from django.db.utils import ProgrammingError, OperationalError

        for label in ("fazendaria.ProcessoFazendaria", "geral.ProcessoGeral"):
            model = apps.get_model(label)
            try:
                count = model.objects.using(_TARGET_ALIAS).count()
            except (ProgrammingError, OperationalError):
                # Table does not exist yet: target is effectively empty.
                return
            if count and not force:
                raise CommandError(
                    f"O destino já contém {count} registros em {label}. "
                    "Use --force para prosseguir mesmo assim (pode duplicar dados)."
                )

    def _dump_source(self) -> Path:
        self.stdout.write("Gerando snapshot da origem (dumpdata)...")
        fd, tmp_name = tempfile.mkstemp(suffix=".json", prefix="migrate_db_")
        os.close(fd)
        dump_path = Path(tmp_name)
        excludes: list[str] = []
        for item in _DUMP_EXCLUDES:
            excludes.extend(["--exclude", item])
        with open(dump_path, "w", encoding="utf-8") as fh:
            call_command(
                "dumpdata",
                "--natural-foreign",
                "--natural-primary",
                *excludes,
                stdout=fh,
            )
        return dump_path

    def _cleanup_dump(self, dump_path: Path) -> None:
        try:
            dump_path.unlink(missing_ok=True)
        except OSError:  # pragma: no cover - best effort
            logger.warning("could not remove temp dump", extra={"path": str(dump_path)})

    def _report_source_counts(self) -> None:
        from django.apps import apps

        self.stdout.write("Contagem de registros na origem:")
        for label in _VALIDATED_MODELS:
            try:
                model = apps.get_model(label)
                count = model.objects.count()
            except Exception:  # noqa: BLE001 - some models may be absent
                count = -1
            shown = "(indisponível)" if count < 0 else str(count)
            self.stdout.write(f"  {label}: {shown}")

    def _validate_counts(self) -> None:
        from django.apps import apps

        self.stdout.write("Validando contagens (origem vs destino):")
        mismatches: list[str] = []
        for label in _VALIDATED_MODELS:
            try:
                model = apps.get_model(label)
            except LookupError:
                continue
            try:
                src = model.objects.count()
                dst = model.objects.using(_TARGET_ALIAS).count()
            except Exception:  # noqa: BLE001
                continue
            flag = "OK" if src == dst else "DIVERGENTE"
            if src != dst:
                mismatches.append(f"{label} (origem={src}, destino={dst})")
            self.stdout.write(f"  {label}: origem={src} destino={dst} [{flag}]")

        if mismatches:
            self.stdout.write(
                self.style.ERROR(
                    "Atenção: contagens divergentes em: " + ", ".join(mismatches)
                )
            )
        else:
            self.stdout.write(self.style.SUCCESS("Todas as contagens conferem."))

    def _backup_sqlite(self) -> None:
        from core.services.db import sqlite_path

        src = sqlite_path()
        if src is None or not src.exists():
            return
        safety_dir = settings.BASE_DIR / "backups_local"
        safety_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
        dest = safety_dir / f"db-pre-migrate-{stamp}.sqlite3"
        shutil.copy2(src, dest)
        self.stdout.write(f"Backup de segurança criado em: {dest}")
