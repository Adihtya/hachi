"""The built web UI that ``hachi serve`` mounts at the root path.

``npm run build --prefix frontend`` writes the Vite build to ``frontend/dist``, and
the packaging step maps it into this package as ``dist``, so an installed wheel
serves the UI with no Node and no source checkout. The ``dist`` directory inside a
checkout stays empty, because a checkout builds into ``frontend/dist``.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from importlib.resources.abc import Traversable

__all__ = ["resolve_frontend_dist"]

_DIST_DIRECTORY = "dist"
_FRONTEND_DIRECTORY = "frontend"
_INDEX_HTML = "index.html"


def resolve_frontend_dist(
    package_root: Traversable,
    *,
    checkout_root: Path,
    working_directory: Path,
) -> Path | None:
    """Return the directory that holds the built web UI, or None when there is none.

    The build bundled in the installed package wins, because a wheel on a machine
    with no source checkout holds the only copy. A checkout serves
    ``frontend/dist`` after ``npm run build --prefix frontend``, which keeps the
    development flow unchanged.

    Args:
        package_root: The root directory of the installed ``hachi.webui`` package.
        checkout_root: The root of the source checkout, if the command runs in one.
        working_directory: The directory ``hachi serve`` was started from.

    Returns:
        A directory whose ``index.html`` is a file, or None when no build is present.
    """
    # Only a directory with an entry document is a build. An interrupted or stale
    # build leaves the directory behind, and mounting it 404s every app route.
    bundled = package_root.joinpath(_DIST_DIRECTORY)
    if bundled.joinpath(_INDEX_HTML).is_file():
        # A wheel installs unpacked, so the package resource is a real directory
        # that the static file mount can serve.
        return Path(str(bundled))
    for root in (checkout_root, working_directory):
        build = root / _FRONTEND_DIRECTORY / _DIST_DIRECTORY
        if build.joinpath(_INDEX_HTML).is_file():
            return build
    return None
