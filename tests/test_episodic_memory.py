"""Tests for build_episode_summary, a pure function with no LLM."""

from __future__ import annotations

# ---------------------------------------------------------------------------
# build_episode_summary: pure function tests
# ---------------------------------------------------------------------------


class TestBuildEpisodeSummary:
    """Pure function: deterministic, no LLM, no I/O."""

    def _fn(self, interactions, **kw):
        from hachi.core.memory import build_episode_summary

        return build_episode_summary(interactions, **kw)

    def test_empty_returns_empty_string(self) -> None:
        assert self._fn([]) == ""

    def test_single_turn_contains_user_input(self) -> None:
        interactions = [
            {
                "user_input": "What is the capital of France?",
                "agent_output": "Paris is the capital of France.",
                "tool_calls": [],
            }
        ]
        result = self._fn(interactions)
        assert "What is the capital of France?" in result
        assert "Paris is the capital of France." in result
        assert "1 turn" in result

    def test_multi_turn_counts_correctly(self) -> None:
        interactions = [
            {"user_input": f"Turn {i}", "agent_output": f"Response {i}", "tool_calls": []}
            for i in range(5)
        ]
        result = self._fn(interactions)
        assert "5 turn" in result
        assert "Turn 0" in result
        assert "Turn 4" in result

    def test_tool_calls_included(self) -> None:
        interactions = [
            {
                "user_input": "List files",
                "agent_output": "Here are the files.",
                "tool_calls": ["list_directory", "read_file"],
            }
        ]
        result = self._fn(interactions)
        assert "list_directory" in result
        assert "read_file" in result

    def test_respects_max_chars_cap(self) -> None:
        # Generate a large interaction to force truncation
        long_input = "A" * 200
        interactions = [
            {"user_input": long_input, "agent_output": long_input, "tool_calls": []}
            for _ in range(20)
        ]
        result = self._fn(interactions, max_chars=300)
        assert len(result) <= 320  # allow for the truncation note
        assert "truncated" in result

    def test_user_input_snippet_truncated(self) -> None:
        long_input = "X" * 300
        interactions = [{"user_input": long_input, "agent_output": "ok", "tool_calls": []}]
        result = self._fn(interactions)
        # Individual field is capped at 120 chars + ellipsis, total won't have 300 X's
        assert "X" * 121 not in result

    def test_sparse_fields_no_crash(self) -> None:
        # Missing keys should not crash
        interactions = [{"user_input": None, "agent_output": "", "tool_calls": None}]
        result = self._fn(interactions)
        assert isinstance(result, str)
        assert result != ""  # header line still present

    def test_empty_tool_calls_not_included(self) -> None:
        interactions = [{"user_input": "hi", "agent_output": "hello", "tool_calls": []}]
        result = self._fn(interactions)
        assert "Tools:" not in result


# ---------------------------------------------------------------------------
# upsert_episode + search_episodic round-trip
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Part D regression: search_delegations must redact results
# ---------------------------------------------------------------------------
