#!/usr/bin/env python3
"""Verify built PyPI artifacts (wheel + sdist) before publishing.

Guards against BB-94 (a silently empty 15 KB wheel that exited 0 with no ``src/``
and no bundled ``.og`` skills) as well as broken package metadata or missing
console entry points.

Usage:
    uv run python scripts/verify_dist.py dist/
"""

from __future__ import annotations

import argparse
import sys
import tarfile
import zipfile
from pathlib import Path

MIN_WHEEL_BYTES = 200_000
MIN_PYTHON_FILES = 100
MIN_OG_SKILLS = 20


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
        ):
            if required not in names:
                errors.append(f"{wheel_path.name}: missing required file {required}")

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
