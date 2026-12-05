"""Memory source files make no false at-rest-encryption claims (static check)."""

from __future__ import annotations

from pathlib import Path


class TestNoFalseEncryptionClaims:
    """None of the target source files may claim at-rest encryption."""

    _TARGET_FILES = [
        Path("src/hachi/tools/memory_tools.py"),
        Path("src/hachi/core/memory/_session.py"),
        Path("src/hachi/core/memory/_file_providers.py"),
        Path("src/hachi/core/memory/_writer.py"),
    ]

    def _repo_root(self) -> Path:
        return Path(__file__).parent.parent

    def test_no_encrypt_claims_in_target_files(self) -> None:
        """None of the target files contain claims about at-rest encryption."""
        import re

        # Patterns that would constitute a false claim
        bad_patterns = [
            r"encrypt(ed|s|ion)?\s+(at[\s-]rest|on[\s-]disk|storage)",
            r"data[\s-]+at[\s-]rest[\s-]+is[\s-]+encrypt",
            r"stores?[\s\w]*encrypt",
            r"AES[\-\d]+\s+encrypt",
        ]
        compiled = [re.compile(p, re.IGNORECASE) for p in bad_patterns]

        root = self._repo_root()
        violations: list[str] = []
        for rel_path in self._TARGET_FILES:
            full = root / rel_path
            if not full.exists():
                continue
            text = full.read_text(encoding="utf-8")
            for pat in compiled:
                for m in pat.finditer(text):
                    line_no = text[: m.start()].count("\n") + 1
                    violations.append(f"{rel_path}:{line_no}: {m.group(0)!r}")

        assert not violations, (
            "False at-rest-encryption claims found in source files:\n" + "\n".join(violations)
        )
