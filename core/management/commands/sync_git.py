"""Synchronize this node's database with the other nodes over Git.

Run::

    python manage.py sync_git                 # merge, record conflicts, push
    python manage.py sync_git --dry-run       # only report, change nothing
    python manage.py sync_git --resolve-all-local
    python manage.py sync_git --resolve-all-remote

See :mod:`core.services.sync_git` for the merge algorithm and its limits.
"""

from __future__ import annotations

import logging

from django.core.management.base import BaseCommand, CommandError

from core.services.git_backup import GitError
from core.services.sync_git import SyncConfig, execute_sync

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Sincroniza o banco local com os outros nós via repositório Git."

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
        if options["resolve_all_local"] and options["resolve_all_remote"]:
            raise CommandError(
                "Use apenas uma das opções: --resolve-all-local ou --resolve-all-remote."
            )

        prefer = None
        if options["resolve_all_local"]:
            prefer = "local"
        elif options["resolve_all_remote"]:
            prefer = "remote"

        config = SyncConfig.from_settings()
        try:
            result = execute_sync(
                config,
                apply=not options["dry_run"],
                prefer=prefer,
            )
        except GitError as exc:
            logger.error("sync git command failed: %s", exc)
            raise CommandError(str(exc)) from exc

        nodes = ", ".join(result.remote_nodes_seen) or "(nenhum)"
        if options["dry_run"]:
            self.stdout.write(self.style.WARNING(
                f"[dry-run] Nós remotos vistos: {nodes}. Nada foi alterado."
            ))
            return

        if result.network_offline:
            self.stdout.write(self.style.WARNING(
                f"Sincronização local concluída sem conexão. "
                f"Aplicados: {result.applied}, conflitos: {result.conflicts}. "
                "O envio ao remoto ocorrerá quando a internet voltar."
            ))
        else:
            self.stdout.write(self.style.SUCCESS(
                f"Sincronização concluída. Nós: {nodes}. "
                f"Aplicados: {result.applied}, conflitos registrados: {result.conflicts}, "
                f"auto-resolvidos: {result.auto_resolved}, "
                f"push: {'sim' if result.pushed else 'não'}."
            ))

        logger.info(
            "sync completed",
            extra={
                "node_id": result.node_id,
                "applied": result.applied,
                "conflicts": result.conflicts,
                "auto_resolved": result.auto_resolved,
                "pushed": result.pushed,
                "network_offline": result.network_offline,
            },
        )
