"""Migrate a ChromaDB vault to the ``.og`` memory files and the memory records (ADR-0009).

:func:`chroma_to_files` copies each kind of memory to where the file backends keep it:

- workspace facts to ``core_memory.og``, named as ``MemoryWriter.write_fact`` names them;
- the user's profile to ``profile.og`` and the agent's directives to ``agent.og``,
  named as ``_profiles.py`` names them, so saving the same fact again updates it;
- past-session episodes to ``journal/<session>.og``;
- the delegation log and the writes the memory guard blocked to :class:`MemoryRecords`,
  never to the memory files, so recall can't find blocked content.

:func:`migrate_vault_once` runs it the first time the file backends start
with a vault on disk.

Facts are copied whole, with the time the vault saved them. The memory guard
screens each one again, and one it flags goes to the memory records with the
quarantine. The migration is additive and can run again: whatever it already
copied is skipped. A profile can end up with more than its 25 facts, none lost;
Hachi then asks for room before it saves another.
"""

from __future__ import annotations

import datetime
import hashlib
import importlib.util
import json
import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hachi.core.memory._backends import SEMANTIC_MEMORY_INSTALL
from hachi.core.memory._profiles import Profile, profile_node
from hachi.core.memory._records import Delegation, QuarantinedWrite
from hachi.core.memory._writer import MemoryNode, MemoryWriter, _read_node_ids, _route
from hachi.core.memory_guard import scan as guard_scan

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.memory._provider import MemoryProvider
    from hachi.core.memory._records import MemoryRecords
    from hachi.core.memory._vault import MemoryVault
    from hachi.core.paths import HachiPaths

logger = logging.getLogger(__name__)

# How the vault wraps a blocked write before it keeps it.
_UNTRUSTED_START = "BEGIN_UNTRUSTED_CONTENT_JSON\n"
_UNTRUSTED_END = "\nEND_UNTRUSTED_CONTENT_JSON"
# How the vault writes a delegation log entry: "[role] [status] task\nResult: summary".
_DELEGATION_ENTRY = re.compile(
    r"\[(?P<role>[^\]]*)\] \[(?P<status>[^\]]*)\] (?P<task>.*?)\nResult: (?P<summary>.*)",
    re.DOTALL,
)
# Files the exporter wrote before it moved the quarantine and the delegation log to
# the memory records (BB-149). The index still searches them.
_EARLIER_EXPORTS = ("journal/quarantine.og", "journal/delegations.og", "journal/chroma_export.og")
# The folder next to the memory folder that a run moves those files into.
_BACKUP_FOLDER = "memory-export-backup"
# The memory records key that says the vault was copied, and when.
_VAULT_MIGRATED = "vault_migrated_at"
# The claim a process holds while it copies, so two starting at once don't both copy.
_COPY_CLAIM = "vault_copy_claimed"
# How long a claim holds before another process takes it as abandoned.
_COPY_CLAIM_SECONDS = 600.0


@dataclass
class ExportResult:
    """Summary of a migration run.

    Attributes:
        run_ts: When the run started, as an ISO 8601 time.
        exported: Nodes written to the memory files.
        skipped_existing: Nodes and records an earlier run already copied.
        errors: Vault collections that couldn't be read.
        output_files: The memory files written to.
        recorded: Blocked writes and delegations added to the memory records.
        legacy_files: Files an earlier version of this export wrote, where the index
            searched them; ``journal/quarantine.og`` holds blocked content.
        legacy_moved_to: The folder a real run moved them into, out of the memory
            folder; empty for a dry run or when there were none.
    """

    run_ts: str = ""
    exported: int = 0
    skipped_existing: int = 0
    errors: int = 0
    output_files: list[str] = field(default_factory=list)
    recorded: int = 0
    legacy_files: list[str] = field(default_factory=list)
    legacy_moved_to: str = ""

    def __str__(self) -> str:
        return (
            f"ExportResult(exported={self.exported}, recorded={self.recorded}, "
            f"skipped={self.skipped_existing}, errors={self.errors}, "
            f"files={len(self.output_files)})"
        )


