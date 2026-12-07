"""Regression tests for the chat-first launch of the Hachi cockpit.

BB-172: a fresh cockpit launch opened on the dashboard with no focusable
composer on screen, so a new user saw no place to type, and the chat view
seeded a hardcoded demo transcript plus a demo plan. The design spec
(``docs/design/hachi-tui-spec.md``, "Focus altitude") makes chat the default.

The keyboard model is focus dependent, per the spec's "Navigation & focus"
section: while the composer holds focus, printable keys type and navigation
runs on chords (``⌃K``, ``⌃O``); with no text input focused, the ``g`` prefix
and the single-key hotkeys are live.

Run with::

    uv run pytest -q tests/unit/tui/cockpit/test_chat_default_view.py
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import TYPE_CHECKING, Any, TypeVar, cast

from textual.widgets import ContentSwitcher, Input, Static

if TYPE_CHECKING:
    from textual.pilot import Pilot

_T = TypeVar("_T")


def _run(coro: Coroutine[Any, Any, _T]) -> _T:
    """Run an async coroutine synchronously (no pytest-asyncio dependency)."""
    return asyncio.run(coro)


def _widget(pilot: Pilot[None], selector: str) -> Any:
    """Return the widget matching *selector* on the screen the pilot shows."""
    return pilot.app.screen.query_one(selector)


def _plain(pilot: Pilot[None], selector: str) -> str:
    """Return the plain text a Static widget currently renders."""
    content = cast("Static", _widget(pilot, selector)).content
    return str(getattr(content, "plain", content))


def _composer(pilot: Pilot[None]) -> Input:
    """Return the chat composer Input from the running app."""
    return cast("Input", _widget(pilot, "#chat-composer"))


def _assert_composer_on_screen(pilot: Pilot[None]) -> None:
    """Assert the composer is laid out inside the visible frame."""
    region = _composer(pilot).region
    assert region.width >= 1, f"composer has no width: {region}"
    assert region.height >= 1, f"composer has no height: {region}"
    assert pilot.app.screen.region.contains_region(region), (
        f"composer region {region} is clipped by {pilot.app.screen.region}"
    )


class TestChatFirstLaunch:
    """A fresh launch opens on the chat workspace with a usable composer."""

    def test_app_opens_on_chat(self) -> None:
        """BB-172: the cockpit opens on the chat view, not the dashboard."""

        async def _body() -> None:
            from hachi.tui.cockpit.app import CockpitApp
            from hachi.tui.cockpit.screen import CockpitScreen

            async with CockpitApp().run_test(size=(80, 24)) as pilot:
                screen = pilot.app.screen
                assert isinstance(screen, CockpitScreen)
                assert screen._current_view == "chat"
                switcher = screen.query_one("#cockpit-switcher", ContentSwitcher)
                assert switcher.current == "view-chat"
                assert _widget(pilot, "#view-chat").display

        _run(_body())

    def test_composer_is_focused_at_80x24(self) -> None:
        """BB-172: at 80x24 the composer is on screen and holds focus."""

        async def _body() -> None:
            from hachi.tui.cockpit.app import CockpitApp

            async with CockpitApp().run_test(size=(80, 24)) as pilot:
                _assert_composer_on_screen(pilot)
                assert pilot.app.focused is _composer(pilot)

        _run(_body())

    def test_composer_stays_visible_after_resize_to_80x24(self) -> None:
        """BB-172: shrinking the terminal to 80x24 keeps the composer on screen."""

        async def _body() -> None:
            from hachi.tui.cockpit.app import CockpitApp

            async with CockpitApp().run_test(size=(120, 40)) as pilot:
                await pilot.resize_terminal(80, 24)
                await pilot.pause()
                _assert_composer_on_screen(pilot)

        _run(_body())

    def test_composer_stays_visible_with_a_full_transcript(self) -> None:
        """BB-172: transcript lines scroll instead of pushing the composer away."""

        async def _body() -> None:
            from hachi.tui.cockpit.app import CockpitApp

            async with CockpitApp().run_test(size=(80, 24)) as pilot:
                composer = _composer(pilot)
                for index in range(12):
                    composer.value = f"message {index}"
                    await pilot.press("enter")
                await pilot.pause()

                _assert_composer_on_screen(pilot)
                assert pilot.app.focused is composer

        _run(_body())


class TestChatEmptyState:
    """A fresh chat shows an empty state with starter prompts, not demo history."""

    def test_no_demo_transcript_on_first_launch(self) -> None:
        """BB-172: the hardcoded demo conversation is gone."""

        async def _body() -> None:
            from hachi.tui.cockpit.app import CockpitApp

            async with CockpitApp().run_test(size=(80, 24)) as pilot:
                text = _plain(pilot, "#chat-transcript")
                assert text.strip(), "the empty state rendered nothing"
                assert "AI funding" not in text
                assert "On it." not in text
                assert "Gathering sources" not in text

        _run(_body())

    def test_empty_state_offers_starter_prompts(self) -> None:
        """BB-172: the empty state teaches what Hachi can do."""

        async def _body() -> None:
            from hachi.tui.cockpit.app import CockpitApp

            async with CockpitApp().run_test(size=(80, 24)) as pilot:
                text = _plain(pilot, "#chat-transcript").lower()
                assert "research a company" in text
                assert "triage my inbox" in text

        _run(_body())

    def test_empty_state_clears_once_a_message_arrives(self) -> None:
        """The empty state makes way for the first real turn."""

        async def _body() -> None:
            from hachi.tui.cockpit.app import CockpitApp

            async with CockpitApp().run_test(size=(80, 24)) as pilot:
                composer = _composer(pilot)
                composer.value = "hello hachi"
                await pilot.press("enter")
                await pilot.pause()

                text = _plain(pilot, "#chat-transcript")
                assert "hello hachi" in text
                assert "research a company" not in text.lower()

        _run(_body())

    def test_rail_has_no_demo_plan(self) -> None:
        """BB-172: the right rail no longer fabricates a per-turn plan."""

        async def _body() -> None:
            from hachi.tui.cockpit.app import CockpitApp

            async with CockpitApp().run_test(size=(120, 40)) as pilot:
                rail = _plain(pilot, "#chat-rail").lower()
                assert "context" in rail
                assert "what's next" not in rail
                assert "search sources" not in rail

        _run(_body())


class TestCockpitNavigation:
    """The cockpit navigation model survives the chat-first default."""

    def test_altitude_toggle_reaches_the_dashboard_and_back(self) -> None:
        """ctrl+o goes from chat to the cockpit home and back."""

        async def _body() -> None:
            from hachi.tui.cockpit.app import CockpitApp
            from hachi.tui.cockpit.screen import CockpitScreen

            async with CockpitApp().run_test(size=(80, 24)) as pilot:
                screen = pilot.app.screen
                assert isinstance(screen, CockpitScreen)
                await pilot.press("ctrl+o")
                assert screen._current_view == "dashboard"
                await pilot.press("ctrl+o")
                assert screen._current_view == "chat"

        _run(_body())

    def test_palette_opens_while_the_composer_is_focused(self) -> None:
        """ctrl+k opens the palette even though Input binds ctrl+k by default."""

        async def _body() -> None:
            from hachi.tui.cockpit.app import CockpitApp
            from hachi.tui.cockpit.palette import CommandPalette

            async with CockpitApp().run_test(size=(80, 24)) as pilot:
                assert pilot.app.focused is _composer(pilot)
                await pilot.press("ctrl+k")
                await pilot.pause()
                assert isinstance(pilot.app.screen, CommandPalette)

        _run(_body())

    def test_escape_blurs_the_composer(self) -> None:
        """Escape leaves chat focus so operator hotkeys are live."""

        async def _body() -> None:
            from hachi.tui.cockpit.app import CockpitApp

            async with CockpitApp().run_test(size=(80, 24)) as pilot:
                assert pilot.app.focused is _composer(pilot)
                await pilot.press("escape")
                assert pilot.app.focused is None

        _run(_body())

    def test_approval_modal_opens_from_chat(self) -> None:
        """Esc blurs the composer, then 'a' opens the approval modal."""

        async def _body() -> None:
            from hachi.tui.cockpit.app import CockpitApp
            from hachi.tui.cockpit.approval import ApprovalModal

            async with CockpitApp().run_test(size=(80, 24)) as pilot:
                await pilot.press("escape")
                await pilot.press("a")
                await pilot.pause()
                assert isinstance(pilot.app.screen, ApprovalModal)

        _run(_body())

    def test_g_prefix_navigates_from_operator_focus(self) -> None:
        """g d and g c work once no text input holds focus."""

        async def _body() -> None:
            from hachi.tui.cockpit.app import CockpitApp
            from hachi.tui.cockpit.screen import CockpitScreen

            async with CockpitApp().run_test(size=(80, 24)) as pilot:
                screen = pilot.app.screen
                assert isinstance(screen, CockpitScreen)
                await pilot.press("escape")
                await pilot.press("g")
                await pilot.press("d")
                assert screen._current_view == "dashboard"
                await pilot.press("g")
                await pilot.press("c")
                assert screen._current_view == "chat"
                assert pilot.app.focused is _composer(pilot)

        _run(_body())
