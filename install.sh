#!/usr/bin/env bash
#
# Hachi one-liner installer (macOS / Linux)
#
#   curl -fsSL https://raw.githubusercontent.com/OpenGigantic/hachi/main/install.sh | bash
#
# Bootstraps uv (which manages Python 3.11+), installs Hachi (via PyPI when
# published or from source as an automatic fallback), puts `hachi` on PATH, and
# launches the interactive inline guided setup (`hachi quickstart`).
#
# Environment overrides:
#   HACHI_REPO        Source git repo URL (default: https://github.com/OpenGigantic/hachi)
#   HACHI_REF         Git branch/tag to pin for source installs (e.g. v0.1.0)
#   HACHI_VERSION     PyPI version to pin (e.g. 0.1.0)
#   HACHI_HOME        Source checkout directory (default: ~/.hachi-src)
#   HACHI_FROM_SOURCE Set to 1 to force a source install instead of PyPI
#   HACHI_NO_SETUP    Set to 1 to skip launching the interactive setup wizard
set -euo pipefail

REPO_URL="${HACHI_REPO:-https://github.com/OpenGigantic/hachi}"
# Pin what you install. Empty means "the default branch", so re-running this
# installer later silently upgrades to whatever main is at that moment. Set
# HACHI_REF=v0.1.0 for a reproducible install.
HACHI_REF="${HACHI_REF:-}"
HACHI_VERSION="${HACHI_VERSION:-}"
HACHI_FROM_SOURCE="${HACHI_FROM_SOURCE:-0}"
HACHI_NO_SETUP="${HACHI_NO_SETUP:-0}"
INSTALL_DIR="${HACHI_HOME:-$HOME/.hachi-src}"
BIN_DIR="$HOME/.local/bin"

# PATH exactly as this shell inherited it, captured before any step below
# exports into it. Step 4 must decide on THIS, not on the PATH our own install
# may have extended: a PyPI `uv tool install` prepends $BIN_DIR to PATH for the
# rest of the script, which made step 4 conclude "already on PATH" and skip the
# shell-profile write on machines where new shells still had no `hachi`.
PATH_AT_START="$PATH"

# Never let git block on a credential prompt. Under `curl … | bash` this
# script's stdin IS the pipe, so an interactive git prompt consumes the rest of
# the script and the install hangs forever with no output. Fail fast instead.
export GIT_TERMINAL_PROMPT=0

if [ -t 1 ]; then
  C_RESET='\033[0m'
  C_CYAN='\033[36m'
  C_GREEN='\033[32m'
  C_YELLOW='\033[33m'
  C_RED='\033[31m'
  C_BOLD='\033[1m'
  C_DIM='\033[2m'
else
  C_RESET=''
  C_CYAN=''
  C_GREEN=''
  C_YELLOW=''
  C_RED=''
  C_BOLD=''
  C_DIM=''
fi

step() { printf "${C_CYAN}[%s/4]${C_RESET} ${C_BOLD}%s${C_RESET}\n" "$1" "$2"; }
ok()   { printf "      ${C_GREEN}✓${C_RESET} %s\n" "$1"; }
info() { printf "${C_CYAN}==>${C_RESET} %s\n" "$1"; }
warn() { printf "      ${C_YELLOW}!${C_RESET} %s\n" "$1"; }
err()  { printf "${C_RED}Error:${C_RESET} %s\n" "$1" >&2; }

HAS_TTY=0
if [ -t 1 ] && { : </dev/tty; } 2>/dev/null; then
  HAS_TTY=1
fi

printf "\n"
printf "${C_CYAN}┌──────────────────────────────────────────────────────┐${C_RESET}\n"
printf "${C_CYAN}│${C_RESET}  ${C_BOLD}Hachi installer${C_RESET}  ${C_DIM}· autonomous agent engine (.og)${C_RESET}    ${C_CYAN}│${C_RESET}\n"
printf "${C_CYAN}└──────────────────────────────────────────────────────┘${C_RESET}\n\n"

# 1. Check preconditions first, so the installer doesn't set up a Python toolchain
#    and only then find git missing (git is required for the source fallback).
step 1 "Checking prerequisites"
OS_NAME="$(uname -s 2>/dev/null || echo unknown)"
ARCH_NAME="$(uname -m 2>/dev/null || echo unknown)"
ok "Detected ${OS_NAME} (${ARCH_NAME})"

