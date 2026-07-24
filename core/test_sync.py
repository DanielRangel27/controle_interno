"""Tests for the multi-node synchronization service (``core.services.sync_git``).

The pure merge logic is exercised with hand-built serialized records, while the
end-to-end tests use a local *bare* git repository as the remote so we can push
and pull without any network access.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core import serializers
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from core.services.sync_git import (
    ConflictInfo,
    build_merge_plan,
    get_sync_status,
    resolve_conflict,
)


def _record(model: str, pk: int, **fields: object) -> dict[str, object]:
    return {"model": model, "pk": pk, "fields": dict(fields)}


class BuildMergePlanTests(SimpleTestCase):
    """Pure, IO-free tests for the merge algorithm."""

    def setUp(self) -> None:
        self.last_sync = dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.timezone.utc)
        self.older = "2026-05-01T00:00:00+00:00"
        self.newer = "2026-06-15T00:00:00+00:00"

    def test_record_only_remote_is_imported(self) -> None:
        remote = [_record("geral.processogeral", 1, numero_processo="1/26", atualizado_em=self.newer)]
        plan = build_merge_plan([], remote, "estacao-a", self.last_sync)
        self.assertEqual(len(plan.to_apply), 1)
        self.assertEqual(plan.conflicts, [])

    def test_identical_records_do_nothing(self) -> None:
        rec = _record("geral.processogeral", 1, numero_processo="1/26", atualizado_em=self.newer)
        plan = build_merge_plan([rec], [dict(rec)], "estacao-a", self.last_sync)
        self.assertEqual(plan.to_apply, [])
        self.assertEqual(plan.conflicts, [])

    def test_changed_only_remotely_is_applied(self) -> None:
        local = [_record("geral.processogeral", 1, observacoes="old", atualizado_em=self.older)]
        remote = [_record("geral.processogeral", 1, observacoes="new", atualizado_em=self.newer)]
        plan = build_merge_plan(local, remote, "estacao-a", self.last_sync)
        self.assertEqual(len(plan.to_apply), 1)
        self.assertEqual(plan.conflicts, [])

    def test_changed_only_locally_keeps_local(self) -> None:
        local = [_record("geral.processogeral", 1, observacoes="mine", atualizado_em=self.newer)]
        remote = [_record("geral.processogeral", 1, observacoes="old", atualizado_em=self.older)]
        plan = build_merge_plan(local, remote, "estacao-a", self.last_sync)
        self.assertEqual(plan.to_apply, [])
        self.assertEqual(plan.conflicts, [])

    def test_changed_on_both_sides_is_a_conflict(self) -> None:
        local = [_record("geral.processogeral", 1, observacoes="mine", atualizado_em=self.newer)]
        remote = [_record("geral.processogeral", 1, observacoes="theirs", atualizado_em=self.newer)]
        plan = build_merge_plan(local, remote, "estacao-a", self.last_sync)
        self.assertEqual(plan.to_apply, [])
        self.assertEqual(len(plan.conflicts), 1)
        self.assertEqual(plan.conflicts[0].remote_node, "estacao-a")

    def test_first_sync_without_baseline_flags_divergences(self) -> None:
        local = [_record("geral.processogeral", 1, observacoes="mine", atualizado_em=self.older)]
        remote = [_record("geral.processogeral", 1, observacoes="theirs", atualizado_em=self.older)]
        plan = build_merge_plan(local, remote, "estacao-a", None)
        self.assertEqual(len(plan.conflicts), 1)

    def test_stale_divergence_keeps_local_without_conflict(self) -> None:
        # Both timestamps are older than last_sync: typical after the user
        # already chose "keep local" and neither side edited again.
        local = [_record("geral.processogeral", 1, observacoes="mine", atualizado_em=self.older)]
        remote = [_record("geral.processogeral", 1, observacoes="theirs", atualizado_em=self.older)]
        plan = build_merge_plan(local, remote, "estacao-a", self.last_sync)
        self.assertEqual(plan.to_apply, [])
        self.assertEqual(plan.conflicts, [])

    def test_last_login_only_difference_is_ignored(self) -> None:
        local = [
            _record(
                "auth.user",
                1,
                username="admin",
                email="a@x",
                last_login="2026-06-01T10:00:00+00:00",
            )
        ]
        remote = [
            _record(
                "auth.user",
                1,
                username="admin",
                email="a@x",
                last_login="2026-06-20T10:00:00+00:00",
            )
        ]
        plan = build_merge_plan(local, remote, "estacao-a", self.last_sync)
        self.assertEqual(plan.to_apply, [])
        self.assertEqual(plan.conflicts, [])

def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": "Sync Test",
            "GIT_AUTHOR_EMAIL": "sync-test@example.com",
            "GIT_COMMITTER_NAME": "Sync Test",
            "GIT_COMMITTER_EMAIL": "sync-test@example.com",
        }
    )
    return env


@override_settings(BACKUP_GIT_AUTO_ON_PROCESS_CHANGE=False)
class ExecuteSyncTests(TestCase):
    """End-to-end sync against a local bare repo acting as the remote."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.remote_path = self.tmp_path / "remote.git"
        env = _git_env()
        subprocess.run(
            ["git", "init", "--bare", "-b", "main", str(self.remote_path)],
            check=True, capture_output=True, env=env,
        )
        seed = self.tmp_path / "seed"
        seed.mkdir()
        for cmd in (
            ["init", "-b", "main"],
            ["commit", "--allow-empty", "-m", "init"],
            ["remote", "add", "origin", str(self.remote_path)],
            ["push", "-u", "origin", "main"],
        ):
            subprocess.run(["git", *cmd], cwd=str(seed), check=True, capture_output=True, env=env)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _build_config(self, repo_dir: Path):
        from core.services.git_backup import BackupConfig
        from core.services.sync_git import SyncConfig

        backup = BackupConfig(
            remote=str(self.remote_path),
            branch="main",
            repo_dir=repo_dir,
            db_path=repo_dir / "nonexistent.sqlite3",
            target_subdir="procuradoria",
        )
        return SyncConfig(
            node_id="local-test",
            node_role="server",
            nodes_subdir="nodes",
            state_file=self.tmp_path / "state.json",
            models=list(settings.SYNC_MODELS),
            backup=backup,
        )

    def _seed_remote_node(self, node_id: str, records: list[dict]) -> None:
        """Publish a node snapshot into the bare remote via a throwaway clone."""

        env = _git_env()
        work = self.tmp_path / f"seed-{node_id}"
        subprocess.run(
            ["git", "clone", "-b", "main", str(self.remote_path), str(work)],
            check=True, capture_output=True, env=env,
        )
        node_dir = work / "procuradoria" / "nodes" / node_id
        node_dir.mkdir(parents=True, exist_ok=True)
        with open(node_dir / "data.json", "w", encoding="utf-8") as fh:
            json.dump(records, fh, default=str)
        for cmd in (
            ["add", "-A"],
            ["commit", "-m", f"seed {node_id}"],
            ["push", "origin", "main"],
        ):
            subprocess.run(["git", *cmd], cwd=str(work), check=True, capture_output=True, env=env)

    def _run_sync(self, config, **kwargs):
        from core.services import git_backup as gb
        from core.services import sync_git

        original_run = subprocess.run

        def run_with_env(*args, **kw):
            env = kw.pop("env", None) or os.environ.copy()
            env.update(_git_env())
            return original_run(*args, env=env, **kw)

        with patch.object(gb.subprocess, "run", side_effect=run_with_env):
            return sync_git.execute_sync(config, **kwargs)

    def test_imports_record_present_only_on_remote(self) -> None:
        from geral.models import ProcessoGeral

        proc = ProcessoGeral.objects.create(numero_processo="4242/26", ano=2026)
        records = json.loads(serializers.serialize("json", [proc]))
        proc.delete()
        self.assertFalse(ProcessoGeral.objects.filter(numero_processo="4242/26").exists())

        self._seed_remote_node("estacao-remota", records)

        config = self._build_config(self.tmp_path / "node_repo")
        result = self._run_sync(config)

        self.assertIn("estacao-remota", result.remote_nodes_seen)
        self.assertGreaterEqual(result.applied, 1)
        self.assertTrue(ProcessoGeral.objects.filter(numero_processo="4242/26").exists())
        self.assertTrue(result.pushed)

    def test_concurrent_edit_creates_conflict_and_keeps_local(self) -> None:
        from core.models import SyncConflict
        from geral.models import ProcessoGeral

        proc = ProcessoGeral.objects.create(
            numero_processo="5000/26", ano=2026, observacoes="local"
        )
        remote_records = json.loads(serializers.serialize("json", [proc]))
        remote_records[0]["fields"]["observacoes"] = "remote"
        self._seed_remote_node("estacao-remota", remote_records)

        config = self._build_config(self.tmp_path / "node_repo")
        result = self._run_sync(config)

        self.assertEqual(result.conflicts, 1)
        # Local database must be untouched while the conflict is unresolved.
        proc.refresh_from_db()
        self.assertEqual(proc.observacoes, "local")

        conflict = SyncConflict.objects.get(resolved=False)
        self.assertEqual(conflict.object_pk, str(proc.pk))
        self.assertEqual(conflict.remote_node, "estacao-remota")

        # Resolving toward remote applies the remote version.
        self.assertTrue(resolve_conflict(conflict.pk, "remote"))
        proc.refresh_from_db()
        self.assertEqual(proc.observacoes, "remote")
        conflict.refresh_from_db()
        self.assertTrue(conflict.resolved)

    def test_resolve_keeping_local_leaves_data_untouched(self) -> None:
        from core.models import SyncConflict
        from geral.models import ProcessoGeral

        proc = ProcessoGeral.objects.create(
            numero_processo="6000/26", ano=2026, observacoes="local"
        )
        remote_records = json.loads(serializers.serialize("json", [proc]))
        remote_records[0]["fields"]["observacoes"] = "remote"
        self._seed_remote_node("estacao-remota", remote_records)

        config = self._build_config(self.tmp_path / "node_repo")
        self._run_sync(config)

        conflict = SyncConflict.objects.get(resolved=False)
        before = proc.atualizado_em
        self.assertTrue(resolve_conflict(conflict.pk, "local"))
        proc.refresh_from_db()
        self.assertEqual(proc.observacoes, "local")
        self.assertGreaterEqual(proc.atualizado_em, before)

    def test_resolved_conflict_is_not_recreated_with_same_remote(self) -> None:
        from core.models import SyncConflict, SyncResolution
        from core.services.sync_git import ConflictInfo, _record_conflicts

        SyncConflict.objects.create(
            model_label="geral.processogeral",
            object_pk="1",
            remote_node="estacao-a",
            local_data=_record("geral.processogeral", 1, observacoes="mine"),
            remote_data=_record("geral.processogeral", 1, observacoes="theirs"),
            resolution=SyncResolution.LOCAL,
            resolved=True,
            resolved_at=timezone.now(),
        )
        again = [
            ConflictInfo(
                model_label="geral.processogeral",
                object_pk="1",
                object_repr="1",
                remote_node="estacao-a",
                local_record=_record("geral.processogeral", 1, observacoes="mine"),
                remote_record=_record(
                    "geral.processogeral",
                    1,
                    observacoes="theirs",
                    last_login="ignored",
                ),
                local_updated_at=None,
                remote_updated_at=None,
            )
        ]
        self.assertEqual(_record_conflicts(again), 0)
        self.assertEqual(SyncConflict.objects.filter(resolved=False).count(), 0)

