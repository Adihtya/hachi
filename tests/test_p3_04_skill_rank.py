"""Skill search ranks skills by keyword relevance (BM25)."""

from __future__ import annotations

import textwrap
from pathlib import Path

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_engine(tmp_path: Path, og_content: str | None = None):
    from hachi.og_engine.engine import SkillEngine

    engine = SkillEngine()
    if og_content is not None:
        og_file = tmp_path / "test_skills.og"
        og_file.write_text(textwrap.dedent(og_content), encoding="utf-8")
        engine.load_file(og_file)
    return engine


_SAMPLE_OG = """\
    ::meta
      title: Test Skills

    ::index
      # node-id      | type  | scope | conf | keywords
      weather_skill   | skill | all   | 1.0  | weather, forecast, temperature, rain
      translate_skill | skill | all   | 1.0  | translate, language, translation, text

    ::node[weather_skill]
    ->[:role=skill]
    ->[:keywords=weather, forecast, temperature, rain]

    ::dense
    Get real-time weather forecasts for any location.

    ::node[translate_skill]
    ->[:role=skill]
    ->[:keywords=translate, language, translation, text]

    ::dense
    Translate text between languages using the translation API.
"""


# ---------------------------------------------------------------------------
# Keyword ranking
# ---------------------------------------------------------------------------


def test_bm25_search_finds_the_matching_skill(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path, _SAMPLE_OG)
    results = engine.search("weather forecast")
    assert results, "BM25 search returned no results"
    names = [r["name"] for r in results]
    assert "weather_skill" in names
