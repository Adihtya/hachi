# Hachi one-liner installer (Windows / PowerShell)
#
#   irm https://raw.githubusercontent.com/OpenGigantic/hachi/main/install.ps1 | iex
#
# Bootstraps uv (which manages Python 3.11+), installs Hachi (via PyPI when
# published or from source as an automatic fallback), puts `hachi` on User PATH,
# and launches the interactive inline guided setup (`hachi quickstart`).
#
# Environment overrides:
#   HACHI_REPO        Source git repo URL (default: https://github.com/OpenGigantic/hachi)
#   HACHI_REF         Git branch/tag to pin for source installs (e.g. v0.1.0)
#   HACHI_VERSION     PyPI version to pin (e.g. 0.1.0)
#   HACHI_HOME        Source checkout directory (default: %USERPROFILE%\.hachi-src)
#   HACHI_FROM_SOURCE Set to 1 to force a source install instead of PyPI
#   HACHI_NO_SETUP    Set to 1 to skip launching the interactive setup wizard
#Requires -Version 5
$ErrorActionPreference = "Stop"

$RepoUrl = if ($env:HACHI_REPO) { $env:HACHI_REPO } else { "https://github.com/OpenGigantic/hachi" }
# Pin what you install. Empty means the default branch, so re-running later
# silently upgrades. Set HACHI_REF=v0.1.0 for a reproducible install.
$HachiRef = $env:HACHI_REF
$HachiVersion = $env:HACHI_VERSION
$FromSource = ($env:HACHI_FROM_SOURCE -eq "1")
$NoSetup = ($env:HACHI_NO_SETUP -eq "1")
$InstallDir = if ($env:HACHI_HOME) { $env:HACHI_HOME } else { "$env:USERPROFILE\.hachi-src" }
$BinDir = "$env:USERPROFILE\.local\bin"

function Step($num, $message) { Write-Host "[$num/4] $message" -ForegroundColor Cyan }
function Ok($message) { Write-Host "      [ok] $message" -ForegroundColor Green }
function Info($message) { Write-Host "==> $message" -ForegroundColor Cyan }
function Warn($message) { Write-Host "      [!] $message" -ForegroundColor Yellow }

# Never let git block on a credential prompt (fails fast instead of hanging).
# GIT_TERMINAL_PROMPT only covers *terminal* prompts - Git Credential Manager
# (Git for Windows' default helper) pops a GUI dialog instead, which still blocks
# a headless install. Blank the askpass helper too.
$env:GIT_TERMINAL_PROMPT = "0"
$env:GIT_ASKPASS = ""

# ASCII only: PowerShell 5.1 decodes a BOM-less script as ANSI, which turns
# box-drawing characters into mojibake.
Write-Host ""
Write-Host "+------------------------------------------------------+" -ForegroundColor Cyan
Write-Host "|  Hachi Installer  - Autonomous Agent Engine (.og)    |" -ForegroundColor Cyan
Write-Host "+------------------------------------------------------+" -ForegroundColor Cyan
Write-Host ""

# 1. Preconditions first - no point bootstrapping a Python toolchain only to
#    discover git is missing afterwards (required for source fallback).
Step 1 "Checking prerequisites"
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Host "Error: git is required but not installed. Install git and re-run." -ForegroundColor Red
    exit 1
}
Ok "git found"

# 2. Ensure uv (it provisions a suitable Python 3.11+ automatically).
Step 2 "Setting up uv (Python toolchain manager)"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Info "Installing uv..."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression

    # The upstream installer only edits the *registry* PATH; it does not refresh
    # this process. Without re-reading the user PATH here, `Get-Command uv`
    # still fails and the `uv sync` below aborts under $ErrorActionPreference=Stop.
    #
    # Prepend rather than replace: assigning machine;user discards directories
    # injected into this session (conda, scoop, wrapper shims), and the registry
    # values can still contain unexpanded %VAR% entries.
    $machinePath = [System.Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath = [System.Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$env:Path;" +
        [System.Environment]::ExpandEnvironmentVariables($machinePath) + ";" +
        [System.Environment]::ExpandEnvironmentVariables($userPath)

    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Write-Host "Error: uv was installed but is not on PATH for this session." -ForegroundColor Red
        Write-Host "Close and reopen PowerShell, then re-run this installer." -ForegroundColor Red
        exit 1
    }
}
Ok "uv ready"

# 3. Install Hachi - prefer published PyPI wheel via `uv tool install` unless
#    HACHI_FROM_SOURCE=1, HACHI_REF, or HACHI_REPO is set. Fall back to a git
#    source install automatically if PyPI isn't reachable yet.
Step 3 "Installing Hachi"
$InstalledVia = "source"
$HachiExe = $null

