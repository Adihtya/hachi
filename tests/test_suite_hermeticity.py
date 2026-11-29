"""Guard for test-suite hermeticity: `pytest` must not touch real user state.

Running the suite used to create and mutate the developer's real Hachi config dir
(``~/Library/Application Support/hachi`` on macOS, ``~/.config/hachi`` on Linux) —
``settings.toml``, ``sessions.db`` and ``device-permissions.og`` all had their
mtimes bumped by a plain ``uv run pytest``. That silently overwrites the config of
a Hachi someone has actually installed and set up, which is especially nasty
right after following the install guide.
"""

from __future__ import annotations

import os

import pytest

from hachi.core.paths import get_hachi_paths


def test_suite_uses_a_throwaway_config_dir_not_the_real_home() -> None:
    real_home = os.environ.get("HACHI_PYTEST_REAL_HOME")
    if not real_home:
        pytest.skip("hermetic HOME redirect disabled via HACHI_PYTEST_REAL_HOME=1")

    config_dir = str(get_hachi_paths().config_dir)
    assert not config_dir.startswith(real_home.rstrip("/") + "/"), (
        f"tests resolve the real user config dir ({config_dir}); running the suite "
        "would overwrite an installed Hachi's settings, sessions and permissions"
    )
    # And it really is redirected, not merely somewhere odd.
    assert os.environ["HOME"] != real_home
