"""Structural guards for the installer scripts and the root launcher shims.

These are not behavior tests: a real end-to-end install needs the repository to
be reachable and public. They lock the specific properties whose absence caused
real, reproduced defects (see docs/bug-bank.md BB-93) so they cannot silently
regress:

* `git` inheriting a pipe's stdin under `curl … | bash`, which consumes the rest
  of the script and hangs forever on a credential prompt.
* `git` prompting for credentials at all (hangs with no TTY).
* the PowerShell installer assuming `uv` is on PATH straight after installing it
  (upstream only edits the registry, so `uv sync` aborts).
* the guided setup being launched when no human is present.
* the POSIX launcher shim hard-coding the Windows venv layout.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SH = REPO_ROOT / "install.sh"
INSTALL_PS1 = REPO_ROOT / "install.ps1"
SHIM = REPO_ROOT / "hachi"


# ── bash discovery (portable across Git Bash / cmd / PowerShell / WSL hosts) ──


def _find_bash() -> str | None:
    """Return a bash that can natively run install.sh, or None (tests skip).

    On Windows, ``shutil.which("bash")`` from cmd/PowerShell frequently returns
    ``C:\\Windows\\System32\\bash.exe`` : the WSL launcher, which cannot read
    Windows paths or inherit our environment. Skip that one, prefer Git for
    Windows' bash, and verify the candidate actually works before using it.
    """
    candidates: list[str] = []
    found = shutil.which("bash")
    if found:
        candidates.append(found)

    if sys.platform == "win32":
        git = shutil.which("git")
        if git:  # <git root>/cmd/git.exe -> <git root>/bin/bash.exe
            candidates.append(str(Path(git).resolve().parent.parent / "bin" / "bash.exe"))
        for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(var)
            if base:
                candidates.append(str(Path(base) / "Git" / "bin" / "bash.exe"))

    for candidate in candidates:
        low = candidate.lower().replace("/", "\\")
        if "\\windows\\system32\\" in low or "\\windowsapps\\" in low:
            continue  # WSL launcher, not a native bash
        if not Path(candidate).exists():
            continue
        try:
            probe = subprocess.run(
                [candidate, "-c", "echo ok"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0 and probe.stdout.strip() == "ok":
            return candidate
    return None


BASH = _find_bash()
needs_bash = pytest.mark.skipif(BASH is None, reason="no usable (non-WSL) bash available")


# ── install.sh ───────────────────────────────────────────────────────────────


def test_shell_installer_never_lets_git_prompt_for_credentials() -> None:
    """A credential prompt under `curl | bash` hangs forever with no output."""
    text = INSTALL_SH.read_text(encoding="utf-8")
    assert "GIT_TERMINAL_PROMPT=0" in text
    assert "export GIT_TERMINAL_PROMPT=0" in text


def test_shell_installer_redirects_git_stdin() -> None:
    """`git clone`/`pull` must not inherit the script's stdin.

    Under `curl -fsSL … | bash`, stdin is the pipe carrying the rest of this
    script. A git invocation that reads it consumes the remaining lines, so
    everything after the clone silently never executes.
    """
    text = INSTALL_SH.read_text(encoding="utf-8")
    # Match only real invocations, not error/comment text that mentions them.
    git_lines = [
        ln
        for ln in text.splitlines()
        if ln.strip().startswith(("git clone", "git -C", "if ! git clone", "if ! git -C"))
    ]
    assert git_lines, "expected git invocations in install.sh"
    for line in git_lines:
        assert "</dev/null" in line, f"git invocation must redirect stdin: {line.strip()}"


def test_shell_installer_checks_git_before_installing_uv() -> None:
    """Don't bootstrap a Python toolchain and only then discover git is missing."""
    text = INSTALL_SH.read_text(encoding="utf-8")
    git_check = text.index("command -v git")
    uv_install = text.index("astral.sh/uv/install.sh")
    assert git_check < uv_install


def test_shell_installer_verifies_uv_is_on_path_after_install() -> None:
    text = INSTALL_SH.read_text(encoding="utf-8")
    install_at = text.index("astral.sh/uv/install.sh")
    tail = text[install_at:]
    # An explicit re-check after the PATH export, with a real error message.
    assert "command -v uv" in tail
    assert "not on PATH" in tail


