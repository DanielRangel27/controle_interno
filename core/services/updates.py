"""Automatic update channel (optional, opt-in).

Each installed machine periodically fetches a small JSON manifest describing the
latest published installer and compares it against the locally running version
(:data:`controle_interno.version.__version__`). When a newer version is found the
installer can be downloaded, its SHA-256 verified and applied silently, always
preserving the local ``.env`` and database.

This module keeps all the network/compare/verify logic in Python (so it is
cross-platform and testable); the PowerShell wrapper only runs the verified
installer and restarts the Windows service.

Manifest format (``UPDATE_MANIFEST_URL`` points at this JSON)::

    {
      "version": "1.1.0",
      "url": "https://.../ControleInterno-Setup-1.1.0.exe",
      "sha256": "<hex digest of the .exe>",
      "notes": "Human readable release notes"
    }
"""

from __future__ import annotations

import hashlib
import json
import logging
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

# Injectable fetcher so tests never touch the network.
ManifestFetcher = Callable[[str, int], dict[str, object]]


# --------------------------------------------------------------------------- #
# Version comparison
# --------------------------------------------------------------------------- #


def parse_version(value: str) -> tuple[int, ...]:
    """Parse a dotted version string into a tuple of integers.

    Non-numeric suffixes (e.g. ``1.2.0-beta``) are ignored so comparisons stay
    total and predictable. Missing/blank values sort as ``(0,)``.
    """

    if not value:
        return (0,)
    cleaned = value.strip().split("-", 1)[0].split("+", 1)[0]
    parts: list[int] = []
    for chunk in cleaned.split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts) or (0,)


def is_newer(latest: str, current: str) -> bool:
    """Return ``True`` when ``latest`` is a strictly newer version than ``current``."""

    return parse_version(latest) > parse_version(current)


# --------------------------------------------------------------------------- #
# Configuration and results
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class UpdateConfig:
    enabled: bool
    manifest_url: str
    current_version: str
    timeout_seconds: int

    @classmethod
    def from_settings(cls) -> "UpdateConfig":
        return cls(
            enabled=bool(getattr(settings, "UPDATE_CHECK_ENABLED", False)),
            manifest_url=str(getattr(settings, "UPDATE_MANIFEST_URL", "")).strip(),
            current_version=str(getattr(settings, "APP_VERSION", "0")).strip(),
            timeout_seconds=int(getattr(settings, "UPDATE_CHECK_TIMEOUT_SECONDS", 15)),
        )


@dataclass(frozen=True)
class UpdateInfo:
    available: bool
    current_version: str
    latest_version: str
    url: str
    sha256: str
    notes: str


@dataclass(frozen=True)
class UpdateStatus:
    """Cheap, network-free status for the sync page (reads the cached state)."""

    enabled: bool
    configured: bool
    current_version: str
    latest_version: str
    available: bool
    notes: str
    last_check_at: datetime | None


# --------------------------------------------------------------------------- #
# Manifest fetch + check
# --------------------------------------------------------------------------- #


def fetch_manifest(url: str, timeout_seconds: int) -> dict[str, object]:
    """Fetch and parse the JSON manifest over HTTPS."""

    request = urllib.request.Request(url, headers={"User-Agent": "ControleInterno-Updater"})
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310
        raw = response.read().decode("utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("update manifest must be a JSON object")
    return data


def check_for_update(
    config: UpdateConfig,
    *,
    fetcher: ManifestFetcher = fetch_manifest,
) -> UpdateInfo:
    """Fetch the manifest and decide whether a newer version is available.

    Raises when disabled/misconfigured or when the manifest cannot be read, so
    callers can surface the problem. Never touches the filesystem here; caching
    is handled by :func:`record_check`.
    """

    if not config.enabled:
        raise RuntimeError("UPDATE_CHECK_ENABLED=false: verificação de atualização desativada.")
    if not config.manifest_url:
        raise RuntimeError("UPDATE_MANIFEST_URL não configurada.")

    manifest = fetcher(config.manifest_url, config.timeout_seconds)
    latest = str(manifest.get("version", "")).strip()
    if not latest:
        raise ValueError("manifest sem o campo 'version'.")

    return UpdateInfo(
        available=is_newer(latest, config.current_version),
        current_version=config.current_version,
        latest_version=latest,
        url=str(manifest.get("url", "")).strip(),
        sha256=str(manifest.get("sha256", "")).strip().lower(),
        notes=str(manifest.get("notes", "")).strip(),
    )


# --------------------------------------------------------------------------- #
# Download + verify
# --------------------------------------------------------------------------- #


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def download_and_verify(info: UpdateInfo, dest_dir: Path) -> Path:
    """Download the installer to ``dest_dir`` and verify its SHA-256.

    Returns the path to the verified installer. Raises on mismatch so a
    tampered/partial download is never executed.
    """

    if not info.url:
        raise ValueError("manifest sem o campo 'url'; não é possível baixar o instalador.")
    if not info.sha256:
        raise ValueError("manifest sem o campo 'sha256'; download recusado por segurança.")

    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"ControleInterno-Setup-{info.latest_version}.exe"

    request = urllib.request.Request(info.url, headers={"User-Agent": "ControleInterno-Updater"})
    with urllib.request.urlopen(request, timeout=300) as response, open(target, "wb") as out:  # noqa: S310
        while True:
            block = response.read(1024 * 1024)
            if not block:
                break
            out.write(block)

    actual = _sha256_of(target)
    if actual.lower() != info.sha256.lower():
        target.unlink(missing_ok=True)
        raise ValueError(
            f"SHA-256 do instalador não confere (esperado {info.sha256}, obtido {actual})."
        )
    return target


# --------------------------------------------------------------------------- #
# State caching (for the UI, no network)
# --------------------------------------------------------------------------- #


def _state_file() -> Path:
    return Path(
        getattr(settings, "UPDATE_STATE_FILE", settings.BASE_DIR / ".update_state.json")
    )


def record_check(info: UpdateInfo) -> None:
    """Persist the latest check so the UI can show it without a network call."""

    payload = {
        "checked_at": timezone.now().isoformat(),
        "current_version": info.current_version,
        "latest_version": info.latest_version,
        "available": info.available,
        "notes": info.notes,
    }
    try:
        with open(_state_file(), "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
    except OSError:
        logger.warning("could not write update state file", exc_info=True)


def get_update_status() -> UpdateStatus:
    """Cheap status for the sync page header (reads the cached state file)."""

    from django.utils.dateparse import parse_datetime

    config = UpdateConfig.from_settings()
    latest = config.current_version
    available = False
    notes = ""
    last_check_at: datetime | None = None
    try:
        with open(_state_file(), encoding="utf-8") as fh:
            data = json.load(fh)
        latest = str(data.get("latest_version") or config.current_version)
        available = bool(data.get("available"))
        notes = str(data.get("notes") or "")
        raw = data.get("checked_at")
        if raw:
            last_check_at = parse_datetime(str(raw))
    except (OSError, json.JSONDecodeError):
        pass

    return UpdateStatus(
        enabled=config.enabled,
        configured=bool(config.manifest_url),
        current_version=config.current_version,
        latest_version=latest,
        available=available and is_newer(latest, config.current_version),
        notes=notes,
        last_check_at=last_check_at,
    )
