"""What the guided setup's steps share: the setup's inputs, step 1's answer, and the step header."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from rich.console import Console
from rich.rule import Rule

from hachi.core.config import HachiPaths, OnboardingService, ProviderProbeResult

TOTAL_STEPS = 4


@dataclass(frozen=True, slots=True)
class _SetupInputs:
    """The inputs every step of one guided setup reads."""

    console: Console
    service: OnboardingService
    paths: HachiPaths
    detected: dict[str, Any]
    model: str | None
    yes: bool
    skip_verify: bool
    interactive_arrows: bool | None
    probe_fn: Callable[..., ProviderProbeResult]


@dataclass(frozen=True, slots=True)
class _ProviderChoice:
    """Step 1's answer: the provider kind, and what step 2 starts from."""

    kind: str
    kept: Any
    """The provider from settings.toml the user chose to keep, or None."""
    custom_base_url: str | None
    custom_model: str | None


def _step_header(console: Console, step: int, total: int, title: str, subtitle: str = "") -> None:
    console.print()
    console.print(
        Rule(f"[bold cyan]Step {step}/{total}[/bold cyan] · [bold]{title}[/bold]", style="dim")
    )
    if subtitle:
        console.print(f"[dim]{subtitle}[/dim]")
