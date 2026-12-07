"""The inline terminal menu: arrow keys on a terminal, numbered prompts otherwise."""

from __future__ import annotations

import contextlib
import os
import select
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass

from rich.console import Console
from rich.prompt import Prompt

from hachi.core.config import read_env


@dataclass(frozen=True)
class SelectOption:
    """One selectable row in an inline menu."""

    value: str
    label: str
    description: str = ""
    badge: str = ""


def _supports_arrow_nav() -> bool:
    """Return True when stdin/stdout look like an interactive terminal supporting raw keys."""
    if read_env("TERM", "").lower() == "dumb":
        return False
    if read_env("HACHI_SIMPLE_PROMPTS", "").strip().lower() in {"1", "true", "yes"}:
        return False
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except Exception:
        return False


def _stdin_fd() -> int:
    """File descriptor the menu reads raw keystrokes from."""
    return sys.stdin.fileno()


@contextlib.contextmanager
def _menu_mode(fd: int) -> Iterator[bool]:
    r"""Put the terminal in cbreak mode ONCE for a whole menu, then restore it.

    Entering raw mode around each individual keypress breaks input twice over.
    ``tty.setraw`` defaults to ``TCSAFLUSH``, so every call *discards* whatever
    has already been typed: a key pressed while the menu redraws is silently
    dropped, and holding an arrow key loses presses. Meanwhile, in the cooked
    window between keys, the tty echoes those bytes as literal ``^[[B`` noise
    into the scrollback.

    ``setcbreak`` keeps output post-processing (a plain ``\n`` still returns the
    cursor) while turning off line buffering and echo, so queued keystrokes
    survive and nothing is echoed back.

    ``TCSANOW`` is deliberate. ``TCSAFLUSH`` discards the keystrokes, and
    ``TCSADRAIN`` (the conventional choice) *blocks* until
    the terminal's output queue drains, which never happens if the reading side
    is not consuming (a test pty, or a terminal paused with Ctrl+S). ``TCSANOW``
    preserves pending input and cannot block.

    Yields ``True`` when the mode was applied, and ``False`` when the fd is not a
    tty; the caller then falls back to clean numbered prompts.
    """
    if sys.platform == "win32":
        yield False
        return

    import termios
    import tty

    try:
        # tty.setcbreak returns the old settings only on Python 3.12 and later (BB-129).
        saved = termios.tcgetattr(fd)
        tty.setcbreak(fd, termios.TCSANOW)
    except (OSError, termios.error):
        yield False
        return
    try:
        yield True
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSANOW, saved)
        except (OSError, termios.error):
            pass


def _read_escape_tail(fd: int, timeout: float = 0.05) -> str:
    """Read the body of an escape sequence, or '' for a bare Escape press.

    Unconditionally reading two more bytes after ESC blocked forever when the
    user pressed Escape alone, which made the menu look frozen. Reading exactly
    two bytes is also wrong for longer sequences (``ESC [ 1 ; 5 A`` for
    Ctrl+arrow): the leftovers would be decoded as ordinary keypresses. So consume
    a whole CSI (``ESC [`` … final) or SS3 (``ESC O`` final) sequence, bounded by
    a short deadline so a lone Escape returns promptly.
    """
    buf = b""
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            ready, _, _ = select.select([fd], [], [], remaining)
        except (OSError, ValueError):
            break
        if not ready:
            break
        try:
            chunk = os.read(fd, 1)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
        if len(buf) == 1:
            if buf not in (b"[", b"O"):
                break  # ESC followed by a plain character (Alt+key)
            continue
        if 0x40 <= buf[-1] <= 0x7E:
            break  # CSI/SS3 final byte terminates the sequence
    return buf.decode("utf-8", "replace")


def _read_key(fd: int) -> str:
    """Read one logical keypress: 'up', 'down', 'enter', 'esc', 'ctrl_c', or char.

    Expects ``fd`` to already be in cbreak mode (see :func:`_menu_mode`) and reads
    the descriptor directly rather than through ``sys.stdin``, so a half-arrived
    escape sequence can be timed out instead of blocking.
    """
    if sys.platform == "win32":
        import msvcrt

        ch = msvcrt.getwch()
        if ch in ("\r", "\n"):
            return "enter"
        if ch == "\x03":
            return "ctrl_c"
        if ch == "\x1b":
            return "esc"
        if ch in ("\x00", "\xe0"):
            nxt = msvcrt.getwch()
            if nxt == "H":
                return "up"
            if nxt == "P":
                return "down"
            return ""
        return ch

    ch = os.read(fd, 1).decode("utf-8", "replace")
    if not ch:
        raise EOFError("terminal closed while waiting for a keystroke")
    if ch in ("\r", "\n"):
        return "enter"
    if ch == "\x03":
        return "ctrl_c"
    if ch == "\x1b":
        seq = _read_escape_tail(fd)
        if seq in ("[A", "OA"):
            return "up"
        if seq in ("[B", "OB"):
            return "down"
        return "esc"
    return ch