def test_shell_installer_supports_a_pinned_ref() -> None:
    text = INSTALL_SH.read_text(encoding="utf-8")
    assert "HACHI_REF" in text
    assert "--branch" in text


def test_shell_installer_supports_pypi_and_source_fallback_and_no_setup() -> None:
    text = INSTALL_SH.read_text(encoding="utf-8")
    assert "uv tool install" in text
    assert "hachi-og" in text
    assert "HACHI_FROM_SOURCE" in text
    assert "HACHI_NO_SETUP" in text
    assert "HACHI_VERSION" in text


@needs_bash
def test_shell_installer_has_valid_bash_syntax() -> None:
    res = subprocess.run(
        [BASH, "-n", INSTALL_SH.as_posix()],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"install.sh syntax error: {res.stderr}"


# ── install.sh behavior: PATH wiring ───────────────────────────────────────

_UV_STUB = """#!/usr/bin/env bash
# Minimal stand-in for `uv`: enough for install.sh's PyPI path to succeed and
# drop a `hachi` executable on disk, without touching the network.
if [ "${1:-}" = "tool" ] && [ "${2:-}" = "install" ]; then
  mkdir -p "$HOME/.local/bin"
  printf '#!/usr/bin/env bash\\nexit 0\\n' > "$HOME/.local/bin/hachi"
  chmod +x "$HOME/.local/bin/hachi"
  echo "Installed 1 executable: hachi"
  exit 0
fi
if [ "${1:-}" = "--version" ]; then echo "uv 0.0.0-stub"; exit 0; fi
if [ "${1:-}" = "sync" ]; then exit 0; fi
exit 0
"""


def _installer_path(stub_dir: Path) -> str:
    """Return a PATH with the stub uv first and only the tools install.sh needs.

    The test passes no other host state, so a developer's own uv, hachi, or
    HACHI_* settings can't change what the installer does.
    """
    if sys.platform != "win32":
        return f"{stub_dir}:/usr/bin:/bin:/usr/sbin:/sbin"
    # Git Bash maps /usr/bin to its own folder, but git itself lives elsewhere.
    dirs = [str(stub_dir), str(Path(BASH or "").parent)]
    usr_bin = Path(BASH or "").parent.parent / "usr" / "bin"
    if usr_bin.is_dir():
        dirs.append(str(usr_bin))
    git = shutil.which("git")
    if git:
        dirs.append(str(Path(git).parent))
    return os.pathsep.join(dirs)


@needs_bash
def test_shell_installer_does_not_mistake_its_own_path_export_for_user_config(
    tmp_path: Path,
) -> None:
    """A PyPI install must still tell the user (or wire up) PATH.

    ``install_from_pypi`` prepends ``$BIN_DIR`` to ``PATH`` for the rest of the
    script. Step 4 then tested that same ``$PATH``, concluded "already on PATH",
    and skipped the shell-profile write, so on a fresh machine `hachi` was
    reported as configured while every *new* terminal still lacked it.
    """
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    uv = stub_dir / "uv"
    # write_bytes, not write_text: on Windows text mode would translate "\n" to
    # "\r\n" and bash would choke on the stub's shebang line.
    uv.write_bytes(_UV_STUB.encode("utf-8"))
    uv.chmod(0o755)

    home = tmp_path / "home"
    home.mkdir()
    env = {
        "HOME": home.as_posix(),
        "PATH": _installer_path(stub_dir),
        "SHELL": "/bin/zsh",
        "TERM": "dumb",
    }
    if sys.platform == "win32":
        # A Windows process needs these to start; nothing else from the host leaks in.
        env.update({k: os.environ[k] for k in ("SYSTEMROOT", "TEMP", "TMP") if k in os.environ})

    result = subprocess.run(
        [BASH, INSTALL_SH.as_posix()],
        env=env,
        stdin=subprocess.DEVNULL,  # no TTY: step 4 must report, not prompt
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        start_new_session=(sys.platform != "win32"),  # POSIX-only; ignored on Windows
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "Installed 1 executable: hachi" in result.stdout, "the stub PyPI install should succeed"
    assert "is already on PATH" not in result.stdout, (
        "step 4 read the PATH the installer itself extended; new shells would still "
        f"not find hachi.\n--- output ---\n{result.stdout}"
    )
    assert "is not on PATH yet" in result.stdout, (
        "the user was never told ~/.local/bin still needs adding to their profile"
    )


# ── install.ps1 ──────────────────────────────────────────────────────────────


def test_powershell_installer_refreshes_process_path_after_uv_install() -> None:
    """Upstream's uv installer only edits the registry PATH.

    Without re-reading it into $env:Path, `Get-Command uv` still fails and the
    subsequent `uv sync` aborts under $ErrorActionPreference = "Stop".
    """
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert 'GetEnvironmentVariable("Path", "Machine")' in text
    assert 'GetEnvironmentVariable("Path", "User")' in text
    assert "$env:Path =" in text


def test_powershell_installer_disables_git_credential_prompt() -> None:
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert "GIT_TERMINAL_PROMPT" in text


def test_powershell_installer_checks_git_before_installing_uv() -> None:
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert text.index("Get-Command git") < text.index("astral.sh/uv/install.ps1")


def test_powershell_installer_has_no_non_ascii() -> None:
    """PowerShell 5.1 decodes a BOM-less script as ANSI → box drawing becomes mojibake."""
    raw = INSTALL_PS1.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") or all(b < 0x80 for b in raw), (
        "install.ps1 must be ASCII-only (or UTF-8 with BOM) for PS 5.1"
    )


# ── root launcher shim ───────────────────────────────────────────────────────


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits do not exist on Windows")
def test_posix_launcher_is_executable() -> None:
    mode = SHIM.stat().st_mode
    assert mode & stat.S_IXUSR, "the repo-root `hachi` launcher must be executable"


def test_posix_launcher_resolves_both_venv_layouts() -> None:
    """It previously hard-coded .venv/Scripts (Windows) from a bash script."""
    text = SHIM.read_text(encoding="utf-8")
    assert ".venv/bin/hachi" in text
    assert ".venv/Scripts" in text
    # It must not exec the Windows layout unconditionally.
    exec_lines = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("exec ")]
    assert exec_lines
    assert not any('exec "$(dirname "$0")/.venv/Scripts' in ln for ln in exec_lines)


