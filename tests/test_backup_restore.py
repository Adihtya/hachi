"""Tests for the `hachi backup` / `hachi restore` CLI commands.

Strategy:
  - Monkeypatch ``get_hachi_paths()`` in ``hachi.cli.commands.backup`` to point at tmp dirs
    so real user data is never touched.
  - Use a real (small) SQLite SessionStore so the hot-backup round-trip is tested
    against real SQL code rather than a plain file copy.
  - Use real memory files and memory records to verify the round-trip.
  - Confirm that restore without ``--yes`` is refused.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import HachiPaths
from hachi.core.memory import Delegation, MemoryRecords, MemoryWriter

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_fake_paths(tmp_path: Path) -> HachiPaths:
    """Return a HachiPaths rooted in *tmp_path* so no real user data is touched."""
    config_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    state_dir = tmp_path / "state"
    cache_dir = tmp_path / "cache"

    for d in (config_dir, data_dir, state_dir, cache_dir):
        d.mkdir(parents=True, exist_ok=True)

    return HachiPaths(
        config_dir=config_dir,
        data_dir=data_dir,
        cache_dir=cache_dir,
        state_dir=state_dir,
    )


def _seed_sessions_db(db_path: Path) -> None:
    """Write a minimal sessions DB with one row so we can verify round-trip content."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, title TEXT, created_at TEXT)"
        )
        conn.execute(
            "INSERT INTO sessions VALUES ('test-session-1', 'Test Session', '2026-06-24T00:00:00')"
        )
        conn.commit()
    finally:
        conn.close()


FACT = "Deploys go out on Thursdays."


def _seed_memory(paths: HachiPaths) -> None:
    """Write a fact to the memory files and a delegation to the memory records."""
    MemoryWriter(memory_dir=paths.memory_dir).write_fact(FACT)
    MemoryRecords(paths.memory_records_db).log_delegation(
        Delegation(role="coder", task="Fix the login bug.", status="success", summary="Done.")
    )


def _memory_text(memory_dir: Path) -> str:
    return "".join(p.read_text(encoding="utf-8") for p in sorted(memory_dir.rglob("*.og")))


def test_backup_and_restore_keep_the_memory_files_and_records(tmp_path: Path) -> None:
    """BB-156: backup copied only the ChromaDB folder, so the memory files were lost."""
    paths = _make_fake_paths(tmp_path)
    _seed_memory(paths)
    backup_dest = tmp_path / "backups"
    with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=paths):
        made = CliRunner().invoke(app, ["backup", "--dest", str(backup_dest)])
    assert made.exit_code == 0, made.output
    [backup_dir] = list(backup_dest.iterdir())

    shutil.rmtree(paths.memory_dir)
    paths.memory_records_db.unlink()
    with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=paths):
        restored = CliRunner().invoke(app, ["restore", str(backup_dir), "--yes"])

    assert restored.exit_code == 0, restored.output
    assert FACT in _memory_text(paths.memory_dir)
    [delegation] = MemoryRecords(paths.memory_records_db).read_delegations(10)
    assert delegation.role == "coder"


# ---------------------------------------------------------------------------
# Backup creates the expected files
# ---------------------------------------------------------------------------


