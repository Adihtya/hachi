"""Atomic writes, file locks, undo checkpoints, migrations, and file storage.

Code outside this package imports only the names below. The modules inside are
private: ``_atomic_io`` writes files so a crash never leaves half of one,
``_file_lock`` serializes writers across processes, ``_checkpoints`` keeps the
copies that undo restores, ``_migrations`` upgrades SQLite schemas, and ``_files``
stores, scans, and extracts uploaded files.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.storage._atomic_io import (
        ChecksumError,
        atomic_write_chunks,
        atomic_write_json,
        atomic_write_text,
        quarantine_corrupt_file,
    )
    from hachi.core.storage._checkpoints import CheckpointManager
    from hachi.core.storage._file_lock import file_lock
    from hachi.core.storage._files import (
        ContentExtractor,
        FileMeta,
        FileMetaStore,
        FilePipeline,
        LocalStorageProvider,
        NoOpScanner,
        ScanResult,
        StorageProvider,
        VirusScanHook,
        _build_extractor_chain,
        find_extractor,
    )
    from hachi.core.storage._migrations import apply_migrations

_EXPORTS = {
    "ChecksumError": "_atomic_io",
    "atomic_write_chunks": "_atomic_io",
    "atomic_write_json": "_atomic_io",
    "atomic_write_text": "_atomic_io",
    "quarantine_corrupt_file": "_atomic_io",
    "CheckpointManager": "_checkpoints",
    "file_lock": "_file_lock",
    "ContentExtractor": "_files",
    "FileMeta": "_files",
    "FileMetaStore": "_files",
    "FilePipeline": "_files",
    "LocalStorageProvider": "_files",
    "NoOpScanner": "_files",
    "ScanResult": "_files",
    "StorageProvider": "_files",
    "VirusScanHook": "_files",
    "_build_extractor_chain": "_files",
    "find_extractor": "_files",
    "apply_migrations": "_migrations",
}

__all__ = [
    "CheckpointManager",
    "ChecksumError",
    "ContentExtractor",
    "FileMeta",
    "FileMetaStore",
    "FilePipeline",
    "LocalStorageProvider",
    "NoOpScanner",
    "ScanResult",
    "StorageProvider",
    "VirusScanHook",
    "_build_extractor_chain",
    "apply_migrations",
    "atomic_write_chunks",
    "atomic_write_json",
    "atomic_write_text",
    "file_lock",
    "find_extractor",
    "quarantine_corrupt_file",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