class SyncStatusTests(TestCase):
    @override_settings(SYNC_ENABLED=True, SYNC_NODE_ID="maquina-x", SYNC_NODE_ROLE="server")
    def test_status_reports_settings_and_pending_conflicts(self) -> None:
        from core.models import SyncConflict, SyncResolution

        SyncConflict.objects.create(
            model_label="geral.processogeral",
            object_pk="1",
            remote_node="estacao-a",
            resolution=SyncResolution.PENDING,
        )
        status = get_sync_status()
        self.assertTrue(status.enabled)
        self.assertEqual(status.node_id, "maquina-x")
        self.assertEqual(status.node_role, "server")
        self.assertEqual(status.pending_conflicts, 1)


class SincronizacaoViewTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        from django.contrib.auth import get_user_model

        User = get_user_model()
        cls.staff = User.objects.create_user(username="staff", password="x", is_staff=True)
        cls.common = User.objects.create_user(username="common", password="x")

    def test_staff_can_open_sync_page(self) -> None:
        from django.urls import reverse

        self.client.login(username="staff", password="x")
        resp = self.client.get(reverse("core:sincronizacao"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Sincronização entre máquinas")

    def test_non_staff_is_forbidden(self) -> None:
        from django.urls import reverse

        self.client.login(username="common", password="x")
        resp = self.client.get(reverse("core:sincronizacao"))
        self.assertIn(resp.status_code, (302, 403))