@dataclass(frozen=True)
class _Row:
    """One entry of a vault collection."""

    id: str
    document: str
    metadata: dict[str, Any]

    @property
    def timestamp(self) -> str:
        return str(self.metadata.get("timestamp", ""))


def chroma_to_files(
    vault: MemoryVault,
    memory_dir: Path,
    *,
    dry_run: bool = False,
    records: MemoryRecords | None = None,
) -> ExportResult:
    """Copy a vault's memory to the memory files and, given ``records``, the memory records.

    Args:
        vault: A ``MemoryVault``.
        memory_dir: The folder that holds the memory files.
        dry_run: Count what would be copied without writing anything. Blocked writes
            and delegations are counted as if ``records`` were given, including ones
            an earlier run copied.
        records: The store for blocked writes and the delegation log. Without it, a
            real run leaves those in the vault.

    Returns:
        What was copied, skipped, and couldn't be read.
    """
    result = ExportResult(run_ts=datetime.datetime.now(datetime.UTC).isoformat())
    memory_dir = Path(memory_dir)
    clean: list[MemoryNode] = []
    flagged: list[QuarantinedWrite] = []
    for collection, to_node in _NODE_SOURCES:
        for row in _read(vault, collection, result):
            node = to_node(row)
            blocked = _blocked(row, node)
            if blocked is None:
                clean.append(node)
            else:
                flagged.append(blocked)
    _write_nodes(clean, MemoryWriter(memory_dir), memory_dir, result, dry_run=dry_run)
    if records is not None or dry_run:
        _copy_records(vault, records, flagged, result, dry_run=dry_run)
    earlier = [name for name in _EARLIER_EXPORTS if (memory_dir / name).exists()]
    result.legacy_files = [str(memory_dir / name) for name in earlier]
    if earlier and not dry_run:
        result.legacy_moved_to = str(_move_aside(memory_dir, earlier, result.run_ts))
    return result


def _move_aside(memory_dir: Path, names: list[str], run_ts: str) -> Path:
    """Move files out of the memory folder into a backup folder beside it, and return it."""
    stamp = datetime.datetime.fromisoformat(run_ts).strftime("%Y%m%dT%H%M%S%fZ")
    backup = memory_dir.parent / _BACKUP_FOLDER / stamp
    for name in names:
        target = backup / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(memory_dir / name), str(target))
    logger.warning("Moved %d files an earlier export left into %s", len(names), backup)
    return backup


def migrate_vault_once(paths: HachiPaths, records: MemoryRecords) -> ExportResult | None:
    """Copy the ChromaDB vault to the memory files the first time a file backend starts.

    The copy runs once: the memory records note when it finished, and later starts
    skip it. It only adds to the memory files and the records, and leaves the vault
    as it was, so setting ``memory.backend = "chroma"`` again finds everything there.
    Without chromadb the vault can't be read, so it logs how to install it and tries
    again at the next start.

    Args:
        paths: Hachi's folders.
        records: The memory records, which get the blocked writes and the delegation log.

    Another process copying at the same time holds a claim in the memory records, and
    this one skips the copy; a copy that fails gives the claim back.

    Returns:
        What was copied, or None when there was no vault, it was already copied, or
        another process is copying it.
    """
    if records.read_meta(_VAULT_MIGRATED) is not None:
        return None
    # Any account's vault; the one for HACHI_ACCOUNT is checked once it's opened.
    if not any((paths.data_dir / "chroma_vault").glob("**/chroma.sqlite3")):
        return None
    if importlib.util.find_spec("chromadb") is None:
        logger.warning(
            "A ChromaDB memory vault exists, but chromadb isn't installed, so Hachi can't "
            "copy it to the memory files. Install the memory extra (%s), then restart Hachi "
            "or run `hachi memory migrate-files`.",
            SEMANTIC_MEMORY_INSTALL,
        )
        return None
    if not records.claim(_COPY_CLAIM, _COPY_CLAIM_SECONDS):
        logger.info("Another Hachi process is copying the ChromaDB vault")
        return None
    copied: ExportResult | None = None
    try:
        copied = _copy_vault(paths, records)
    finally:
        if copied is None or copied.errors:
            records.release(_COPY_CLAIM)
    return copied


