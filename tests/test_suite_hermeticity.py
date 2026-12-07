"""Guard for test-suite hermeticity: `pytest` must not touch real user state.

Running the suite used to create and mutate the developer's real Hachi config dir
(``~/Library/Application Support/hachi`` on macOS, ``~/.config/hachi`` on Linux):
``settings.toml``, ``sessions.db`` and ``device-permissions.og`` all had their
mtimes bumped by a plain ``uv run pytest``. That silently overwrites the config of
a Hachi someone has actually installed and set up, which is especially nasty
right after following the install guide.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hachi.core.config import get_hachi_paths


def test_suite_uses_a_throwaway_config_dir_not_the_real_home() -> None:
    real_home = os.environ.get("HACHI_PYTEST_REAL_HOME")
    if not real_home:
        pytest.skip("hermetic HOME redirect disabled via HACHI_PYTEST_REAL_HOME=1")

    # The throwaway home can itself sit inside the real one (the temp folder is under the
    # user profile on Windows), so assert the config dir is inside the throwaway home.
    config_dir = get_hachi_paths().config_dir
    assert config_dir.is_relative_to(Path(os.environ["HOME"])), (
        f"tests resolve the real user config dir ({config_dir}); running the suite "
        "would overwrite an installed Hachi's settings, sessions and permissions"
    )
    # And it really is redirected, not merely somewhere odd.
    assert os.environ["HOME"] != real_home