def test_powershell_installer_checks_uv_sync_exit_code() -> None:
    """PS 5.1 does not treat a native non-zero exit as terminating.

    Without an explicit $LASTEXITCODE check a failed `uv sync` fell through and
    the installer printed the success banner anyway.
    """
    text = INSTALL_PS1.read_text(encoding="utf-8")
    # Find the actual command line, not a mention in a comment.
    lines = [ln.strip() for ln in text.splitlines()]
    try:
        sync_idx = lines.index("uv sync")
    except ValueError:  # pragma: no cover - would mean the command was renamed
        raise AssertionError("expected a bare `uv sync` command line in install.ps1") from None
    tail = "\n".join(lines[sync_idx : sync_idx + 6])
    assert "$LASTEXITCODE" in tail, "uv sync exit code must be checked in install.ps1"
    assert "dependency install failed" in tail.lower()


def test_powershell_installer_blanks_askpass_helper() -> None:
    """GIT_TERMINAL_PROMPT=0 does not stop Git Credential Manager's GUI prompt."""
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert "GIT_ASKPASS" in text


def test_powershell_installer_preserves_the_live_path() -> None:
    """Assigning machine;user discards session-injected directories (conda, scoop)."""
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert '$env:Path = "$env:Path;' in text, "must prepend, not replace, the live PATH"
    assert "ExpandEnvironmentVariables" in text


def test_powershell_installer_installs_global_shim_and_supports_pypi() -> None:
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert "uv tool install" in text
    assert "hachi-og" in text
    assert "hachi.cmd" in text
    assert 'SetEnvironmentVariable("Path"' in text
    assert "HACHI_NO_SETUP" in text


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="the shim is a bash script; Windows cannot execute it (WinError 193)",
)
def test_posix_launcher_actually_runs() -> None:
    """Execute the shim, rather than merely re-asserting the mode bit.

    Checking only os.access(..., X_OK) would repeat what the preceding test
    asserts and never execute anything.

    Windows is excluded deliberately: `hachi` is a bash script, and the filesystem
    has no POSIX execute bit. The Windows launcher is `hachi.bat`, covered
    separately. Without this guard the assertion fails with WinError 193.
    """
    result = subprocess.run(
        [str(SHIM), "--version"],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(REPO_ROOT),
        check=False,
    )
    assert result.returncode == 0, f"shim failed: {result.stdout} {result.stderr}"
    assert "hachi" in (result.stdout + result.stderr).lower()