def _copy_vault(paths: HachiPaths, records: MemoryRecords) -> ExportResult | None:
    """Copy the active account's vault, if it has one, and note that it was copied."""
    from hachi.core.memory._vault import MemoryVault

    # Left open: ChromaDB can't reopen a store in a process that closed it, and the
    # chroma backend may open it again in this process.
    vault = MemoryVault(brain_dir=str(paths.data_dir))
    if not (Path(vault.db_path) / "chroma.sqlite3").is_file():
        logger.info("This account has no ChromaDB vault to copy at %s", vault.db_path)
        return None
    result = chroma_to_files(vault, paths.memory_dir, records=records)
    if result.errors == 0:
        records.write_meta(_VAULT_MIGRATED, result.run_ts)
    logger.info("Copied the ChromaDB vault to the memory files: %s", result)
    return result


def copy_vault_at_start(provider: MemoryProvider, paths: HachiPaths) -> None:
    """Copy a ChromaDB vault to the memory files once, when a file backend starts.

    Args:
        provider: The memory provider being started; only the file backends copy.
        paths: Hachi's folders.
    """
    from hachi.core.memory._file_providers import FTS5MemoryProvider
    from hachi.core.memory._records import MemoryRecords

    if not isinstance(provider, FTS5MemoryProvider):
        return
    try:
        migrate_vault_once(paths, MemoryRecords(paths.memory_records_db))
    except Exception:
        # Boundary: starting Hachi keeps going when the copy fails. The next start
        # tries again, and a second copy adds nothing twice.
        logger.exception("Couldn't copy the ChromaDB vault to the memory files")


def _blocked(row: _Row, node: MemoryNode) -> QuarantinedWrite | None:
    """Return the node as a blocked write, under its vault id, if the memory guard flags it."""
    is_safe, threat_id = guard_scan(node.dense)
    if is_safe:
        return None
    return QuarantinedWrite(
        id=f"vault-{row.id}",
        content=node.dense,
        category=str(row.metadata.get("category", node.role)),
        threat_id=threat_id or "unknown",
        created_at=row.timestamp,
    )


def _read(vault: MemoryVault, collection: str, result: ExportResult) -> list[_Row]:
    """Return a vault collection's entries; one that can't be read counts as an error."""
    store = getattr(vault, collection)
    try:
        rows = store.get()
    except Exception:
        # Boundary: ChromaDB raises its own errors, and one unreadable collection
        # shouldn't stop the others from being copied.
        logger.warning("chroma_to_files: could not read %s", collection, exc_info=True)
        result.errors += 1
        return []
    ids = list(rows.get("ids") or [])
    docs = list(rows.get("documents") or [])
    metas = list(rows.get("metadatas") or [])
    return [
        _Row(
            id=str(entry_id),
            document=str(docs[i]) if i < len(docs) else "",
            metadata=dict(metas[i] or {}) if i < len(metas) else {},
        )
        for i, entry_id in enumerate(ids)
    ]


def _fact_node(row: _Row) -> MemoryNode:
    category = str(row.metadata.get("category", "workspace_state"))
    return MemoryNode(
        # The name MemoryWriter.write_fact gives the same text.
        name="fact-" + hashlib.sha256(row.document.encode()).hexdigest()[:12],
        role="task" if category == "task" else "fact",
        dense=row.document,
        keywords=[category, *_extract_keywords(row.document)],
        updated=row.timestamp,
    )


def _profile_node(profile: Profile, default_category: str) -> Callable[[_Row], MemoryNode]:
    def to_node(row: _Row) -> MemoryNode:
        category = str(row.metadata.get("category", default_category))
        return profile_node(profile, row.document, category, updated=row.timestamp)

    return to_node


def _episode_node(row: _Row) -> MemoryNode:
    session_id = str(row.metadata["session_id"])
    return MemoryNode(
        name=f"episode-{session_id}",
        role="episode",
        dense=row.document,
        keywords=["session", "episode"],
        session_id=session_id,
        updated=row.timestamp,
    )