def _arrow_select(
    console: Console,
    title: str,
    options: list[SelectOption],
    default_index: int = 0,
) -> str:
    """Inline arrow-key menu that redraws cleanly in place using ANSI cursor motion."""
    idx = max(0, min(default_index, len(options) - 1))

    def _render_lines(active: int) -> list[str]:
        lines: list[str] = []
        for i, opt in enumerate(options):
            pointer = "\033[1;36m❯\033[0m" if i == active else " "
            label = f"\033[1;36m{opt.label}\033[0m" if i == active else opt.label
            desc = f"  \033[2m{opt.description}\033[0m" if opt.description else ""
            badge = f"  \033[32m[{opt.badge}]\033[0m" if opt.badge else ""
            lines.append(f"  {pointer} {label}{badge}{desc}")
        return lines

    fd = _stdin_fd()
    with _menu_mode(fd):
        console.print(f"[bold]{title}[/bold]  [dim](↑/↓ to move, Enter to select)[/dim]")
        rendered = _render_lines(idx)
        sys.stdout.write("\n".join(rendered) + "\n")
        sys.stdout.flush()
        line_count = len(rendered)

        try:
            while True:
                key = _read_key(fd)
                if key == "ctrl_c":
                    raise KeyboardInterrupt
                if key == "up" or key == "k":
                    idx = (idx - 1) % len(options)
                elif key == "down" or key == "j":
                    idx = (idx + 1) % len(options)
                elif key == "enter":
                    # Collapse hint and leave clean selected summary in scrollback.
                    sys.stdout.write(f"\033[{line_count}A\033[J")
                    sys.stdout.flush()
                    chosen = options[idx]
                    console.print(f"  [green]✓[/green] [bold]{chosen.label}[/bold]")
                    return chosen.value
                elif key.isdigit():
                    num = int(key)
                    if 1 <= num <= len(options):
                        idx = num - 1
                else:
                    continue

                sys.stdout.write(f"\033[{line_count}A\033[J")
                rendered = _render_lines(idx)
                sys.stdout.write("\n".join(rendered) + "\n")
                sys.stdout.flush()
        except KeyboardInterrupt:
            # Collapse the menu the same way Enter does. Without this the whole
            # option list stays in the scrollback after Ctrl+C, so quitting the
            # wizard leaves a stale provider menu sitting above the terminal
            # prompt forever.
            sys.stdout.write(f"\033[{line_count}A\033[J")
            sys.stdout.flush()
            console.print("  [yellow]✗[/yellow] [dim]Setup cancelled[/dim]")
            raise


def select_option(
    console: Console,
    title: str,
    options: list[SelectOption],
    *,
    default_index: int = 0,
    interactive_arrows: bool | None = None,
) -> str:
    """Prompt the user to pick one option (arrow keys on TTY, numbered fallback otherwise)."""
    if not options:
        raise ValueError("options must not be empty")
    default_idx = max(0, min(default_index, len(options) - 1))

    use_arrows = _supports_arrow_nav() if interactive_arrows is None else interactive_arrows
    if use_arrows:
        try:
            return _arrow_select(console, title, options, default_index=default_idx)
        except KeyboardInterrupt:
            raise
        except Exception:
            # Fall back cleanly to numbered Rich prompt if terminal ioctl fails.
            pass

    console.print(f"\n[bold]{title}[/bold]")
    for i, opt in enumerate(options, start=1):
        badge = f" [green]({opt.badge})[/green]" if opt.badge else ""
        desc = f"  [dim]{opt.description}[/dim]" if opt.description else ""
        console.print(f"  [cyan]{i}[/cyan] [bold]{opt.label}[/bold]{badge}{desc}")

    valid = [str(i) for i in range(1, len(options) + 1)]
    pick = Prompt.ask("Choose", choices=valid, default=str(default_idx + 1), console=console)
    return options[int(pick) - 1].value