if ! command -v git >/dev/null 2>&1; then
  err "git is required but not installed. Install git and re-run."
  exit 1
fi
ok "git found ($(git --version | awk '{print $3}'))"

# 2. Ensure uv (it provisions a suitable Python 3.11+ automatically).
step 2 "Setting up uv (Python toolchain manager)"
if ! command -v uv >/dev/null 2>&1; then
  info "Installing uv..."
  curl -LsSf https://astral.sh/uv/install.sh </dev/null | sh
  # The upstream installer writes to ~/.local/bin but does NOT refresh this
  # shell's PATH, so `uv` would be "not found" on every later line.
  export PATH="$HOME/.local/bin:$PATH"
  if ! command -v uv >/dev/null 2>&1; then
    err "uv was installed but is not on PATH. Add \$HOME/.local/bin to PATH and re-run."
    exit 1
  fi
fi
ok "uv ready ($(uv --version))"

# 3. Install Hachi. Prefer the published PyPI wheel via `uv tool install` unless
#    the user pinned a git ref, custom repo, or HACHI_FROM_SOURCE=1.
#    Automatically fall back to a git source checkout if the PyPI package isn't
#    reachable yet.
step 3 "Installing Hachi"
INSTALLED_VIA="source"
HACHI_BIN="$BIN_DIR/hachi"

install_from_pypi() {
  local pkg_spec="hachi-og"
  if [ -n "$HACHI_VERSION" ]; then
    pkg_spec="hachi-og==${HACHI_VERSION}"
  fi
  info "Installing ${pkg_spec} from PyPI via uv tool..."
  if uv tool install --upgrade --python ">=3.11" "$pkg_spec" </dev/null; then
    export PATH="$HOME/.local/bin:$PATH"
    if command -v hachi >/dev/null 2>&1; then
      HACHI_BIN="$(command -v hachi)"
      INSTALLED_VIA="pypi"
      return 0
    fi
  fi
  return 1
}

install_from_source() {
  # Every git call needs `< /dev/null`. Under `curl … | bash` the script's stdin
  # is the pipe, so a git that inherits it swallows the rest of the script (no
  # line after the clone runs, and nothing says so) and can block on a
  # credential prompt forever. With GIT_TERMINAL_PROMPT=0 that hang becomes a
  # clean, reportable failure instead.
  if [ -d "$INSTALL_DIR/.git" ]; then
    info "Updating Hachi in $INSTALL_DIR..."
    if ! git -C "$INSTALL_DIR" pull --ff-only </dev/null; then
      err "Could not update $INSTALL_DIR (local changes, detached HEAD, or a rewritten history)."
      err "Remove that directory and re-run, or set HACHI_HOME to a fresh path."
      exit 1
    fi
  else
    info "Cloning Hachi into $INSTALL_DIR..."
    clone_args=(--depth 1)
    if [ -n "$HACHI_REF" ]; then
      clone_args+=(--branch "$HACHI_REF")
    fi
    if ! git clone "${clone_args[@]}" "$REPO_URL" "$INSTALL_DIR" </dev/null; then
      err "git clone failed. If the repository is private, this installer cannot fetch it."
      exit 1
    fi
  fi

  # Report a failure explicitly rather than letting `set -e` abort with a bare
  # uv error after claiming progress.
  cd "$INSTALL_DIR"
  info "Installing dependencies (this can take a minute)..."
  if ! uv sync </dev/null; then
    err "Dependency install failed. Run 'uv sync' in $INSTALL_DIR to see the full error."
    exit 1
  fi

  mkdir -p "$BIN_DIR"
  cat >"$BIN_DIR/hachi" <<EOF
#!/usr/bin/env bash
exec uv run --project "$INSTALL_DIR" hachi "\$@"
EOF
  chmod +x "$BIN_DIR/hachi"
  HACHI_BIN="$BIN_DIR/hachi"
  INSTALLED_VIA="source"
}

if [ "$HACHI_FROM_SOURCE" != "1" ] && [ -z "$HACHI_REF" ] && [ -z "${HACHI_REPO:-}" ]; then
  if ! install_from_pypi; then
    warn "PyPI release unavailable. Falling back to source install."
    install_from_source
  fi