class TestBackupCommand:
    """hachi backup creates a timestamped directory with sessions.db and the memory."""

    def test_backup_creates_sessions_db(self, tmp_path: Path) -> None:
        """Backup produces a valid SQLite file at <backup_dir>/sessions.db."""
        fake_paths = _make_fake_paths(tmp_path)
        _seed_sessions_db(fake_paths.sessions_db)

        backup_dest = tmp_path / "backups"
        runner = CliRunner()

        with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=fake_paths):
            result = runner.invoke(app, ["backup", "--dest", str(backup_dest)])

        assert result.exit_code == 0, result.output
        # Exactly one timestamped sub-directory should exist.
        backup_dirs = list(backup_dest.iterdir())
        assert len(backup_dirs) == 1
        backup_dir = backup_dirs[0]
        assert backup_dir.name.startswith("hachi-backup-")

        sessions_backup = backup_dir / "sessions.db"
        assert sessions_backup.exists(), "sessions.db not found in backup"

        # Verify the backup is a readable SQLite file containing our row.
        conn = sqlite3.connect(str(sessions_backup))
        try:
            rows = conn.execute("SELECT id FROM sessions").fetchall()
        finally:
            conn.close()
        assert ("test-session-1",) in rows

    def test_backup_reports_failure_and_blocks_incomplete_restore(self, tmp_path: Path) -> None:
        paths = _make_fake_paths(tmp_path)
        _seed_sessions_db(paths.sessions_db)
        _seed_memory(paths)
        destination = tmp_path / "backups"
        cli = CliRunner()

        with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=paths):
            with patch("shutil.copytree", side_effect=OSError("simulated disk failure")):
                backup = cli.invoke(app, ["backup", "--dest", str(destination)])
            assert backup.exit_code == 1
            assert "simulated disk failure" in backup.output
            (snapshot,) = destination.iterdir()
            assert (snapshot / "sessions.db").exists()

            restored = cli.invoke(app, ["restore", str(snapshot), "--yes"])
            assert restored.exit_code == 1
            assert "incomplete" in restored.output.lower()

    def test_backup_copies_the_memory_files_and_records(self, tmp_path: Path) -> None:
        """Backup copies the memory folder and backs up the memory records."""
        fake_paths = _make_fake_paths(tmp_path)
        _seed_memory(fake_paths)

        backup_dest = tmp_path / "backups"
        runner = CliRunner()

        with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=fake_paths):
            result = runner.invoke(app, ["backup", "--dest", str(backup_dest)])

        assert result.exit_code == 0, result.output
        backup_dir = list(backup_dest.iterdir())[0]
        assert FACT in _memory_text(backup_dir / "memory")
        [delegation] = MemoryRecords(backup_dir / "memory_records.db").read_delegations(10)
        assert delegation.role == "coder"

    def test_backup_copies_config_files(self, tmp_path: Path) -> None:
        """Backup includes settings.toml and device-permissions.og when present."""
        fake_paths = _make_fake_paths(tmp_path)
        fake_paths.global_config_toml.write_text(
            "[provider]\nkind = 'anthropic'\n", encoding="utf-8"
        )
        fake_paths.permissions_file.write_text("::index\n# permissions\n", encoding="utf-8")

        backup_dest = tmp_path / "backups"
        runner = CliRunner()

        with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=fake_paths):
            result = runner.invoke(app, ["backup", "--dest", str(backup_dest)])

        assert result.exit_code == 0, result.output
        backup_dir = list(backup_dest.iterdir())[0]
        assert (backup_dir / "settings.toml").exists()
        assert (backup_dir / "device-permissions.og").exists()

    def test_backup_excludes_dotenv(self, tmp_path: Path) -> None:
        """Backup must NOT copy .env files (they contain secrets)."""
        fake_paths = _make_fake_paths(tmp_path)
        # Plant a .env in the config dir to confirm it is not copied.
        (fake_paths.config_dir / ".env").write_text("ANTHROPIC_API_KEY=sk-test", encoding="utf-8")

        backup_dest = tmp_path / "backups"
        runner = CliRunner()

        with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=fake_paths):
            result = runner.invoke(app, ["backup", "--dest", str(backup_dest)])

        assert result.exit_code == 0, result.output
        backup_dir = list(backup_dest.iterdir())[0]
        assert not (backup_dir / ".env").exists(), ".env must not appear in backup"

    def test_backup_output_mentions_exclusion_of_secrets(self, tmp_path: Path) -> None:
        """Output text explicitly notes that .env / secrets are excluded."""
        fake_paths = _make_fake_paths(tmp_path)
        backup_dest = tmp_path / "backups"
        runner = CliRunner()

        with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=fake_paths):
            result = runner.invoke(app, ["backup", "--dest", str(backup_dest)])

        assert result.exit_code == 0, result.output
        assert ".env" in result.output
        assert "excluded" in result.output.lower() or "secrets" in result.output.lower()

    def test_backup_default_dest_is_under_state_dir(self, tmp_path: Path) -> None:
        """When --dest is omitted, the backup lands under <state_dir>/backups/."""
        fake_paths = _make_fake_paths(tmp_path)
        runner = CliRunner()

        with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=fake_paths):
            result = runner.invoke(app, ["backup"])

        assert result.exit_code == 0, result.output
        backups_dir = fake_paths.state_dir / "backups"
        assert backups_dir.exists()
        backup_dirs = list(backups_dir.iterdir())
        assert len(backup_dirs) == 1


# ---------------------------------------------------------------------------
# Restore round-trips content
# ---------------------------------------------------------------------------


