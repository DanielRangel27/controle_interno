"""Synchronize this node's database with the Supabase hub (LEGACY / DEPRECATED).

.. deprecated::
    Supabase is no longer the multi-node sync hub. Use ``backup_supabase`` for
    offline copies and keep ``SUPABASE_SYNC_ENABLED=false``. This command is
    kept for emergency/legacy use only.

Runs in parallel to ``sync_git`` and falls back to it when the hub is
unreachable (unless disabled). Examples::

    python manage.py sync_supabase                 # merge, record conflicts, push
    python manage.py sync_supabase --dry-run       # only report, change nothing
    python manage.py sync_supabase --resolve-all-local
    python manage.py sync_supabase --resolve-all-remote

See :mod:`core.services.sync_supabase` for the merge algorithm and its limits.
"""

from __future__ import annotations

import logging

from django.core.management.base import BaseCommand, CommandError

from core.services.sync_supabase import SupabaseSyncConfig, execute_supabase_sync

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "[DEPRECATED] Sincroniza o banco local com o hub Supabase. "
        "Prefira backup_supabase; mantenha SUPABASE_SYNC_ENABLED=false."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Apenas relata o que faria; não altera dados nem faz push.",
        )
        parser.add_argument(
            "--resolve-all-local",
            action="store_true",
            help="Resolve todos os conflitos mantendo a versão local.",
        )
        parser.add_argument(
            "--resolve-all-remote",
            action="store_true",
            help="Resolve todos os conflitos aplicando a versão remota.",
        )

    def handle(self, *args, **options) -> None:
        logger.warning(
            "DEPRECATED: sync_supabase invoked; prefer backup_supabase "
            "and set SUPABASE_SYNC_ENABLED=false"
        )
        self.stdout.write(
            self.style.WARNING(
                "[DEPRECATED] sync_supabase: use backup_supabase. "
                "Supabase não é mais hub de sincronização."
            )
        )
        config = SupabaseSyncConfig.from_settings()
        if not config.enabled:
            self.stdout.write(
                self.style.WARNING(
                    "SUPABASE_SYNC_ENABLED=false. Sincronização com o Supabase "
                    "desativada; nada foi feito."
                )
            )
            return

        if options["resolve_all_local"] and options["resolve_all_remote"]:
            raise CommandError(
                "Use apenas uma das opções: --resolve-all-local ou --resolve-all-remote."
            )

        prefer = None
        if options["resolve_all_local"]:
            prefer = "local"
        elif options["resolve_all_remote"]:
            prefer = "remote"

        result = execute_supabase_sync(
            config,
            apply=not options["dry_run"],
            prefer=prefer,
        )

        nodes = ", ".join(result.remote_nodes_seen) or "(nenhum)"
        if options["dry_run"]:
            self.stdout.write(
                self.style.WARNING(
                    f"[dry-run] Nós remotos vistos: {nodes}. Nada foi alterado."
                )
            )
            return

        if result.used_fallback_git:
            self.stdout.write(
                self.style.WARNING(
                    "Supabase indisponível: sincronização feita via Git (fallback). "
                    f"Aplicados: {result.applied}, conflitos: {result.conflicts}."
                )
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Sincronização com o Supabase concluída. Nós: {nodes}. "
                    f"Aplicados: {result.applied}, conflitos registrados: {result.conflicts}, "
                    f"auto-resolvidos: {result.auto_resolved}, "
                    f"fila pendente: {result.pending_outbox}."
                )
            )

        logger.info(
            "supabase sync completed",
            extra={
                "node_id": result.node_id,
                "applied": result.applied,
                "conflicts": result.conflicts,
                "auto_resolved": result.auto_resolved,
                "used_fallback_git": result.used_fallback_git,
                "pending_outbox": result.pending_outbox,
            },
        )