$TryPyPI = (-not $FromSource) -and (-not $HachiRef) -and (-not $env:HACHI_REPO)
if ($TryPyPI) {
    $pkgSpec = if ($HachiVersion) { "hachi-og==$HachiVersion" } else { "hachi-og" }
    Info "Installing $pkgSpec from PyPI via uv tool..."
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    uv tool install --upgrade --python ">=3.11" $pkgSpec
    $pypiCode = $LASTEXITCODE
    $ErrorActionPreference = $prevPref

    if ($pypiCode -eq 0) {
        if (-not ($env:Path -split ";" | Where-Object { $_ -eq $BinDir })) {
            $env:Path = "$BinDir;$env:Path"
        }
        $cmd = Get-Command hachi -ErrorAction SilentlyContinue
        if ($cmd) {
            $HachiExe = $cmd.Source
            $InstalledVia = "pypi"
        }
    }
    if ($InstalledVia -ne "pypi") {
        Warn "PyPI release unavailable - falling back to source install."
    }
}

if ($InstalledVia -ne "pypi") {
    # Fetch (or update) the source. $env:GIT_TERMINAL_PROMPT=0 and GIT_ASKPASS=""
    # turn a credential prompt into a clean failure rather than an indefinite hang.
    if (Test-Path "$InstallDir\.git") {
        Info "Updating Hachi in $InstallDir..."
        git -C $InstallDir pull --ff-only
        if ($LASTEXITCODE -ne 0) {
            Write-Host "Error: could not update $InstallDir (local changes or rewritten history)." -ForegroundColor Red
            Write-Host "Remove that directory and re-run, or set HACHI_HOME to a fresh path." -ForegroundColor Red
            exit 1
        }
    }
    else {
        Info "Cloning Hachi into $InstallDir..."
        if ($HachiRef) {
            git clone --depth 1 --branch $HachiRef $RepoUrl $InstallDir
        }
        else {
            git clone --depth 1 $RepoUrl $InstallDir
        }
        if ($LASTEXITCODE -ne 0) {
            Write-Host "Error: git clone failed. If the repository is private, this installer cannot fetch it." -ForegroundColor Red
            exit 1
        }
    }

    # Install dependencies. A native non-zero exit is NOT a terminating error
    # under $ErrorActionPreference = "Stop", so check $LASTEXITCODE explicitly.
    Set-Location $InstallDir
    Info "Installing dependencies (this can take a minute)..."
    uv sync
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Error: dependency install failed. Run 'uv sync' in $InstallDir to see the full error." -ForegroundColor Red
        exit 1
    }

    # Drop a global hachi.cmd launcher into %USERPROFILE%\.local\bin so Windows
    # users can run `hachi` from any directory.
    New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
    $shimPath = Join-Path $BinDir "hachi.cmd"
    $shimBody = "@echo off`r`nuv run --project `"$InstallDir`" hachi %*`r`n"
    [System.IO.File]::WriteAllText($shimPath, $shimBody, [System.Text.Encoding]::ASCII)
    $HachiExe = $shimPath
}
Ok "Hachi installed ($InstalledVia) at $HachiExe"

# 4. Ensure %USERPROFILE%\.local\bin is on the persistent User PATH.
Step 4 "Configuring User PATH"
$currentUserPath = [System.Environment]::GetEnvironmentVariable("Path", "User")
$userParts = if ($currentUserPath) { $currentUserPath -split ";" | Where-Object { $_ } } else { @() }
if (-not ($userParts | Where-Object { $_.TrimEnd("\") -ieq $BinDir.TrimEnd("\") })) {
    $newUserPath = if ($currentUserPath) { "$currentUserPath;$BinDir" } else { $BinDir }
    [System.Environment]::SetEnvironmentVariable("Path", $newUserPath, "User")
    Ok "Added $BinDir to your User PATH (reopen terminal for new shells)"
}
else {
    Ok "$BinDir is already on your User PATH"
}
if (-not ($env:Path -split ";" | Where-Object { $_.TrimEnd("\") -ieq $BinDir.TrimEnd("\") })) {
    $env:Path = "$BinDir;$env:Path"
}

# 5. Launch the interactive inline guided setup - only when a human is present.
if ($NoSetup) {
    Info "Skipping guided setup (HACHI_NO_SETUP=1). Run 'hachi quickstart' when ready."
}
elseif ([Environment]::UserInteractive -and -not [Console]::IsInputRedirected) {
    Write-Host ""
    Info "Launching interactive setup guide..."
    & $HachiExe quickstart
}
else {
    Info "Installed (non-interactive session - skipping guided setup)."
}

Write-Host ""
Write-Host "--------------------------------------------------------" -ForegroundColor DarkGray
Write-Host "Hachi is installed! Quick commands:" -ForegroundColor Green
Write-Host "  hachi                  Start the terminal chat TUI"
Write-Host "  hachi quickstart       Re-run the interactive setup guide"
Write-Host "  hachi serve            Launch gateway + web UI"
Write-Host "  hachi doctor           Run environment diagnostics"
Write-Host "--------------------------------------------------------" -ForegroundColor DarkGray