else
  install_from_source
fi
ok "Hachi installed (${INSTALLED_VIA}) at ${HACHI_BIN}"

# 4. Wire PATH so `hachi` works in new shells without manual guesswork.
step 4 "Configuring shell PATH"
PATH_UPDATED=0
PROFILE_FILE=""
if [[ ":$PATH_AT_START:" == *":$BIN_DIR:"* ]]; then
  ok "$BIN_DIR is already on PATH"
else
  case "$(basename "${SHELL:-}")" in
    zsh)  PROFILE_FILE="$HOME/.zshrc" ;;
    bash)
      if [ -f "$HOME/.bash_profile" ] && [ "$OS_NAME" = "Darwin" ]; then
        PROFILE_FILE="$HOME/.bash_profile"
      else
        PROFILE_FILE="$HOME/.bashrc"
      fi
      ;;
    fish) PROFILE_FILE="$HOME/.config/fish/config.fish" ;;
    *)    PROFILE_FILE="$HOME/.profile" ;;
  esac

  export PATH="$BIN_DIR:$PATH"
  if [ "$HAS_TTY" -eq 1 ] && [ -n "$PROFILE_FILE" ]; then
    printf "      Add %s to %s automatically? [Y/n] " "$BIN_DIR" "$PROFILE_FILE"
    read -r REPLY </dev/tty || REPLY="n"
    if [[ -z "$REPLY" || "$REPLY" =~ ^[Yy]$ ]]; then
      mkdir -p "$(dirname "$PROFILE_FILE")"
      if [ "$(basename "${SHELL:-}")" = "fish" ]; then
        printf '\n# Added by Hachi installer\nfish_add_path %s\n' "$BIN_DIR" >>"$PROFILE_FILE"
      else
        printf '\n# Added by Hachi installer\nexport PATH="%s:$PATH"\n' "$BIN_DIR" >>"$PROFILE_FILE"
      fi
      PATH_UPDATED=1
      ok "Updated $PROFILE_FILE (run 'source $PROFILE_FILE' or open a new terminal)"
    else
      warn "Skipped profile update. Add $BIN_DIR to PATH manually."
    fi
  else
    warn "$BIN_DIR is not on PATH yet. Add 'export PATH=\"\$HOME/.local/bin:\$PATH\"' to your shell profile."
  fi
fi

# 5. Launch the interactive inline guided setup, only when a person is present.
#    Test stdout, not stdin. Under `curl … | bash` (the only advertised
#    invocation) fd0 is the pipe, so `-t 0` is always false. Reattach the real
#    terminal from /dev/tty instead, and skip setup when there is no terminal
#    (CI, Docker, cron) or HACHI_NO_SETUP=1.
if [ "$HACHI_NO_SETUP" = "1" ]; then
  info "Skipping guided setup (HACHI_NO_SETUP=1). Run 'hachi quickstart' when ready."
elif [ "$HAS_TTY" -eq 1 ]; then
  printf "\n"
  info "Launching interactive setup guide..."
  "$HACHI_BIN" quickstart </dev/tty \
    || info "Setup exited early. Run 'hachi quickstart' whenever you're ready."
else
  info "Installed. No terminal found, so guided setup was skipped. Run 'hachi quickstart' later."
fi

printf "\n"
printf "────────────────────────────────────────────────────────\n"
printf "Hachi is installed!\n"
if [ "$PATH_UPDATED" -eq 1 ] && [ -n "$PROFILE_FILE" ]; then
  printf "\nReload your shell so 'hachi' is available everywhere:\n"
  printf "  source %s\n" "$PROFILE_FILE"
elif [[ ":$PATH_AT_START:" != *":$BIN_DIR:"* ]]; then
  printf "\nIf 'hachi' isn't found, add this to your shell profile:\n"
  printf '  export PATH="$HOME/.local/bin:$PATH"\n'
fi
printf "\nQuick commands:\n"
printf "  hachi                  Start the terminal chat TUI\n"
printf "  hachi quickstart       Re-run the interactive setup guide\n"
printf "  hachi serve            Launch gateway + web UI\n"
printf "  hachi doctor           Run environment diagnostics\n"
printf "────────────────────────────────────────────────────────\n"
