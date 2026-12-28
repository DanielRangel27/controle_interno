"""Manually restore a Supabase offline backup (never runs on the normal path).

Requires an explicit ``--confirm-restore`` to apply into the current database.
Prefer ``--dump-file`` / a disposable copy for validation. Examples::

    python manage.py restore_supabase_backup --list
    python manage.py restore_supabase_backup --backup-id 12 --dry-run
    python manage.py restore_supabase_backup --backup-id 12 --dump-file copy.json
    python manage.py restore_supabase_backup --backup-id 12 --confirm-restore
"""

from __future__ import annotations

import logging
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core.services.supabase_backup import (
    SupabaseBackupConfig,
    execute_supabase_restore,
    list_backups,
)

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Restaura manualmente um backup do Supabase. "
        "Exige --confirm-restore para alterar o banco atual."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--list",
            action="store_true",
            help="Lista os backups remotos mais recentes e sai.",
        )
        parser.add_argument(
            "--backup-id",
            type=int,
            default=None,
            help="ID da linha em supabase_backups a restaurar.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Baixa e inspeciona o payload; não aplica no banco.",
        )
        parser.add_argument(
            "--dump-file",
            type=str,
            default="",
            help="Grava o JSON do backup em arquivo (cópia) sem exigir apply.",
        )
        parser.add_argument(
            "--confirm-restore",
            action="store_true",
            help="Confirma explicitamente a aplicação no banco atual.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=30,
            help="Quantidade máxima de linhas ao listar (padrão: 30).",
        )

    def handle(self, *args, **options) -> None:
        config = SupabaseBackupConfig.from_settings()
        if not config.db_url:
            raise CommandError("SUPABASE_DB_URL não configurado no .env.")

        if options["list"]:
            self._list_backups(config, limit=int(options["limit"]))
            return

        backup_id = options["backup_id"]
        if backup_id is None:
            raise CommandError("Informe --backup-id ou use --list.")

        dump_raw = str(options["dump_file"] or "").strip()
        dump_path = Path(dump_raw) if dump_raw else None
        dry_run = bool(options["dry_run"])
        confirm = bool(options["confirm_restore"])

        if not dry_run and not confirm and dump_path is None:
            raise CommandError(
                "Operação recusada. Use --dry-run, --dump-file PATH e/ou "
                "--confirm-restore (nunca restaura no vivo sem confirmação)."
            )

        # Dump-only: fetch + write file, do not apply.
        apply_confirm = confirm and not dry_run
        result = execute_supabase_restore(
            config,
            backup_id=int(backup_id),
            confirm=apply_confirm,
            dry_run=dry_run or (dump_path is not None and not confirm),
            dump_path=dump_path,
        )

        if result.dump_path is not None:
            self.stdout.write(
                self.style.SUCCESS(f"Cópia JSON gravada em: {result.dump_path}")
            )

        if result.dry_run and not confirm:
            self.stdout.write(
                self.style.WARNING(
                    f"[dry-run] Backup id={result.backup_id} "
                    f"(hash={result.fingerprint[:12]}…, "
                    f"registros={result.record_count}). Nada aplicado no banco."
                )
            )
            return

        self.stdout.write(
            self.style.SUCCESS(
                f"Restauração aplicada: backup id={result.backup_id}, "
                f"registros no payload={result.record_count}, "
                f"aplicados={result.applied}."
            )
        )
        logger.warning(
            "restore_supabase_backup applied",
            extra={
                "backup_id": result.backup_id,
                "applied": result.applied,
                "fingerprint": result.fingerprint,
            },
        )

    def _list_backups(self, config: SupabaseBackupConfig, *, limit: int) -> None:
        rows = list_backups(config, limit=limit)

        if not rows:
            self.stdout.write("Nenhum backup encontrado em supabase_backups.")
            return

        self.stdout.write("id\tcreated_at\tnode_id\trecords\thash")
        for row in rows:
            created = row.created_at.isoformat() if row.created_at else "-"
            self.stdout.write(
                f"{row.id}\t{created}\t{row.node_id}\t"
                f"{row.record_count}\t{row.fingerprint[:16]}"
            )
