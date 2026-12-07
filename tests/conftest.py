"""Shared pytest fixtures for the Hachi test suite.

Autouse fixtures here reset process-level singletons between tests so that
tests that boot an in-process gateway (test_cockpit_gaps.py,
test_cockpit_live_refresh.py, test_cockpit_chat_live.py, etc.) do not leave
a stale ProcessSharedServices instance behind for later tests.

``ProcessSharedServices._INSTANCES`` is a module-level dict, and every call to
``ProcessSharedServices.get_or_create()`` stores its singleton there. A
function-scoped fixture calls ``ProcessSharedServices.clear()`` before each test,
so every test that calls ``get_or_create()`` or ``instance()`` starts with a clean
slate, and a session-scoped fixture drains the dict once after the whole run.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

import pytest

# Test hermeticity: hachi.cli.main merges <cwd>/.env and the config-dir .env into
# os.environ at IMPORT time. During a full pytest run that pulls the developer's
# real provider keys (ANTHROPIC_API_KEY, etc.) into the process, which flips
# import-time skipif guards on live-gateway tests (flaky, order-dependent
# failures) and leaks real secrets into the test process. Disable the autoload
# before any test module imports hachi.cli.main. Export
# HACHI_DISABLE_DOTENV_AUTOLOAD=0 to opt back in for a local debugging run.
os.environ.setdefault("HACHI_DISABLE_DOTENV_AUTOLOAD", "1")

# Test hermeticity: HACHI_SECRET_STORE selects the secret-store backend. Pin it to
# the default so a developer who exported it does not change which store the suite
# exercises; a test that wants the .env backend sets it with monkeypatch.setenv.
os.environ["HACHI_SECRET_STORE"] = ""

# Test hermeticity: no test may write to the developer's REAL Hachi config dir.
# Several tests reach get_hachi_paths() / ensure_workspace() without passing
# explicit paths, so a plain `uv run pytest` used to create and mutate
# ~/Library/Application Support/hachi (settings.toml, sessions.db,
# device-permissions.og), so running the suite silently overwrote the
# config of a Hachi the developer had actually installed and set up. Redirect
# HOME (and the XDG dirs platformdirs consults on Linux) to a throwaway tree
# before any hachi module is imported, because module-level constants such as
# permissions._HOME are captured at import time.
# Set HACHI_PYTEST_REAL_HOME=1 to opt out (e.g. to debug against real state).
# Path.home() reads HOME on POSIX and USERPROFILE on Windows, where HOME is often unset.
_REAL_HOME = str(Path.home())
if os.environ.get("HACHI_PYTEST_REAL_HOME") != "1":
    _HERMETIC_HOME = tempfile.mkdtemp(prefix="hachi-pytest-home-")
    for _var, _sub in (
        ("HOME", None),
        ("XDG_CONFIG_HOME", ".config"),
        ("XDG_DATA_HOME", ".local/share"),
        ("XDG_CACHE_HOME", ".cache"),
        ("XDG_STATE_HOME", ".local/state"),
    ):
        _target = _HERMETIC_HOME if _sub is None else os.path.join(_HERMETIC_HOME, _sub)
        os.makedirs(_target, exist_ok=True)
        os.environ[_var] = _target
    if os.name == "nt":
        # Windows ignores HOME: Path.home() reads USERPROFILE, and platformdirs asks the
        # shell for the AppData folders. platformdirs honors its WIN_PD_OVERRIDE_*
        # variables first, so set those rather than APPDATA and LOCALAPPDATA, which
        # tools such as uv also use for their caches.
        for _var, _sub in (
            ("USERPROFILE", None),
            ("WIN_PD_OVERRIDE_APPDATA", os.path.join("AppData", "Roaming")),
            ("WIN_PD_OVERRIDE_LOCAL_APPDATA", os.path.join("AppData", "Local")),
        ):
            _target = _HERMETIC_HOME if _sub is None else os.path.join(_HERMETIC_HOME, _sub)
            os.makedirs(_target, exist_ok=True)
            os.environ[_var] = _target
    # Keep the real home reachable for the regression guard below. atexit runs
    # after pytest's own shutdown, so open file handles are already closed.
    os.environ["HACHI_PYTEST_REAL_HOME"] = _REAL_HOME
    atexit.register(shutil.rmtree, _HERMETIC_HOME, True)

# Cockpit/live-gateway tests boot a real in-process uvicorn + orchestrator and POST
# /sessions, which does heavy synchronous skill-engine and memory init. On a cold
# Windows process (uncached imports) or under full-suite load, that can exceed
# GatewayClient's 15s default and raise a transport timeout: the deterministic-looking
# "cockpit flakiness". Grant a generous client timeout for the test process so session
# creation reliably completes. Production keeps the 15s default (this only sets the
# env override).
os.environ.setdefault("HACHI_GATEWAY_CLIENT_TIMEOUT", "90")


@pytest.fixture()
def anthropic_test_key(monkeypatch) -> str:
    """Set a placeholder ``ANTHROPIC_API_KEY`` for tests that must *build* a client.

    The suite deliberately runs without real credentials, and ``AnthropicClient``
    raises ``ValueError`` when no key resolves. Other code depends on that fail-fast (boot uses
    it to fall back to the primary model, and ``_make_boot_client`` uses it to decide
    it must install a placeholder client). Tests that exercise a code path *past*
    credential resolution opt in to this fixture explicitly rather than by default,
    so the keyless path stays the default condition under test.
    """
    key = "sk-ant-test-placeholder-not-a-real-key"
    monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    return key


@pytest.fixture(autouse=True)
def _reset_process_shared_services() -> None:  # type: ignore[return]
    """Clear the ProcessSharedServices singleton cache before each test.

    Runs before the test body (setup phase). Each test that boots a runtime shuts
    it down in its own teardown (runtime.shutdown() + server.stop()).
    """
    try:
        from hachi.gateway.shared_services import ProcessSharedServices

        ProcessSharedServices.clear()
    except ImportError:
        # Package not yet importable (e.g. missing dependency in partial CI env).
        pass
    yield  # run the test
    # No post-test cleanup here: _flush_shared_services_at_session_end handles WAL flush.


@pytest.fixture(autouse=True)
def _restore_os_environ():  # type: ignore[no-untyped-def]
    """Snapshot os.environ before each test and restore it after.

    Tests occasionally mutate os.environ directly (or trigger production code
    that writes HACHI_* vars), and
    pytest's monkeypatch only undoes vars IT set. Without this, a leaked var
    (e.g. HACHI_SMTP_PORT='value-for-...') pollutes later tests and makes the
    full-suite gate order-dependent. Diff-based restore (no clear()) avoids a
    window where concurrent in-process-gateway threads observe an empty env.
    """
    snapshot = dict(os.environ)
    yield
    # Remove keys the test added that weren't present before.
    for key in list(os.environ.keys()):
        if key not in snapshot:
            del os.environ[key]
    # Restore keys that were changed or deleted during the test.
    for key, value in snapshot.items():
        if os.environ.get(key) != value:
            os.environ[key] = value


@pytest.fixture(autouse=True, scope="session")
def _flush_shared_services_at_session_end() -> None:  # type: ignore[return]
    """Drop every ProcessSharedServices singleton once after all tests complete."""
    yield  # run all tests first
    try:
        from hachi.gateway.shared_services import ProcessSharedServices

        ProcessSharedServices.shutdown_all()
    except Exception:
        pass
