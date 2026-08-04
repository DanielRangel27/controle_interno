"""Reusable Git backup primitives shared by the ``backup_git`` command,
the automatic backup signals and the multi-node ``sync_git`` service.

The logic here is transport-only: cloning/pulling the private backup
repository, running ``dumpdata``, copying the live SQLite file and
committing/pushing. Network failures degrade gracefully to an "offline"
mode that keeps a local commit so nothing is lost.

Authentication prefers ``BACKUP_GIT_TOKEN`` (non-interactive; required when
the app runs as a Windows service). Without a token, the system git
credential helper is used as a fallback.
"""

from __future__ import annotations

import base64
import logging
import os
import shutil
import stat
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError

logger = logging.getLogger(__name__)


_NETWORK_ERROR_HINTS: tuple[str, ...] = (
    "could not resolve host",
    "could not resolve",
    "failed to connect",
    "operation timed out",
    "connection timed out",
    "timed out after",
    "no route to host",
    "network is unreachable",
    "temporary failure in name resolution",
    "ssl_connect",
    "could not read from remote",
    "the remote end hung up",
)

# Auth/permission failures must NOT be treated as "offline" — otherwise we hide
# the real problem and may try checkout on an empty broken local clone.
_AUTH_ERROR_HINTS: tuple[str, ...] = (
    "authentication failed",
    "auth failed",
    "authorization failed",
    "access denied",
    "permission denied",
    "write access to repository not granted",
    "repository not found",
    "invalid username or password",
    "bad credentials",
    "403",
    "401",
    "could not read username",
)


class GitError(RuntimeError):
    """Raised when a git subprocess returns a non-zero status."""


def is_auth_error(exc: GitError | str) -> bool:
    """Detect credential/permission failures from git stderr."""

    text = str(exc).lower()
    return any(hint in text for hint in _AUTH_ERROR_HINTS)


def is_network_error(exc: GitError | str) -> bool:
    """Detect if a git failure looks like a transient network issue."""

    if is_auth_error(exc):
        return False
    text = str(exc).lower()
    # "unable to access" appears both for network and auth; only treat as
    # network when no auth hint was found above.
    if "unable to access" in text:
        return True
    return any(hint in text for hint in _NETWORK_ERROR_HINTS)


@dataclass(frozen=True)
class BackupConfig:
    remote: str
    branch: str
    repo_dir: Path
    db_path: Path
    target_subdir: str = "procuradoria"
    token: str = ""
    timeout_seconds: int = 60

    @classmethod
    def from_settings(cls) -> "BackupConfig":
        remote = str(getattr(settings, "BACKUP_GIT_REMOTE", "")).strip()
        if not remote:
            raise CommandError(
                "BACKUP_GIT_REMOTE não configurado. Defina no .env."
            )
        branch = str(getattr(settings, "BACKUP_GIT_BRANCH", "main")).strip() or "main"
        repo_dir = Path(getattr(settings, "BACKUP_GIT_DIR", settings.BASE_DIR / "_backup_repo"))
        db_path = Path(settings.DATABASES["default"]["NAME"])
        target_subdir = str(
            getattr(settings, "BACKUP_GIT_TARGET_SUBDIR", "procuradoria")
        ).strip() or "procuradoria"
        token = str(getattr(settings, "BACKUP_GIT_TOKEN", "") or "").strip()
        timeout_seconds = int(getattr(settings, "BACKUP_GIT_TIMEOUT_SECONDS", 60) or 60)
        if timeout_seconds < 1:
            timeout_seconds = 60
        return cls(
            remote=remote,
            branch=branch,
            repo_dir=repo_dir,
            db_path=db_path,
            target_subdir=target_subdir,
            token=token,
            timeout_seconds=timeout_seconds,
        )


def _git_auth_args(token: str) -> list[str]:
    """Build ``git -c`` args that authenticate without prompting."""

    if not token:
        return []
    # GitHub accepts x-access-token + PAT over HTTPS Basic auth.
    basic = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
    return [
        "-c",
        "credential.helper=",
        "-c",
        f"http.extraHeader=Authorization: Basic {basic}",
    ]


def _redact_secrets(text: str, token: str) -> str:
    if token and token in text:
        return text.replace(token, "***")
    return text