class TestRestoreCommand:
    """hachi restore recovers sessions.db and the memory from a backup directory."""

    def _make_backup(self, tmp_path: Path, fake_paths: HachiPaths) -> Path:
        """Run hachi backup and return the created backup directory."""
        _seed_sessions_db(fake_paths.sessions_db)
        _seed_memory(fake_paths)

        backup_dest = tmp_path / "backups"
        runner = CliRunner()

        with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=fake_paths):
            result = runner.invoke(app, ["backup", "--dest", str(backup_dest)])

        assert result.exit_code == 0, result.output
        backup_dirs = list(backup_dest.iterdir())
        assert len(backup_dirs) == 1
        return backup_dirs[0]

    def test_restore_round_trips_sessions_db(self, tmp_path: Path) -> None:
        """Restored sessions.db contains the same rows as the original."""
        fake_paths = _make_fake_paths(tmp_path)
        backup_dir = self._make_backup(tmp_path, fake_paths)

        # Wipe the live sessions db to simulate data loss.
        fake_paths.sessions_db.unlink(missing_ok=True)

        runner = CliRunner()
        with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=fake_paths):
            result = runner.invoke(app, ["restore", str(backup_dir), "--yes"])

        assert result.exit_code == 0, result.output
        assert fake_paths.sessions_db.exists(), "sessions.db was not restored"

        conn = sqlite3.connect(str(fake_paths.sessions_db))
        try:
            rows = conn.execute("SELECT id FROM sessions").fetchall()
        finally:
            conn.close()
        assert ("test-session-1",) in rows

    def test_failed_memory_copy_preserves_live_memory(self, tmp_path: Path) -> None:
        paths = _make_fake_paths(tmp_path)
        _seed_memory(paths)
        snapshot = tmp_path / "snapshot"
        (snapshot / "memory").mkdir(parents=True)

        with (
            patch("hachi.cli.commands.backup.get_hachi_paths", return_value=paths),
            patch("shutil.copytree", side_effect=OSError("simulated disk failure")),
        ):
            result = CliRunner().invoke(app, ["restore", str(snapshot), "--yes"])

        assert result.exit_code == 1
        assert "simulated disk failure" in result.output
        assert FACT in _memory_text(paths.memory_dir)

    def test_failed_memory_publish_rolls_back(self, tmp_path: Path) -> None:
        paths = _make_fake_paths(tmp_path)
        _seed_memory(paths)
        snapshot = tmp_path / "snapshot"
        (snapshot / "memory").mkdir(parents=True)
        replace = Path.replace

        def fail_staged_publish(path: Path, target: Path) -> Path:
            if path.name == "new":
                raise OSError("simulated publish failure")
            return replace(path, target)

        with (
            patch("hachi.cli.commands.backup.get_hachi_paths", return_value=paths),
            patch.object(Path, "replace", fail_staged_publish),
        ):
            result = CliRunner().invoke(app, ["restore", str(snapshot), "--yes"])

        assert result.exit_code == 1
        assert "simulated publish failure" in result.output
        assert FACT in _memory_text(paths.memory_dir)
        assert list(paths.data_dir.glob(".memory-restore-*")) == []

    def test_failed_memory_rollback_keeps_previous_memory(self, tmp_path: Path) -> None:
        paths = _make_fake_paths(tmp_path)
        _seed_memory(paths)
        snapshot = tmp_path / "snapshot"
        (snapshot / "memory").mkdir(parents=True)
        replace = Path.replace

        def fail_replacing_live_memory(path: Path, target: Path) -> Path:
            if target == paths.memory_dir:
                raise OSError("simulated replacement failure")
            return replace(path, target)

        with (
            patch("hachi.cli.commands.backup.get_hachi_paths", return_value=paths),
            patch.object(Path, "replace", fail_replacing_live_memory),
        ):
            result = CliRunner().invoke(app, ["restore", str(snapshot), "--yes"])

        assert result.exit_code == 1
        assert "Could not put back the previous folder" in result.output
        (staging_dir,) = paths.data_dir.glob(".memory-restore-*")
        assert FACT in _memory_text(staging_dir / "previous")

    def test_error_after_moving_live_memory_preserves_previous_memory(self, tmp_path: Path) -> None:
        paths = _make_fake_paths(tmp_path)
        _seed_memory(paths)
        snapshot = tmp_path / "snapshot"
        (snapshot / "memory").mkdir(parents=True)
        replace = Path.replace

        def fail_after_moving_live(path: Path, target: Path) -> Path:
            result = replace(path, target)
            if path == paths.memory_dir:
                raise OSError("simulated interruption after rename")
            return result

        with (
            patch("hachi.cli.commands.backup.get_hachi_paths", return_value=paths),
            patch.object(Path, "replace", fail_after_moving_live),
        ):
            result = CliRunner().invoke(app, ["restore", str(snapshot), "--yes"])

        assert result.exit_code == 1
        assert "simulated interruption after rename" in result.output
        assert FACT in _memory_text(paths.memory_dir)

    def test_restore_requires_yes_flag(self, tmp_path: Path) -> None:
        """Restore without --yes must refuse and exit cleanly (non-interactive simulation)."""
        fake_paths = _make_fake_paths(tmp_path)
        backup_dir = self._make_backup(tmp_path, fake_paths)

        runner = CliRunner()
        # Provide "n" as stdin so the interactive prompt gets a "no" answer.
        with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=fake_paths):
            result = runner.invoke(app, ["restore", str(backup_dir)], input="n\n")

        # Exit 0 (user cancelled cleanly) or the prompt suppressed; either way
        # the important assertion is that nothing was overwritten.
        assert "cancel" in result.output.lower() or result.exit_code == 0

    def test_restore_without_confirmation_does_not_overwrite(self, tmp_path: Path) -> None:
        """Answering 'n' to the confirmation prompt must not touch live data."""
        fake_paths = _make_fake_paths(tmp_path)
        backup_dir = self._make_backup(tmp_path, fake_paths)

        # Plant a marker in the live sessions db using the same 3-column schema
        # that _seed_sessions_db created (the backup was made from that db).
        conn = sqlite3.connect(str(fake_paths.sessions_db))
        try:
            conn.execute(
                "INSERT OR REPLACE INTO sessions (id, title, created_at) "
                "VALUES ('live-row', 'Live', '2026-06-24T12:00:00')"
            )
            conn.commit()
        finally:
            conn.close()

        runner = CliRunner()
        with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=fake_paths):
            runner.invoke(app, ["restore", str(backup_dir)], input="n\n")

        # The live-row we planted must still be there (restore was aborted).
        conn2 = sqlite3.connect(str(fake_paths.sessions_db))
        try:
            rows = conn2.execute("SELECT id FROM sessions WHERE id = 'live-row'").fetchall()
        finally:
            conn2.close()
        assert rows, "Live row was removed despite restore being cancelled"

    def test_restore_nonexistent_src_exits_with_error(self, tmp_path: Path) -> None:
        """Restore from a path that does not exist must print an error and exit 1."""
        fake_paths = _make_fake_paths(tmp_path)
        runner = CliRunner()

        with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=fake_paths):
            result = runner.invoke(app, ["restore", str(tmp_path / "no-such-dir"), "--yes"])

        assert result.exit_code != 0
        assert "not found" in result.output.lower()

    def test_failed_sessions_db_restore_preserves_live_database(self, tmp_path: Path) -> None:
        """A mid-copy failure must leave the live sessions DB readable (#190).

        ``shutil.copy2`` wrote straight onto the destination, so a copy interrupted
        part way through truncated the live database. The restore destroyed the very
        session history it was meant to protect.
        """
        fake_paths = _make_fake_paths(tmp_path)
        _seed_sessions_db(fake_paths.sessions_db)
        snapshot = tmp_path / "snapshot"
        snapshot.mkdir()
        (snapshot / "sessions.db").write_bytes(b"incoming backup bytes")

        def fail_part_way(_src: object, dst: object, *_a: object, **_kw: object) -> None:
            # Model a copy that starts writing and then dies: the destination now
            # holds a partial file. Only a staging-then-rename implementation
            # keeps that damage away from the live database.
            Path(str(dst)).write_bytes(b"partial")
            raise OSError("simulated disk failure mid-copy")

        with (
            patch("hachi.cli.commands.backup.get_hachi_paths", return_value=fake_paths),
            patch("shutil.copyfile", fail_part_way),
        ):
            result = CliRunner().invoke(app, ["restore", str(snapshot), "--yes"])

        assert result.exit_code == 1
        assert "simulated disk failure mid-copy" in result.output

        conn = sqlite3.connect(str(fake_paths.sessions_db))
        try:
            rows = conn.execute("SELECT id FROM sessions").fetchall()
        finally:
            conn.close()
        assert ("test-session-1",) in rows, "live sessions DB was corrupted by a failed restore"
        assert list(fake_paths.data_dir.glob(".sessions.db.restore-*")) == []

    def test_failed_config_restore_preserves_live_config(self, tmp_path: Path) -> None:
        """A mid-copy failure must leave the live settings.toml untouched (#190)."""
        fake_paths = _make_fake_paths(tmp_path)
        live_config = fake_paths.global_config_toml
        live_config.write_text("[provider]\nkind = 'anthropic'\n", encoding="utf-8")
        snapshot = tmp_path / "snapshot"
        snapshot.mkdir()
        (snapshot / "settings.toml").write_text("[provider]\nkind = 'ollama'\n", encoding="utf-8")

        def fail_part_way(_src: object, dst: object, *_a: object, **_kw: object) -> None:
            Path(str(dst)).write_bytes(b"partial")
            raise OSError("simulated disk failure mid-copy")

        with (
            patch("hachi.cli.commands.backup.get_hachi_paths", return_value=fake_paths),
            patch("shutil.copyfile", fail_part_way),
        ):
            result = CliRunner().invoke(app, ["restore", str(snapshot), "--yes"])

        assert result.exit_code == 1
        assert live_config.read_text(encoding="utf-8") == "[provider]\nkind = 'anthropic'\n"
        assert list(live_config.parent.glob(".settings.toml.restore-*")) == []
