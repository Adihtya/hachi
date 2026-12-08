"""The marker for an empty value is the same everywhere and never garbled (BB-124)."""

from __future__ import annotations

from hachi.client.models._time_labels import _humanize_next_run

# prose: off
# The marker itself is the one sanctioned em dash; see hachi.client.display.
EXPECTED = "\u2014"
# prose: on


def test_missing_next_run_shows_the_empty_marker() -> None:
    assert _humanize_next_run(None) == EXPECTED
    assert _humanize_next_run("") == EXPECTED