def run_git(
    args: list[str],
    cwd: Path,
    *,
    config: BackupConfig | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``git <args>`` in ``cwd`` and raise :class:`GitError` on failure.

    When ``config`` is omitted, token/timeout are read from Django settings so
    callers outside a backup flow still get non-interactive auth + timeout.
    """

    if config is not None:
        token = config.token.strip()
        timeout_seconds = config.timeout_seconds
    else:
        token = str(getattr(settings, "BACKUP_GIT_TOKEN", "") or "").strip()
        timeout_seconds = int(getattr(settings, "BACKUP_GIT_TIMEOUT_SECONDS", 60) or 60)
    if timeout_seconds < 1:
        timeout_seconds = 60

    env = os.environ.copy()
    # Never hang waiting for a TTY / Credential Manager dialog (Windows service).
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    env.pop("GIT_ASKPASS", None)
    env.pop("SSH_ASKPASS", None)

    # LocalSystem-owned repos under Program Files trip "dubious ownership"
    # when git runs without an explicit safe.directory exception.
    safe_dir = Path(cwd).resolve().as_posix()
    cmd = [
        "git",
        "-c",
        "safe.directory=*",
        "-c",
        f"safe.directory={safe_dir}",
        *_git_auth_args(token),
        *args,
    ]
    try:
        result = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
            env=env,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(
            f"git {' '.join(args)} timed out after {timeout_seconds}s\n"
            "operation timed out"
        ) from exc

    if result.returncode != 0:
        stdout = _redact_secrets(result.stdout.strip(), token)
        stderr = _redact_secrets(result.stderr.strip(), token)
        raise GitError(
            f"git {' '.join(args)} (rc={result.returncode})\n"
            f"stdout: {stdout}\n"
            f"stderr: {stderr}"
        )
    return result


def _local_repo_exists(config: BackupConfig) -> bool:
    return (config.repo_dir / ".git").is_dir()


def _is_valid_repo(config: BackupConfig) -> bool:
    """Return True when git itself recognizes ``repo_dir`` as a repository.

    A half-deleted ``.git`` folder still passes :func:`_local_repo_exists` but
    makes every later command fail with "not a git repository".
    """

    try:
        run_git(["rev-parse", "--git-dir"], cwd=config.repo_dir, config=config)
        return True
    except GitError:
        return False


def _repo_has_commits(config: BackupConfig) -> bool:
    """Return True when the local repo has at least one commit."""

    try:
        result = run_git(
            ["rev-list", "--all", "--count"],
            cwd=config.repo_dir,
            config=config,
        )
        return int((result.stdout or "").strip() or "0") > 0
    except (GitError, ValueError):
        return False


def _force_remove(func, path, exc_info) -> None:
    """``shutil.rmtree`` handler that clears the read-only bit git sets."""

    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _remove_repo_dir(repo_dir: Path) -> None:
    """Delete a broken/empty local backup clone so it can be recloned.

    Windows keeps a lock on the directory while any process still has it as
    its working directory (typically a stuck ``git`` child). When deletion is
    impossible we move the directory aside instead of failing the whole sync.
    """

    if not repo_dir.exists():
        return
    logger.warning(
        "removing broken backup repo before reclone",
        extra={"repo_dir": str(repo_dir)},
    )
    for attempt in range(3):
        try:
            shutil.rmtree(repo_dir, onerror=_force_remove)
        except OSError:
            pass
        if not repo_dir.exists():
            return
        time.sleep(0.5 * (attempt + 1))

    aside = repo_dir.with_name(f"{repo_dir.name}.broken-{datetime.now():%Y%m%d%H%M%S}")
    try:
        repo_dir.rename(aside)
        logger.warning(
            "backup repo locked; moved aside instead of deleting",
            extra={"repo_dir": str(repo_dir), "moved_to": str(aside)},
        )
        return
    except OSError as exc:
        raise CommandError(
            f"O repositório local de backup ({repo_dir}) está bloqueado por "
            "outro processo e não pôde ser removido. Pare o serviço "
            "'ControleInterno', encerre processos 'git.exe' pendentes e tente "
            f"novamente. Detalhe: {exc}"
        ) from exc


def _repair_empty_repo(config: BackupConfig) -> bool:
    """Populate an empty local clone from the remote without deleting it.

    Avoids the Windows file-lock problem of removing the directory: the repo
    already exists, so we only need to fetch and materialize the branch.
    """

    try:
        run_git(
            ["remote", "set-url", "origin", config.remote],
            cwd=config.repo_dir,
            config=config,
        )
    except GitError:
        try:
            run_git(
                ["remote", "add", "origin", config.remote],
                cwd=config.repo_dir,
                config=config,
            )
        except GitError:
            return False

    try:
        run_git(
            ["fetch", "origin", config.branch],
            cwd=config.repo_dir,
            config=config,
        )
        run_git(
            ["checkout", "-B", config.branch, f"origin/{config.branch}"],
            cwd=config.repo_dir,
            config=config,
        )
    except GitError as exc:
        logger.warning(
            "could not repair empty backup repo in place",
            extra={"error": str(exc)},
        )
        return False
    return True


def _auth_error_message(config: BackupConfig, exc: GitError) -> str:
    """Human readable hint for credential/permission failures."""

    if not config.token:
        detail = "BACKUP_GIT_TOKEN não está definido no .env."
    else:
        detail = (
            "O token configurado em BACKUP_GIT_TOKEN foi recusado pelo GitHub. "
            "Verifique se ele tem permissão de escrita (scope 'repo' ou "
            "'Contents: Read and write') no repositório de backup."
        )
    return f"Acesso negado ao repositório de backup. {detail} Detalhe: {exc}"


def _clone_remote(config: BackupConfig) -> bool:
    """Clone ``config.remote`` into ``config.repo_dir``.

    Returns ``True`` on success. Raises :class:`CommandError` on network or
    auth failures instead of leaving an empty broken repository behind.
    """

    if config.repo_dir.exists() and any(config.repo_dir.iterdir()):
        raise CommandError(
            f"Diretório {config.repo_dir} existe mas não é um repositório Git. "
            "Remova-o ou aponte BACKUP_GIT_DIR para outro lugar."
        )
    config.repo_dir.parent.mkdir(parents=True, exist_ok=True)
    try:
        run_git(
            ["clone", "--branch", config.branch, config.remote, str(config.repo_dir)],
            cwd=config.repo_dir.parent,
            config=config,
        )
        return True
    except GitError as exc:
        # Clean up partial clone directories so the next attempt starts fresh.
        if config.repo_dir.exists():
            shutil.rmtree(config.repo_dir, ignore_errors=True)
        if is_auth_error(exc):
            raise CommandError(_auth_error_message(config, exc)) from exc
        if is_network_error(exc):
            raise CommandError(
                "Não foi possível clonar o repositório de backup (sem conexão). "
                "Conecte a máquina à internet ao menos uma vez para o primeiro backup."
            ) from exc
        raise CommandError(
            f"Não foi possível clonar o repositório de backup. Detalhe: {exc}"
        ) from exc


def _checkout_branch_best_effort(config: BackupConfig) -> None:
    """Switch to ``config.branch`` when the repo already has commits."""

    if not _repo_has_commits(config):
        return
    try:
        run_git(["checkout", config.branch], cwd=config.repo_dir, config=config)
    except GitError:
        try:
            run_git(
                ["checkout", "-B", config.branch],
                cwd=config.repo_dir,
                config=config,
            )
        except GitError as exc:
            logger.warning(
                "could not checkout backup branch; continuing with current HEAD",
                extra={"branch": config.branch, "error": str(exc)},
            )


def ensure_repo(config: BackupConfig) -> bool:
    """Make sure the backup repository exists locally and is up to date.

    Returns ``True`` when the network sync succeeded, ``False`` when we had to
    fall back to the local repository because the remote was unreachable.
    """

    config.repo_dir.parent.mkdir(parents=True, exist_ok=True)
    if _local_repo_exists(config) and not _is_valid_repo(config):
        # Corrupt/half-deleted ``.git``: nothing can be repaired in place.
        _remove_repo_dir(config.repo_dir)

    if _local_repo_exists(config) and not _repo_has_commits(config):
        # Empty clone left by a previous failed sync (missing/denied token).
        # Repair it in place: deleting fails on Windows while any process still
        # holds the directory open.
        if _repair_empty_repo(config):
            return True
        try:
            run_git(["fetch", "origin"], cwd=config.repo_dir, config=config)
        except GitError as exc:
            if is_auth_error(exc):
                raise CommandError(_auth_error_message(config, exc)) from exc
            if is_network_error(exc):
                logger.warning(
                    "backup offline: empty local repo kept until remote is reachable",
                    extra={"error": str(exc)},
                )
                return False
            raise
        # Remote reachable but still no branch (empty repository): the first
        # commit below creates it, so leave the unborn HEAD alone.
        return True

    if _local_repo_exists(config):
        try:
            run_git(["fetch", "origin"], cwd=config.repo_dir, config=config)
        except GitError as exc:
            if is_auth_error(exc):
                raise CommandError(_auth_error_message(config, exc)) from exc
            if is_network_error(exc):
                logger.warning(
                    "backup offline: cannot reach remote, using local repo only",
                    extra={"error": str(exc)},
                )
                _checkout_branch_best_effort(config)
                return False
            raise
        try:
            run_git(["checkout", config.branch], cwd=config.repo_dir, config=config)
            run_git(
                ["pull", "--ff-only", "origin", config.branch],
                cwd=config.repo_dir,
                config=config,
            )
        except GitError:
            _checkout_branch_best_effort(config)
        return True

    return _clone_remote(config)


def write_dump(config: BackupConfig, timestamp: datetime) -> Path:
    """Run ``dumpdata`` into the backup repository and return the file path."""

    backups_dir = config.repo_dir / config.target_subdir / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    target = backups_dir / f"db-{timestamp:%Y-%m-%d-%H%M%S}.json"
    with open(target, "w", encoding="utf-8") as fh:
        call_command(
            "dumpdata",
            "--indent",
            "2",
            "--natural-foreign",
            "--natural-primary",
            "--exclude",
            "contenttypes",
            "--exclude",
            "auth.permission",
            "--exclude",
            "admin.logentry",
            "--exclude",
            "sessions.session",
            stdout=fh,
        )
    return target


def copy_sqlite(config: BackupConfig) -> Path | None:
    """Copy the live SQLite file into the backup repo (skip if not SQLite)."""

    if not config.db_path.exists():
        return None
    if config.db_path.suffix not in {".sqlite", ".sqlite3", ".db"}:
        return None
    target_dir = config.repo_dir / config.target_subdir
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "db.sqlite3"
    shutil.copy2(config.db_path, target)
    return target


def copy_pg_dump(config: BackupConfig) -> Path | None:
    """Write a ``pg_dump`` custom-format snapshot into the backup repo.

    Best effort: if ``pg_dump`` is not available on the PATH we return ``None``
    and rely on the JSON dump written by :func:`write_dump`, which already
    captures every row. This keeps Postgres backups working even on machines
    without the client tools installed.
    """

    default = settings.DATABASES["default"]
    target_dir = config.repo_dir / config.target_subdir
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "db.dump"

    env = os.environ.copy()
    password = default.get("PASSWORD")
    if password:
        env["PGPASSWORD"] = str(password)

    args = [
        "pg_dump",
        "--format=custom",
        "--no-owner",
        "--no-privileges",
        f"--dbname={default.get('NAME', '')}",
        f"--host={default.get('HOST', '127.0.0.1')}",
        f"--port={default.get('PORT', '5432')}",
        f"--username={default.get('USER', 'postgres')}",
        f"--file={target}",
    ]
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, check=False, env=env
        )
    except FileNotFoundError:
        logger.warning("pg_dump not found; relying on JSON dump for Postgres backup")
        return None
    if result.returncode != 0:
        logger.warning(
            "pg_dump failed; relying on JSON dump",
            extra={"stderr": result.stderr.strip()},
        )
        return None
    return target


def copy_db_binary(config: BackupConfig) -> Path | None:
    """Copy a binary snapshot of the live database, per active engine.

    SQLite: copies ``db.sqlite3``. Postgres: writes a ``pg_dump`` file when the
    client tools are available. Any other case returns ``None`` (the JSON dump
    remains the authoritative backup).
    """

    from core.services.db import is_postgres, is_sqlite

    if is_sqlite():
        return copy_sqlite(config)
    if is_postgres():
        return copy_pg_dump(config)
    return None


def count_unpushed_commits(config: BackupConfig) -> int:
    """Return how many local commits are ahead of ``origin/<branch>``."""

    try:
        result = run_git(
            ["rev-list", "--count", f"origin/{config.branch}..HEAD"],
            cwd=config.repo_dir,
            config=config,
        )
    except GitError:
        return 0
    try:
        return int(result.stdout.strip() or "0")
    except ValueError:
        return 0


# Backwards-compatible private alias (kept for any external callers).
_count_unpushed_commits = count_unpushed_commits


@dataclass(frozen=True)
class BackupResult:
    dump_path: Path
    sqlite_path: Path | None
    committed: bool
    pushed: bool
    network_offline: bool = False
    pending_commits: int = 0


def execute_backup(config: BackupConfig, *, no_push: bool = False) -> BackupResult:
    """Programmatic entry point used by the management command and tests."""

    timestamp = datetime.now()
    network_ok = ensure_repo(config)
    dump_path = write_dump(config, timestamp)
    sqlite_path = copy_db_binary(config)

    run_git(["add", "-A"], cwd=config.repo_dir, config=config)
    status = run_git(["status", "--porcelain"], cwd=config.repo_dir, config=config)
    has_staged_changes = bool(status.stdout.strip())

    committed = False
    if has_staged_changes:
        run_git(
            ["commit", "-m", f"backup: {timestamp:%Y-%m-%d %H:%M}"],
            cwd=config.repo_dir,
            config=config,
        )
        committed = True

    pushed = False
    network_offline = not network_ok
    unpushed_before = count_unpushed_commits(config) if network_ok else 0
    if not no_push and network_ok and unpushed_before > 0:
        try:
            run_git(
                ["push", "-u", "origin", config.branch],
                cwd=config.repo_dir,
                config=config,
            )
            pushed = True
        except GitError as exc:
            if is_network_error(exc):
                logger.warning(
                    "backup offline during push: keeping commit local",
                    extra={"error": str(exc)},
                )
                network_offline = True
            else:
                raise

    pending = 0
    if network_offline or (committed and not pushed and not no_push):
        pending = count_unpushed_commits(config)

    return BackupResult(
        dump_path=dump_path,
        sqlite_path=sqlite_path,
        committed=committed,
        pushed=pushed,
        network_offline=network_offline,
        pending_commits=pending,
    )
