"""In-process automatic Supabase sync loop (LEGACY / DEPRECATED).

.. deprecated::
    Supabase is no longer used as a multi-node sync hub. Prefer the offline
    backup flow in :mod:`core.services.supabase_backup` (``backup_supabase``).
    This loop remains only for installations that still have
    ``SUPABASE_SYNC_ENABLED=true``; new installs leave it off.

Starts a daemon thread when the Django app boots (Waitress service or
``runserver``) and periodically calls :func:`execute_supabase_sync` using
``SUPABASE_SYNC_INTERVAL_SECONDS``. Errors are logged and never crash the
process. Short-lived management commands and the Django autoreload parent
process do not start the loop.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from typing import Final

from django.conf import settings

logger = logging.getLogger(__name__)

_SKIP_COMMANDS: Final[frozenset[str]] = frozenset(
    {
        "test",
        "migrate",
        "makemigrations",
        "shell",
        "dbshell",
        "collectstatic",
        "check",
        "sync_supabase",
        "sync_git",
        "backup_git",
        "backup_supabase",
        "restore_supabase_backup",
        "check_updates",
        "createsuperuser",
        "flush",
        "showmigrations",
    }
)

_lock = threading.Lock()
_started = False
_running = threading.Event()
_thread: threading.Thread | None = None


def _management_command() -> str | None:
    if len(sys.argv) < 2:
        return None
    return sys.argv[1]


def _should_start() -> bool:
    """Return True when this process should host the auto-sync loop."""

    if not bool(getattr(settings, "SUPABASE_SYNC_ENABLED", False)):
        return False
    if not str(getattr(settings, "SUPABASE_DB_URL", "")).strip():
        return False

    command = _management_command()
    if command in _SKIP_COMMANDS:
        return False

    # Django's autoreload parent must not start a second loop.
    if command in {"runserver", "runserver_plus"}:
        return os.environ.get("RUN_MAIN") == "true"

    return True


def _interval_seconds() -> float:
    try:
        value = int(getattr(settings, "SUPABASE_SYNC_INTERVAL_SECONDS", 60))
    except (TypeError, ValueError):
        value = 60
    return float(max(5, value))


def _run_once() -> None:
    from core.services.sync_supabase import (
        SupabaseSyncConfig,
        execute_supabase_sync,
    )

    config = SupabaseSyncConfig.from_settings()
    if not config.enabled or not config.db_url:
        return
    logger.warning(
        "DEPRECATED: supabase auto sync still enabled; prefer backup_supabase "
        "(SUPABASE_BACKUP_ENABLED) and set SUPABASE_SYNC_ENABLED=false"
    )
    result = execute_supabase_sync(config)
    logger.info(
        "supabase auto sync completed",
        extra={
            "applied": result.applied,
            "conflicts": result.conflicts,
            "network_offline": result.network_offline,
            "used_fallback_git": result.used_fallback_git,
        },
    )


def _loop() -> None:
    # Small initial delay so the WSGI server finishes booting before the
    # first hub round-trip (migrations / connections still settling).
    time.sleep(min(5.0, _interval_seconds()))
    while _running.is_set():
        try:
            _run_once()
        except Exception:  # noqa: BLE001 - never kill the web process
            logger.exception("supabase auto sync failed")
        # Wait in small slices so stop_auto_sync() can wake promptly in tests.
        deadline = time.monotonic() + _interval_seconds()
        while _running.is_set() and time.monotonic() < deadline:
            time.sleep(0.5)


def start_auto_sync() -> bool:
    """Start the background loop once. Returns True when a new thread started."""

    global _started, _thread

    with _lock:
        if _started:
            return False
        if not _should_start():
            logger.debug("supabase auto sync not started (disabled or skipped command)")
            return False
        _running.set()
        _thread = threading.Thread(
            target=_loop,
            name="supabase-auto-sync",
            daemon=True,
        )
        _thread.start()
        _started = True
        logger.warning(
            "DEPRECATED: supabase auto sync started; prefer backup_supabase "
            "and set SUPABASE_SYNC_ENABLED=false",
            extra={"interval_seconds": _interval_seconds()},
        )
        return True


def stop_auto_sync(*, join_timeout: float = 2.0) -> None:
    """Stop the loop (used by tests). Safe to call when not started."""

    global _started, _thread

    with _lock:
        _running.clear()
        thread = _thread
        _thread = None
        _started = False

    if thread is not None and thread.is_alive():
        thread.join(timeout=join_timeout)


def reset_auto_sync_state() -> None:
    """Reset module guards so tests can exercise start/stop in isolation."""

    stop_auto_sync(join_timeout=0.1)
    with _lock:
        global _started, _thread
        _started = False
        _thread = None
        _running.clear()


def is_auto_sync_running() -> bool:
    """Return True when the daemon thread has been started in this process."""

    return _started and _running.is_set()
