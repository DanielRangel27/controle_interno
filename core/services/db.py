"""Database engine helpers shared across backup, sync and migration code.

The active engine is selected in ``settings.DATABASES`` from the ``DB_ENGINE``
environment variable (see ``controle_interno.settings``). These helpers let the
rest of the code branch on the engine without reaching into ``settings`` or
parsing the ``ENGINE`` string in several places.
"""

from __future__ import annotations

from pathlib import Path

from django.conf import settings

_SQLITE_SUFFIXES = {".sqlite", ".sqlite3", ".db"}


def get_engine() -> str:
    """Return the active engine as ``"sqlite"`` or ``"postgres"``."""

    engine = str(settings.DATABASES["default"]["ENGINE"]).lower()
    if "postgresql" in engine or "postgres" in engine:
        return "postgres"
    return "sqlite"


def is_sqlite() -> bool:
    return get_engine() == "sqlite"


def is_postgres() -> bool:
    return get_engine() == "postgres"


def sqlite_path() -> Path | None:
    """Return the SQLite file path when running on SQLite, else ``None``."""

    if not is_sqlite():
        return None
    path = Path(settings.DATABASES["default"]["NAME"])
    if path.suffix.lower() in _SQLITE_SUFFIXES:
        return path
    return None
