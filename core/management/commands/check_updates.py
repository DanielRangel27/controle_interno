"""Check the update manifest and optionally download the new installer.

Target of the scheduled task created by the installer. Examples::

    python manage.py check_updates                 # only check + cache result
    python manage.py check_updates --download DIR   # also download + verify

When a verified installer is downloaded, the path is printed as a machine
readable last line ``DOWNLOADED=<path>`` so the PowerShell wrapper can run it
silently. See :mod:`core.services.updates`.
"""

from __future__ import annotations

import logging
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core.services.updates import (
    UpdateConfig,
    check_for_update,
    download_and_verify,
    record_check,
)

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Verifica se há uma nova versão publicada e (opcional) baixa o instalador."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--download",
            metavar="DIR",
            default=None,
            help="Baixa e valida o instalador na pasta informada quando houver atualização.",
        )

    def handle(self, *args, **options) -> None:
        config = UpdateConfig.from_settings()
        if not config.enabled:
            self.stdout.write(
                self.style.WARNING(
                    "UPDATE_CHECK_ENABLED=false. Verificação de atualização "
                    "desativada; nada foi feito."
                )
            )
            return

        try:
            info = check_for_update(config)
        except Exception as exc:  # noqa: BLE001 - surface to task log
            logger.warning("update check failed", exc_info=True)
            raise CommandError(f"Falha ao verificar atualização: {exc}") from exc

        record_check(info)

        if not info.available:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Já está na versão mais recente ({info.current_version})."
                )
            )
            return

        self.stdout.write(
            self.style.WARNING(
                f"Atualização disponível: {info.current_version} -> {info.latest_version}."
            )
        )

        download_dir = options["download"]
        if not download_dir:
            return

        try:
            path = download_and_verify(info, Path(download_dir))
        except Exception as exc:  # noqa: BLE001
            logger.warning("update download failed", exc_info=True)
            raise CommandError(f"Falha ao baixar o instalador: {exc}") from exc

        self.stdout.write(
            self.style.SUCCESS(f"Instalador validado (SHA-256 confere) em: {path}")
        )
        logger.info(
            "update installer downloaded",
            extra={"version": info.latest_version, "path": str(path)},
        )
        # Machine readable marker parsed by run_check_updates.ps1.
        self.stdout.write(f"DOWNLOADED={path}")