# The vault collections that become memory nodes, and how each entry becomes one.
_NODE_SOURCES: tuple[tuple[str, Callable[[_Row], MemoryNode]], ...] = (
    ("collection", _fact_node),
    ("user_collection", _profile_node("user", "preference")),
    ("agent_profile", _profile_node("agent", "directive")),
    ("episodic_collection", _episode_node),
)


def _write_nodes(
    nodes: list[MemoryNode],
    writer: MemoryWriter,
    memory_dir: Path,
    result: ExportResult,
    *,
    dry_run: bool,
) -> None:
    """Write the nodes the memory files don't hold yet, through the memory guard."""
    new = [node for node in nodes if node.name not in _read_node_ids(_route(node, memory_dir))]
    result.skipped_existing += len(nodes) - len(new)
    if dry_run:
        result.exported += len(new)
        return
    result.exported += writer.write_nodes(new)
    result.output_files = sorted({str(_route(node, memory_dir)) for node in new})


def _copy_records(
    vault: MemoryVault,
    records: MemoryRecords | None,
    flagged: list[QuarantinedWrite],
    result: ExportResult,
    *,
    dry_run: bool,
) -> None:
    """Copy the blocked writes, the flagged facts, and the delegation log under vault ids."""
    blocked = flagged + [
        QuarantinedWrite(
            id=f"vault-{row.id}",
            content=_unwrapped(row.document),
            category=str(row.metadata.get("category", "workspace_state")),
            threat_id=str(row.metadata.get("threat_id", "unknown")),
            created_at=row.timestamp,
        )
        for row in _read(vault, "quarantine_collection", result)
    ]
    delegations = _read(vault, "delegation_collection", result)
    if dry_run or records is None:
        result.recorded += len(blocked) + len(delegations)
        return
    for write in blocked:
        _count(result, added=records.import_quarantined(write))
    for row in delegations:
        added = records.import_delegation(f"vault-{row.id}", _delegation(row), row.timestamp)
        _count(result, added=added)


def _count(result: ExportResult, *, added: bool) -> None:
    if added:
        result.recorded += 1
    else:
        result.skipped_existing += 1


def _unwrapped(document: str) -> str:
    """Return the text the vault blocked, without the envelope it keeps it in."""
    start = document.find(_UNTRUSTED_START)
    end = document.rfind(_UNTRUSTED_END)
    if start == -1 or end < start:
        return document
    try:
        return str(json.loads(document[start + len(_UNTRUSTED_START) : end]))
    except json.JSONDecodeError:
        return document


def _delegation(row: _Row) -> Delegation:
    """Rebuild a delegation from a vault log entry's text and metadata."""
    entry = _DELEGATION_ENTRY.fullmatch(row.document)
    meta = row.metadata
    return Delegation(
        role=str(meta.get("role", entry["role"] if entry else "unknown")),
        task=entry["task"] if entry else row.document,
        status=str(meta.get("status", entry["status"] if entry else "unknown")),
        summary=entry["summary"] if entry else "",
        duration_seconds=float(meta.get("duration") or 0.0),
        iterations=int(meta.get("iterations") or 0),
        tokens=int(meta.get("tokens") or 0),
    )


def _extract_keywords(content: str, max_kw: int = 5) -> list[str]:
    """Extract top-N significant words from content as keywords."""
    _STOPWORDS = {
        "the",
        "a",
        "an",
        "and",
        "or",
        "but",
        "in",
        "on",
        "at",
        "to",
        "for",
        "of",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "by",
        "with",
        "from",
        "this",
        "that",
        "it",
        "i",
        "you",
        "we",
        "they",
        "my",
        "your",
        "our",
        "has",
        "have",
        "had",
        "not",
        "no",
        "can",
        "will",
        "do",
        "does",
    }
    words = [w.strip(".,;:!?\"'()[]{}").lower() for w in content.split() if len(w) > 3]
    seen: list[str] = []
    for w in words:
        if w not in _STOPWORDS and w not in seen:
            seen.append(w)
        if len(seen) >= max_kw:
            break
    return seen
