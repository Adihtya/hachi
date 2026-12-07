"""Finding the built web UI that ``hachi serve`` mounts and the guided setup offers."""

from __future__ import annotations

from importlib import resources
from pathlib import Path

from hachi.webui import resolve_frontend_dist

__all__ = ["find_frontend_dist"]

#: Directories between this file and a source checkout: ``cli``, ``hachi``, and ``src``.
_CHECKOUT_ROOT_DEPTH = 3


def _checkout_root() -> Path:
    """Return the root of the source checkout this CLI runs from.

    A wheel installs into site-packages, where no checkout exists and the packaged build
    wins the lookup anyway, so this path only has to be right for a checkout.
    """
    return Path(__file__).resolve().parents[_CHECKOUT_ROOT_DEPTH]


def find_frontend_dist() -> Path | None:
    """Return the built web UI this Hachi can serve, or None when it has none.

    ``hachi serve`` and the guided setup both ask this question, so they agree on
    whether a browser would land on a working page.

    Returns:
        The directory whose ``index.html`` the gateway mounts, or None.
    """
    return resolve_frontend_dist(
        resources.files("hachi.webui"),
        checkout_root=_checkout_root(),
        working_directory=Path.cwd(),
    )
