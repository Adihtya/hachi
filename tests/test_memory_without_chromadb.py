"""Hachi works without chromadb, which the optional `memory` extra installs.

The subprocess tests block chromadb with `sys.modules["chromadb"] = None` in a fresh
interpreter. Doing that in the test process would poison chromadb for later tests
(BB-3).
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

from hachi.core.memory_provider import effective_backend
from hachi.core.settings import MemorySettings


def _run_without_chromadb(code: str) -> subprocess.CompletedProcess[str]:
    script = "import sys\nsys.modules['chromadb'] = None\n" + textwrap.dedent(code)
    return subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120
    )


def test_chroma_backend_falls_back_to_keyword_memory_without_chromadb() -> None:
    result = _run_without_chromadb(
        """
        import logging
        logging.basicConfig(level=logging.WARNING, stream=sys.stdout, format="%(message)s")
        from hachi.core.memory_provider import describe_backend, resolve_provider
        from hachi.core.settings import MemorySettings
        settings = MemorySettings(backend="chroma")
        print(type(resolve_provider(settings)).__name__)
        print("doctor:", describe_backend(settings))
        """
    )
    assert result.returncode == 0, result.stderr
    assert "FTS5MemoryProvider" in result.stdout
    assert "hachi-og[memory]" in result.stdout
    assert "doctor: fts5_only (keyword only" in result.stdout


def test_hachi_imports_without_chromadb() -> None:
    result = _run_without_chromadb(
        """
        import hachi.cli.main
        import hachi.gateway.fastapi_app
        import hachi.og_engine.engine
        import hachi.tools.file_tools
        print("imported")
        """
    )
    assert result.returncode == 0, result.stderr
    assert "imported" in result.stdout


def test_requested_backend_is_used_when_chromadb_is_installed() -> None:
    assert effective_backend(MemorySettings(backend="chroma")) == "chroma"
    assert effective_backend(MemorySettings(backend="fts5_only")) == "fts5_only"
    assert effective_backend(MemorySettings(backend="in_memory")) == "in_memory"
