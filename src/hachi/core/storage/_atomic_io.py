"""Shared atomic file writes and corrupt-file quarantine helpers.

JSON-backed state stores (``security/_secret_store.py``'s encrypted-file/metadata stores,
``config/_onboarding.py``'s ``onboarding_state.json``, the OG engine's
``skill_usage.json``) use these helpers. A plain ``Path.write_text`` is not
atomic, so a crash/kill mid-write (or a full disk) can leave a truncated/corrupt
JSON file on disk. Combined with a read path that swallows any parse error and
returns an empty/default value, this is a self-wipe hazard: corrupt read → empty
in-memory state → next write persists the empty state, permanently destroying
whatever was on disk before the crash.

This module uses the same pattern as :class:`hachi.jobs.scheduler.ScheduleStore`
and :class:`hachi.core.storage.CheckpointManager`: write to a sibling temp
file in the *same* directory, then :func:`os.replace` onto the final path.
``os.replace`` is atomic on both POSIX and Windows (same-volume), so a crash
mid-write either leaves the old file completely intact or the new file
completely written, never a half-written file.

Use :func:`atomic_write_json` for the write side and :func:`quarantine_corrupt_file`
on the read side, immediately when a parse error is detected and *before* any
subsequent write can happen. This turns a silent data-loss cascade into a
recoverable, inspectable ``<path>.corrupt-<timestamp>`` sibling file.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = logging.getLogger(__name__)


def atomic_write_json(path: Path, payload: Any, *, indent: int | None = 2) -> None:
    """Write *payload* as JSON to *path* atomically.

    Writes to a temp file created alongside *path* (same directory, so
    ``os.replace`` stays on one filesystem/volume) and then atomically renames
    it onto *path*. A crash/kill mid-write leaves the original file untouched;
    it never observes a partially-written or empty file.

    Args:
        path:    Destination file path. Parent directory is created if missing.
        payload: JSON-serializable value to write.
        indent:  Passed through to :func:`json.dumps` (``None`` for compact output).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=indent, default=str)

    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}-",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
    except Exception:
        # Best-effort cleanup of the temp file on failure.
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class ChecksumError(HachiError):
    """A written file's SHA-256 hash didn't match the expected one."""

    def __init__(self, path: Path) -> None:
        """Create the error.

        Args:
            path: The file that wasn't written.
        """
        super().__init__(f"{path} doesn't match its expected SHA-256 hash", code="io.checksum")


def atomic_write_chunks(path: Path, chunks: Iterable[bytes], *, sha256: str) -> None:
    """Write a stream of bytes to *path* atomically, if its SHA-256 hash matches.

    The bytes go to a temp file alongside *path*, which replaces *path* only when the
    hash of everything written equals *sha256*. On any failure the temp file is
    removed and *path* is left as it was.

    Args:
        path: Destination file path. Parent directory is created if missing.
        chunks: The bytes to write, in order.
        sha256: The expected hash, as lowercase hex.

    Raises:
        ChecksumError: When the hash doesn't match.
        OSError: When the file can't be written.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-", suffix=".tmp")
    digest = hashlib.sha256()
    try:
        with os.fdopen(fd, "wb") as fh:
            for chunk in chunks:
                digest.update(chunk)
                fh.write(chunk)
        if digest.hexdigest() != sha256:
            raise ChecksumError(path)
        Path(tmp_name).replace(path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def atomic_write_text(path: Path, text: str) -> None:
    """Write UTF-8 *text* to *path* atomically.

    Args:
        path: Destination file path. Parent directory is created if missing.
        text: The new contents.
    """
    data = text.encode("utf-8")
    atomic_write_chunks(path, [data], sha256=hashlib.sha256(data).hexdigest())


def quarantine_corrupt_file(path: Path) -> Path | None:
    """Rename an unparseable state file out of the way so it is never clobbered.

    Call this from a read path's ``except`` branch (before returning an empty
    or default value) so the corrupt file is preserved for inspection/recovery
    instead of being silently overwritten by the next write with fresh/empty
    state.

    Returns the quarantine path, or ``None`` if *path* did not exist (nothing
    to quarantine).
    """
    if not path.exists():
        return None
    quarantine_path = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
    try:
        os.replace(path, quarantine_path)
    except OSError:
        logger.warning("Failed to quarantine corrupt state file %s", path, exc_info=True)
        return None
    logger.warning(
        "State file %s was unparseable; quarantined to %s so the next write doesn't "
        "silently overwrite it with empty/default state.",
        path,
        quarantine_path,
    )
    return quarantine_path
