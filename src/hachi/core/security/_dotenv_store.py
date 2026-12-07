"""The ``.env`` secret store: one place that reads and writes Hachi's config-dir env file."""

from __future__ import annotations

import sys
from contextlib import suppress
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from hachi.core.security._secret_store import SecretMetadata, _MetadataStore


def read_dotenv_value(env_file: Path, name: str) -> str | None:
    """Return the value stored under *name* in *env_file*, or None when it is not set."""
    prefix = f"{name}="
    for line in _lines(env_file):
        stripped = line.strip()
        if stripped.startswith(prefix):
            return stripped[len(prefix) :].strip().strip('"').strip("'")
    return None


def write_dotenv_value(env_file: Path, name: str, value: str) -> None:
    """Upsert ``name=value`` in *env_file*, leaving other lines as they are.

    The file holds secrets, so it stays at mode 0600 on POSIX.
    """
    kept = [line for line in _lines(env_file) if not line.strip().startswith(f"{name}=")]
    _rewrite(env_file, [*kept, f"{name}={value}"])


def remove_dotenv_value(env_file: Path, name: str) -> bool:
    """Delete ``name=...`` from *env_file*, and report whether a line was removed."""
    lines = _lines(env_file)
    kept = [line for line in lines if not line.strip().startswith(f"{name}=")]
    if len(kept) == len(lines):
        return False
    _rewrite(env_file, kept)
    return True


def _lines(env_file: Path) -> list[str]:
    if not env_file.exists():
        return []
    return env_file.read_text(encoding="utf-8").splitlines()


def _rewrite(env_file: Path, lines: list[str]) -> None:
    if not lines and not env_file.exists():
        return
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if sys.platform != "win32":
        # A wallet file that cannot be made private is still better than a lost key,
        # so a filesystem without POSIX modes keeps the file as written.
        with suppress(OSError):
            env_file.chmod(0o600)


class DotenvSecretStore:
    """Secret store backed by the ``0600`` ``.env`` file in Hachi's config directory.

    Hachi's CLI merges that file into the process environment at startup, so a key
    stored here is found by later runs without the OS keychain.
    ``HACHI_SECRET_STORE=dotenv`` selects it, which keeps a locked or prompting
    Keychain off the path entirely.
    """

    def __init__(self, env_file: Path, metadata_store: _MetadataStore | None = None) -> None:
        self._env_file = env_file
        self._metadata = metadata_store

    def get(self, name: str) -> str | None:
        """Return the value stored under *name* in the file, if any."""
        return read_dotenv_value(self._env_file, name)

    def set(self, name: str, value: str, metadata: SecretMetadata | None = None) -> None:
        """Store *value* under *name*, and record where it lives."""
        write_dotenv_value(self._env_file, name, value)
        if self._metadata is not None:
            self._metadata.upsert(
                name,
                {
                    "name": name,
                    "backend": "dotenv",
                    "labels": (metadata or {}).get("labels", {}),
                },
            )

    def delete(self, name: str) -> None:
        """Remove *name* from the file and from the metadata."""
        remove_dotenv_value(self._env_file, name)
        if self._metadata is not None:
            self._metadata.delete(name)

    def list_metadata(self) -> list[SecretMetadata]:
        """Return stored metadata rows (empty if no metadata store configured)."""
        if self._metadata is None:
            return []
        return self._metadata.all()

    def healthcheck(self) -> dict[str, str]:
        """Report that the file backend is in use; it needs no external service."""
        return {"status": "ok", "backend": "dotenv"}
