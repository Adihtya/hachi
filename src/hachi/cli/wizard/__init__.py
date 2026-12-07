"""Interactive inline CLI setup guide for Hachi.

Provides a stepped terminal setup flow (similar to ``gh auth login``,
``claude``, or ``create-vite``) that runs inline in the terminal scrollback:

- Pure stdlib + Rich (zero extra dependencies).
- Arrow-key interactive selector on POSIX (``termios``/``tty``) and Windows
  (``msvcrt``), degrading automatically to clean numbered prompts when piped,
  non-TTY, or inside a dumb terminal.
- Full provider catalog (Anthropic, OpenAI-compatible, Google Gemini free tier,
  OpenRouter, Groq, DeepSeek, Together, local Ollama) with live environment
  auto-detection badges.
- Masked API-key entry with verified OS keyring persistence (and automatic
  ``chmod 0600`` ``~/.config/hachi/.env`` fallback on headless machines).
- Live provider / Ollama connectivity probe with interactive retry / switch
  recovery so broken keys are caught before the user's first chat.
- Safety tier + allowed folders + optional per-session budget guardrail,
  writing BOTH ``settings.toml`` and ``device-permissions.og`` in one pass.
"""

from __future__ import annotations

from hachi.cli.wizard._guided import WizardResult, run_guided_setup
from hachi.cli.wizard._menu import SelectOption, select_option
from hachi.cli.wizard._providers import PROVIDER_CATALOG, ProviderSpec

__all__ = [
    "PROVIDER_CATALOG",
    "ProviderSpec",
    "SelectOption",
    "WizardResult",
    "run_guided_setup",
    "select_option",
]
