"""Push a database backup to a private Git repository.

Run::

    python manage.py backup_git

What the command does:

1. Clones the configured remote (``BACKUP_GIT_REMOTE``) into ``BACKUP_GIT_DIR``
   on the first run, or runs ``git pull`` on subsequent runs.
2. Writes ``backups/db-YYYY-MM-DD-HHMMSS.json`` with ``manage.py dumpdata`` and
   replaces ``db.sqlite3`` with a binary copy of the live database.
3. If nothing changed since the last run, exits cleanly without creating an
   empty commit. Otherwise commits and pushes to the configured branch.

When the network is unreachable (DNS failure, no route to host), the command
falls back to "offline mode": it still creates the local commit so nothing is
lost, marks the result as ``network_offline=True`` and skips the push. The
next successful run will push any backlog of pending commits automatically.

The transport logic lives in :mod:`core.services.git_backup`; this module is a
thin management-command wrapper that also re-exports the public names for
backwards compatibility with existing imports and tests.
"""

from __future__ import annotations

import logging

from django.core.management.base import BaseCommand, CommandError

from core.services.git_backup import (
    BackupConfig,
    BackupResult,
    GitError,
    copy_sqlite,
    count_unpushed_commits,
    ensure_repo,
    execute_backup,
    is_auth_error,
    is_network_error,
    run_git,
    write_dump,
)

__all__ = [
    "BackupConfig",
    "BackupResult",
    "GitError",
    "copy_sqlite",
    "count_unpushed_commits",
    "ensure_repo",
    "execute_backup",
    "is_auth_error",
    "is_network_error",
    "run_git",
    "write_dump",
    "Command",
]

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Faz dump do banco e envia para o repositório Git privado configurado."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--no-push",
            action="store_true",
            help="Faz commit local mas não envia para o remoto (útil para testes).",
        )

    def handle(self, *args, **options) -> None:
        config = BackupConfig.from_settings()
        no_push = options["no_push"]
        try:
            result = execute_backup(config, no_push=no_push)
        except GitError as exc:
            logger.error("git command failed: %s", exc)
            raise CommandError(str(exc)) from exc

        if not result.committed and not result.network_offline:
            self.stdout.write(self.style.WARNING(
                "Nada mudou desde o último backup; nada a commitar."
            ))
            logger.info("backup skipped (no changes)")
            return

        if result.network_offline:
            details = f"dump={result.dump_path.name}"
            if result.sqlite_path:
                details += f", sqlite={result.sqlite_path.name}"
            self.stdout.write(self.style.WARNING(
                f"Backup local registrado sem conexão: {details}. "
                f"{result.pending_commits} commit(s) pendente(s) para envio."
            ))
            logger.warning(
                "backup offline (commit kept locally)",
                extra={
                    "dump": str(result.dump_path),
                    "sqlite": str(result.sqlite_path) if result.sqlite_path else None,
                    "pending_commits": result.pending_commits,
                },
            )
            return

        suffix = (
            " (enviado para o remoto)" if result.pushed else " (não enviado)"
        )
        details = f"dump={result.dump_path.name}"
        if result.sqlite_path:
            details += f", sqlite={result.sqlite_path.name}"
        self.stdout.write(self.style.SUCCESS(f"Backup criado: {details}{suffix}"))
        logger.info(
            "backup completed",
            extra={
                "dump": str(result.dump_path),
                "sqlite": str(result.sqlite_path) if result.sqlite_path else None,
                "pushed": result.pushed,
            },
        )
