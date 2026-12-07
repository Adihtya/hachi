"""Bounded secret-store writes, so a locked OS keychain cannot freeze the caller."""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from hachi.core.security._secret_store import SecretStore

logger = logging.getLogger(__name__)

# How long a caller waits for one secret-store write and its read-back.
# A locked macOS Keychain opens its unlock prompt inside the Security framework
# call, where Python cannot interrupt it, so this is the longest a prompt in the
# terminal waits before the key goes to the .env fallback instead.
SECRET_STORE_TIMEOUT_S: float = 5.0


class SecretStoreTimeoutError(HachiError):
    """The secret store did not answer within the timeout."""


def set_secret_with_timeout(
    store: SecretStore,
    name: str,
    value: str,
    *,
    timeout_s: float,
) -> bool:
    """Store *value* under *name* and confirm the read-back, within *timeout_s*.

    The write runs on a daemon worker because a locked keychain blocks inside an
    OS call that Python cannot interrupt: joining it would hold the terminal for
    as long as the keychain prompt stays open.
    After a timeout a worker that finishes later still writes the value, which is
    harmless because the caller falls back to the same credential.

    Args:
        store: The secret store to write to.
        name: The name to store the value under, such as ``ANTHROPIC_API_KEY``.
        value: The secret to store. It is passed to the store and never logged.
        timeout_s: How long to wait for the write and the read-back together.

    Returns:
        Whether reading *name* back returned *value*.

    Raises:
        SecretStoreTimeoutError: The store was still busy after *timeout_s*.
        Exception: Whatever the store raised, re-raised in the caller's thread.
    """
    outcome: list[bool] = []
    failure: list[Exception] = []

    def _write() -> None:
        # A thread Hachi owns must not die on a store error, so the caller can
        # report it and fall back instead of losing the key.
        try:
            store.set(name, value)
            outcome.append(store.get(name) == value)
        except Exception as exc:  # noqa: BLE001 - re-raised in the caller's thread
            failure.append(exc)

    worker = threading.Thread(target=_write, name="hachi-secret-store", daemon=True)
    worker.start()
    worker.join(timeout_s)
    if worker.is_alive():
        logger.warning("secret_store: %s did not answer within %.1fs", name, timeout_s)
        raise SecretStoreTimeoutError(f"the secret store did not answer within {timeout_s:.1f}s")
    if failure:
        raise failure[0]
    return bool(outcome) and outcome[0]
