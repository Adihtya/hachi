"""Dependency-usage policy guards.

These guards parse the AST rather than grepping, so an import or a keyword can't
hide behind an alias or a different import form.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"


def _python_sources() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def _parse(path: Path) -> ast.Module:
    # utf-8-sig: one source file (client/models.py) carries a UTF-8 BOM, which
    # ast.parse rejects as a non-printable character.
    return ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))


def test_no_trust_remote_code_argument() -> None:
    """`trust_remote_code` runs code from a model repository, so Hachi never passes it."""
    offenders: list[str] = []
    for path in _python_sources():
        tree = _parse(path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "trust_remote_code":
                        offenders.append(f"{path.relative_to(SRC.parent)}:{node.lineno}")
            elif isinstance(node, ast.Dict):
                for key in node.keys:
                    if isinstance(key, ast.Constant) and key.value == "trust_remote_code":
                        offenders.append(f"{path.relative_to(SRC.parent)}:{node.lineno}")
    assert not offenders, "trust_remote_code must never be passed:\n  " + "\n  ".join(offenders)


def test_no_source_file_imports_chromadb() -> None:
    """Nothing in ``src`` imports chromadb, at any scope."""

    def _imports_chromadb(node: ast.AST) -> bool:
        if isinstance(node, ast.Import):
            return any(alias.name.split(".")[0] == "chromadb" for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            return (node.module or "").split(".")[0] == "chromadb"
        return False

    hits = [
        f"{path.relative_to(SRC.parent)}:{node.lineno}"
        for path in _python_sources()
        for node in ast.walk(_parse(path))
        if _imports_chromadb(node)
    ]
    assert not hits, "chromadb must not be imported:\n  " + "\n  ".join(hits)
