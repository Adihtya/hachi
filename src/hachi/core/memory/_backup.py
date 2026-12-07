"""Back up the memory files and the memory records kept beside them.

They are the only copy of long-term memory, so every backup holds them (BB-156). The
keyword and vector index is rebuilt from the memory files, so a backup leaves it out
(ADR-0009).
"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

from hachi.core.memory._records import MemoryRecords

if TYPE_CHECKING:
    from pathlib import Path

    from hachi.core.config import HachiPaths

MEMORY_FOLDER = "memory"
RECORDS_FILE = "memory_records.db"


def back_up_memory(paths: HachiPaths, backup_dir: Path) -> list[str]:
    """Copy the memory files and the memory records into *backup_dir*.

    Args:
        paths: Where the memory files and records live.
        backup_dir: The backup's folder; it must exist.

    Returns:
        One line per item for the backup's manifest, saying what was copied or skipped.

    Raises:
        OSError: When a memory file can't be copied.
        sqlite3.Error: When the memory records can't be backed up.
    """
    lines = []
    if paths.memory_dir.exists():
        shutil.copytree(paths.memory_dir, backup_dir / MEMORY_FOLDER)
        lines.append(f"  {MEMORY_FOLDER}/  ({paths.memory_dir})")
    else:
        lines.append(f"  {MEMORY_FOLDER}/  (skipped: not yet created)")
    if paths.memory_records_db.exists():
        MemoryRecords(paths.memory_records_db).backup(backup_dir / RECORDS_FILE)
        lines.append(f"  {RECORDS_FILE}  ({paths.memory_records_db})")
    else:
        lines.append(f"  {RECORDS_FILE}  (skipped: not yet created)")
    return lines
