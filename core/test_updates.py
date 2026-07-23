"""Tests for the automatic update channel (``core.services.updates``).

Version comparison is pure; the manifest flow uses an injected fetcher so the
tests never touch the network. The state cache roundtrip uses a temp file via
``override_settings``.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from django.test import SimpleTestCase, override_settings

from core.services.updates import (
    UpdateConfig,
    UpdateInfo,
    check_for_update,
    get_update_status,
    is_newer,
    parse_version,
    record_check,
)


class ParseVersionTests(SimpleTestCase):
    def test_parses_dotted_numbers(self) -> None:
        self.assertEqual(parse_version("1.2.3"), (1, 2, 3))

    def test_ignores_suffix(self) -> None:
        self.assertEqual(parse_version("1.2.0-beta"), (1, 2, 0))

    def test_blank_is_zero(self) -> None:
        self.assertEqual(parse_version(""), (0,))

    def test_is_newer_true(self) -> None:
        self.assertTrue(is_newer("1.1.0", "1.0.0"))
        self.assertTrue(is_newer("1.0.1", "1.0.0"))
        self.assertTrue(is_newer("2.0", "1.9.9"))

    def test_is_newer_false_for_equal_or_older(self) -> None:
        self.assertFalse(is_newer("1.0.0", "1.0.0"))
        self.assertFalse(is_newer("1.0.0", "1.1.0"))


def _config(current: str = "1.0.0", enabled: bool = True) -> UpdateConfig:
    return UpdateConfig(
        enabled=enabled,
        manifest_url="https://example.com/latest.json",
        current_version=current,
        timeout_seconds=5,
    )


class CheckForUpdateTests(SimpleTestCase):
    def test_reports_available_when_manifest_is_newer(self) -> None:
        def fetcher(url: str, timeout: int) -> dict[str, object]:
            return {
                "version": "1.2.0",
                "url": "https://example.com/setup-1.2.0.exe",
                "sha256": "ABC123",
                "notes": "melhorias",
            }

        info = check_for_update(_config(), fetcher=fetcher)
        self.assertTrue(info.available)
        self.assertEqual(info.latest_version, "1.2.0")
        # sha256 is normalized to lowercase.
        self.assertEqual(info.sha256, "abc123")
        self.assertEqual(info.notes, "melhorias")

    def test_not_available_when_same_version(self) -> None:
        info = check_for_update(
            _config(current="1.2.0"),
            fetcher=lambda url, timeout: {"version": "1.2.0"},
        )
        self.assertFalse(info.available)

    def test_raises_when_disabled(self) -> None:
        with self.assertRaises(RuntimeError):
            check_for_update(_config(enabled=False), fetcher=lambda u, t: {})

    def test_raises_without_version_field(self) -> None:
        with self.assertRaises(ValueError):
            check_for_update(_config(), fetcher=lambda u, t: {"url": "x"})


class StateCacheTests(SimpleTestCase):
    def test_record_and_read_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "update_state.json"
            info = UpdateInfo(
                available=True,
                current_version="1.0.0",
                latest_version="1.1.0",
                url="https://example.com/x.exe",
                sha256="deadbeef",
                notes="nova versao",
            )
            with override_settings(
                UPDATE_STATE_FILE=state,
                UPDATE_CHECK_ENABLED=True,
                UPDATE_MANIFEST_URL="https://example.com/latest.json",
                APP_VERSION="1.0.0",
            ):
                record_check(info)
                status = get_update_status()

            self.assertTrue(status.available)
            self.assertEqual(status.latest_version, "1.1.0")
            self.assertEqual(status.current_version, "1.0.0")
            self.assertTrue(status.enabled)
            self.assertTrue(status.configured)
            self.assertIsNotNone(status.last_check_at)

    def test_status_without_state_file_is_not_available(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "missing.json"
            with override_settings(
                UPDATE_STATE_FILE=state,
                UPDATE_CHECK_ENABLED=False,
                UPDATE_MANIFEST_URL="",
                APP_VERSION="1.0.0",
            ):
                status = get_update_status()
            self.assertFalse(status.available)
            self.assertFalse(status.enabled)
            self.assertFalse(status.configured)
            self.assertEqual(status.latest_version, "1.0.0")
