#!/usr/bin/env python3
"""Verify built PyPI artifacts (wheel + sdist) before publishing.

Guards against BB-94 (a silently empty 15 KB wheel that exited 0 with no ``src/``
and no bundled ``.og`` skills), BB-170 (a wheel that shipped without the built web
UI), and broken package metadata or missing console entry points.

Usage:
    uv run python scripts/verify_dist.py dist/
"""

from __future__ import annotations

import argparse
import re
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

MIN_WHEEL_BYTES = 200_000
MIN_PYTHON_FILES = 100
MIN_OG_SKILLS = 20

#: A Vite content-hashed file, such as ``assets/index-B0a1C2d3.js``. The hash is
#: what lets the browser cache an asset forever, so a build without one is not a
#: Vite build. Vite writes eight characters; six is the floor that rules out a
#: hand-written ``index.js``.
_HASHED_ASSET = re.compile(r"assets/[^/]+-[A-Za-z0-9_-]{6,}\.[A-Za-z0-9]+$")


def _web_ui_errors(names: Sequence[str], artifact_name: str, dist_dir: str) -> list[str]:
    """Return why *names* lack a complete web UI build, or an empty list.

    Args:
        names: The artifact's member names.
        artifact_name: The artifact file name, used in each message.
        dist_dir: The directory inside the artifact that holds the build, relative
            to the artifact root and ending with a slash.

    Returns:
        A message for a missing ``index.html`` or a missing hashed asset, and an
        empty list when the build is complete.
    """
    index_html = f"{dist_dir}index.html"
    if not any(name == index_html or name.endswith(f"/{index_html}") for name in names):
        return [
            f"{artifact_name}: missing the built web UI ({index_html}); "
            "run `npm run build --prefix frontend` before packaging (BB-170)"
        ]
    if not any(_HASHED_ASSET.search(name) and dist_dir in name for name in names):
        return [
            f"{artifact_name}: the web UI under {dist_dir} has no hashed asset, "
            "so it is not a complete build (BB-170)"
        ]
    return []


def verify_wheel(wheel_path: Path) -> list[str]:
    """Return a list of problems found in *wheel_path* (empty == healthy)."""
    errors: list[str] = []
    size = wheel_path.stat().st_size
    if size < MIN_WHEEL_BYTES:
        errors.append(
            f"{wheel_path.name}: suspiciously small ({size:,} bytes < {MIN_WHEEL_BYTES:,}) "
            "and may be empty (BB-94)"
        )

    with zipfile.ZipFile(wheel_path, "r") as zf:
        names = zf.namelist()
        py_files = [n for n in names if n.startswith("hachi/") and n.endswith(".py")]
        og_files = [n for n in names if n.startswith("hachi/default_skills/") and n.endswith(".og")]
        if len(py_files) < MIN_PYTHON_FILES:
            errors.append(
                f"{wheel_path.name}: only {len(py_files)} Python files under hachi/ "
                f"(expected >= {MIN_PYTHON_FILES})"
            )
        if len(og_files) < MIN_OG_SKILLS:
            errors.append(
                f"{wheel_path.name}: only {len(og_files)} .og skills bundled "
                f"(expected >= {MIN_OG_SKILLS})"
            )
        for required in (
            "hachi/cli/main.py",
            "hachi/cli/wizard/__init__.py",
            "hachi/default_skills/brain.og",
            # `hachi serve` resolves the web UI through this package.
            "hachi/webui/__init__.py",
        ):
            if required not in names:
                errors.append(f"{wheel_path.name}: missing required file {required}")
        errors.extend(_web_ui_errors(names, wheel_path.name, "hachi/webui/dist/"))

        ep_files = [n for n in names if n.endswith(".dist-info/entry_points.txt")]
        if not ep_files:
            errors.append(f"{wheel_path.name}: missing dist-info/entry_points.txt")
        else:
            ep_text = zf.read(ep_files[0]).decode("utf-8", errors="replace")
            if "hachi = hachi.cli.main:app" not in ep_text:
                errors.append(f"{wheel_path.name}: missing `hachi` console script entry point")

        if any(".anvaya" in n for n in names):
            errors.append(f"{wheel_path.name}: leaked .anvaya/ scratch files into wheel")

    return errors


def verify_sdist(sdist_path: Path) -> list[str]:
    """Return a list of problems found in *sdist_path* (empty == healthy)."""
    errors: list[str] = []
    with tarfile.open(sdist_path, "r:gz") as tf:
        names = tf.getnames()
        py_files = [n for n in names if "/src/hachi/" in n and n.endswith(".py")]
        og_files = [n for n in names if "/src/hachi/default_skills/" in n and n.endswith(".og")]
        if len(py_files) < MIN_PYTHON_FILES:
            errors.append(
                f"{sdist_path.name}: only {len(py_files)} Python files under src/hachi/ "
                f"(expected >= {MIN_PYTHON_FILES})"
            )
        if len(og_files) < MIN_OG_SKILLS:
            errors.append(
                f"{sdist_path.name}: only {len(og_files)} .og skills under "
                f"src/hachi/default_skills/ (expected >= {MIN_OG_SKILLS})"
            )
        # A wheel built from the sdist takes the UI from here, so an sdist without
        # it produces a wheel without it.
        errors.extend(_web_ui_errors(names, sdist_path.name, "frontend/dist/"))
        if any(".anvaya" in n for n in names):
            errors.append(f"{sdist_path.name}: leaked .anvaya/ scratch files into sdist")
    return errors


def verify_dist_dir(dist_dir: Path) -> list[str]:
    """Verify that *dist_dir* contains healthy wheel and sdist artifacts."""
    if not dist_dir.is_dir():
        return [f"dist directory does not exist: {dist_dir}"]

    wheels = sorted(dist_dir.glob("*.whl"))
    sdists = sorted(dist_dir.glob("*.tar.gz"))
    errors: list[str] = []

    if not wheels:
        errors.append(f"No .whl files found in {dist_dir}")
    if not sdists:
        errors.append(f"No .tar.gz sdist files found in {dist_dir}")

    for whl in wheels:
        errors.extend(verify_wheel(whl))
    for sdist in sdists:
        errors.extend(verify_sdist(sdist))

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify built Hachi PyPI artifacts.")
    parser.add_argument("dist_dir", nargs="?", default="dist", help="Directory containing dist/*")
    args = parser.parse_args(argv)

    dist_path = Path(args.dist_dir)
    errors = verify_dist_dir(dist_path)
    if errors:
        print("Distribution verification FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    wheels = sorted(dist_path.glob("*.whl"))
    sdists = sorted(dist_path.glob("*.tar.gz"))
    for artifact in (*wheels, *sdists):
        print(f"OK  {artifact.name} ({artifact.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
