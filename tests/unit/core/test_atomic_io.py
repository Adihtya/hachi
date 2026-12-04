"""atomic_write_chunks writes a stream to a file only when its hash matches."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from hachi.core.atomic_io import ChecksumError, atomic_write_chunks


def test_writes_the_chunks_when_the_hash_matches(tmp_path: Path) -> None:
    target = tmp_path / "models" / "model.bin"
    atomic_write_chunks(target, [b"abc", b"def"], sha256=hashlib.sha256(b"abcdef").hexdigest())
    assert target.read_bytes() == b"abcdef"


def test_a_wrong_hash_leaves_the_old_file_and_no_temp_file(tmp_path: Path) -> None:
    target = tmp_path / "model.bin"
    target.write_bytes(b"old")
    with pytest.raises(ChecksumError):
        atomic_write_chunks(target, [b"new"], sha256=hashlib.sha256(b"other").hexdigest())
    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["model.bin"]
