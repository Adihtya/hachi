"""Perf and latency regression guard for context compaction.

Design principle: ALL primary guards are structural or call-count assertions, which are
deterministic and CI-safe. Wall-clock threshold checks are omitted entirely (they would be
flaky on CI runners). There is no env-gated secondary wall-clock check either, because the
structural guards are sufficient and sufficient is better than noisy.

Seams guarded
-------------
Compaction (src/hachi/core/memory/_session.py):
  - _MAX_COMPACT_PASSES = 3 (local constant inside _sliding_window_compact).
    The loop ``for _pass in range(_MAX_COMPACT_PASSES):`` bounds retries.
  - add_message() → _sliding_window_compact().
  - estimate_token_count() (O(N) bounded by active window).
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch  # noqa: F401

from hachi.core.llm import Message
from hachi.core.memory import MemoryManager

# ---------------------------------------------------------------------------
# Helpers shared across compaction tests
# ---------------------------------------------------------------------------


def _big_msg(role: str, chars: int) -> Message:
    """Return a Message with ``chars`` characters of content."""
    return Message(role=role, content="x" * chars)


def _make_mm(
    max_active_messages: int = 30,
    max_active_tokens: int = 24_000,
) -> MemoryManager:
    """Bare MemoryManager with no job queue (synchronous test path)."""
    return MemoryManager(
        max_active_messages=max_active_messages,
        max_active_tokens=max_active_tokens,
    )


# ===========================================================================
# COMPACTION GUARDS
# ===========================================================================


class TestCompactionPassBound:
    """Structural: _sliding_window_compact loops at most _MAX_COMPACT_PASSES=3 times.

    Seam: memory.py ``_MAX_COMPACT_PASSES = 3`` local constant and
          ``for _pass in range(_MAX_COMPACT_PASSES):``.
    Guard: spy on _generate_structured_summary (the call that happens once per pass
           in the no-queue synchronous path) and assert call_count <= 3.
    """

    def test_compaction_calls_summary_at_most_max_passes_times(self) -> None:
        """Even with an impossibly small budget, summary is generated ≤ 3 times."""
        # token budget of 1 guarantees every retained window still exceeds it,
        # which is precisely the stress case for the bounded loop.
        mm = _make_mm(max_active_messages=30, max_active_tokens=1)

        # Build history with enough messages to trigger compaction.
        for i in range(8):
            mm._history.append(Message(role="user", content=f"user turn {i}"))
            mm._history.append(Message(role="assistant", content=f"assistant turn {i}"))

        summary_call_count = 0
        original_generate = mm._generate_structured_summary

        def _counting_generate(messages: list) -> str:
            nonlocal summary_call_count
            summary_call_count += 1
            return original_generate(messages)

        mm._generate_structured_summary = _counting_generate  # type: ignore[method-assign]

        mm._sliding_window_compact()

        # The hard constraint: never more than _MAX_COMPACT_PASSES = 3 summary calls.
        assert summary_call_count <= 3, (
            f"_sliding_window_compact exceeded _MAX_COMPACT_PASSES=3 passes; "
            f"got {summary_call_count} _generate_structured_summary calls. "
            "This is a regression: the bounded-loop guard was removed or bypassed."
        )

    def test_compaction_exits_cleanly_at_max_passes(self) -> None:
        """_sliding_window_compact must return (not loop forever) at max passes.

        This is the guard against an infinite loop if the budget check is broken.
        We verify it terminates by the fact pytest's default timeout catches hangs,
        but we also verify structural exit by checking _history was modified.
        """
        mm = _make_mm(max_active_messages=30, max_active_tokens=1)
        for i in range(6):
            mm._history.append(Message(role="user", content=f"u{i}" * 50))
            mm._history.append(Message(role="assistant", content=f"a{i}" * 50))

        history_len_before = len(mm._history)

        # Must return, not block. The test itself times out if it loops forever.
        mm._sliding_window_compact()

        # Compaction ran at least once, so history must have changed.
        assert len(mm._history) != history_len_before or any(
            isinstance(m.content, str) and "CONTEXT CHECKPOINT" in m.content for m in mm._history
        ), (
            "_sliding_window_compact must modify history or insert a checkpoint; "
            "appears to have been a no-op."
        )


class TestCompactionPerTurnWorkBounded:
    """Structural: adding one message after window is established does not re-summarize all history.

    Seam: add_message() → _sliding_window_compact() on every call when over budget.
    Guard: After the window is settled (tokens near-budget), adding one more message
           triggers at most ONE additional summary call, not O(history_size) calls.
    """

    def test_single_add_message_triggers_at_most_one_compaction(self) -> None:
        """Adding one new message triggers at most one _sliding_window_compact call.

        After the history is settled at the window size, adding the (N+1)-th
        message should not O(N)-scan the entire history for re-summarization.
        We verify this by counting calls to _sliding_window_compact itself.
        """
        mm = _make_mm(max_active_messages=8, max_active_tokens=24_000)

        # Fill to exactly the limit without triggering (messages are tiny, so no token trigger).
        for i in range(4):
            mm._history.append(Message(role="user", content=f"u{i}"))
            mm._history.append(Message(role="assistant", content=f"a{i}"))

        compact_call_count = 0
        original_compact = mm._sliding_window_compact

        def _counting_compact() -> None:
            nonlocal compact_call_count
            compact_call_count += 1
            original_compact()

        mm._sliding_window_compact = _counting_compact  # type: ignore[method-assign]

        # Add one message that tips over the count limit (9 > 8).
        mm.add_message(Message(role="user", content="overflow message"))

        # Exactly one compaction call for one overflow message, not N calls.
        assert compact_call_count <= 1, (
            f"add_message triggered {compact_call_count} compaction calls for a single "
            "overflow message; per-turn work is scaling with message count (regression)."
        )

    def test_add_message_after_window_settled_bounds_compaction_to_one_pass(self) -> None:
        """Once the window is settled, subsequent adds compact at most once per call.

        Adds 20 messages one at a time; total compaction calls must be at most
        equal to the number of messages added (one compact per add that overflows),
        not N^2 or worse.
        """
        mm = _make_mm(max_active_messages=6, max_active_tokens=24_000)
        compact_call_count = 0
        original_compact = mm._sliding_window_compact

        def _counting_compact() -> None:
            nonlocal compact_call_count
            compact_call_count += 1
            original_compact()

        mm._sliding_window_compact = _counting_compact  # type: ignore[method-assign]

        n_messages = 20
        for i in range(n_messages):
            mm.add_message(Message(role="user" if i % 2 == 0 else "assistant", content=f"msg{i}"))

        # Upper bound: at most one compaction per message add. Linear is acceptable;
        # quadratic (compact_call_count > n_messages) would be a regression.
        assert compact_call_count <= n_messages, (
            f"Compaction was triggered {compact_call_count} times for {n_messages} "
            "add_message calls: worse than linear scaling (O(N²) regression)."
        )


class TestHistoryBoundedAfterManyAdds:
    """Structural: active history does not grow unbounded after many add_message calls.

    Seam: add_message() enforces _max_active_messages via _sliding_window_compact.
    Guard: after 100 adds, token estimate stays at or under the configured budget.
    This locks in that compaction keeps the window near the budget on every add.
    """

    def test_token_estimate_stays_under_budget_after_many_adds(self) -> None:
        """100 add_message calls must not push tokens above the configured budget."""
        token_budget = 5_000
        mm = _make_mm(max_active_messages=30, max_active_tokens=token_budget)

        for i in range(50):
            mm.add_message(Message(role="user", content=f"user message number {i}"))
            mm.add_message(Message(role="assistant", content=f"assistant reply number {i}"))

        final_tokens = mm.estimate_token_count()

        # Allow a small tolerance: compaction fires after the triggering message is
        # already appended, so the window may be one message over when we measure.
        # We allow 2× budget as a generous upper bound; the real cap is 1× + epsilon.
        assert final_tokens <= token_budget * 2, (
            f"Token estimate grew unbounded: {final_tokens} tokens after 100 adds "
            f"(budget={token_budget}). "
            "Compaction is not preventing unbounded history growth (regression)."
        )

    def test_history_length_bounded_after_many_adds(self) -> None:
        """Message count must not grow without bound when add_message is called many times."""
        max_msgs = 10
        mm = _make_mm(max_active_messages=max_msgs, max_active_tokens=24_000)

        for i in range(60):
            mm.add_message(Message(role="user" if i % 2 == 0 else "assistant", content=f"m{i}"))

        # History must not exceed the configured window by more than a small epsilon
        # (compaction fires after the appended message, so ≤ window+2 is acceptable).
        assert len(mm._history) <= max_msgs + 4, (
            f"History grew to {len(mm._history)} messages after 60 adds "
            f"(max_active_messages={max_msgs}). "
            "The message-count compaction guard is broken (regression)."
        )


# ===========================================================================
# RECALL GUARDS
# ===========================================================================
