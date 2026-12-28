"""Upload an offline business-data backup to Supabase (write-only).

Skips the network round-trip when the local payload hash matches the last
successful upload. Does not include ``auth.User``. Examples::

    python manage.py backup_supabase --dry-run
    python manage.py backup_supabase
"""

from __future__ import annotations

import logging

from django.core.management.base import BaseCommand

from core.services.supabase_backup import SupabaseBackupConfig, execute_supabase_backup

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Envia backup offline dos dados de negócio ao Supabase "
        "(só se o hash local mudou; sem auth.User)."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Serializa e compara o hash; não conecta nem envia nada.",
        )

    def handle(self, *args, **options) -> None:
        config = SupabaseBackupConfig.from_settings()
        dry_run = bool(options["dry_run"])

        if not config.enabled and not dry_run:
            self.stdout.write(
                self.style.WARNING(
                    "SUPABASE_BACKUP_ENABLED=false. Nada foi enviado. "
                    "Use --dry-run para validar o payload localmente."
                )
            )
            return

        result = execute_supabase_backup(config, dry_run=dry_run)

        if result.skipped_unchanged:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Nada mudou desde o último backup (hash={result.fingerprint[:12]}…). "
                    f"Registros: {result.record_count}. Upload omitido."
                )
            )
            return

        if result.dry_run:
            self.stdout.write(
                self.style.WARNING(
                    f"[dry-run] Enviaria backup novo (hash={result.fingerprint[:12]}…, "
                    f"registros={result.record_count}). Nada foi enviado."
                )
            )
            return

        self.stdout.write(
            self.style.SUCCESS(
                f"Backup enviado (id={result.remote_id}, "
                f"hash={result.fingerprint[:12]}…, registros={result.record_count}, "
                f"pruned={result.pruned})."
            )
        )
        logger.info(
            "backup_supabase completed",
            extra={
                "remote_id": result.remote_id,
                "fingerprint": result.fingerprint,
                "record_count": result.record_count,
                "pruned": result.pruned,
            },
        )
