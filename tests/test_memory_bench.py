"""Tests for the memory recall benchmark in benchmarks/memory_bench."""

from __future__ import annotations

from benchmarks.memory_bench.bench import (
    KINDS,
    Query,
    QueryResult,
    load_corpus,
    rank_of,
    report,
    run,
    score,
)


def test_corpus_is_well_formed() -> None:
    corpus = load_corpus()
    ids = [q.id for q in corpus.queries]
    assert len(ids) == len(set(ids))
    assert {q.kind for q in corpus.queries} == set(KINDS)
    for q in corpus.queries:
        assert q.expect, q.id
        assert all(f in corpus.facts for f in q.expect), q.id
    # The keyword backend stores the first 200 characters of a fact.
    assert all(len(text) < 200 for text in corpus.facts.values())
    assert len(set(corpus.facts.values())) == len(corpus.facts)


def test_rank_matches_a_result_that_contains_the_fact() -> None:
    facts = {"f1": "The user prefers dark mode.", "f2": "The cat is named Miso."}
    query = Query(id="q", kind="natural", text="cat name", expect=("f2",))
    results = [
        {"content": "[workspace_state] The user prefers dark mode."},
        {"content": "[workspace_state] [Recorded: today] The cat is  named Miso."},
    ]
    assert rank_of(results, query, facts) == 2
    assert rank_of(results[:1], query, facts) == 0


def test_score_counts_recall_and_reciprocal_rank() -> None:
    query = Query(id="q", kind="keyword", text="x", expect=("f",))
    results = [QueryResult(query, 1), QueryResult(query, 4), QueryResult(query, 0)]
    scores = score(results)
    assert scores["recall@1"] == 1 / 3
    assert scores["recall@5"] == 2 / 3
    assert scores["recall@10"] == 2 / 3
    assert scores["mrr"] == (1 + 1 / 4) / 3


def test_keyword_backend_runs_offline_on_the_corpus() -> None:
    """The fts5_only backend needs no model and no network, so CI can run it."""
    result = report(run("fts5_only"))
    assert set(result["by_kind"]) == set(KINDS)
    assert len(result["ranks"]) == len(load_corpus().queries)
    assert result["by_kind"]["keyword"]["recall@10"] > 0.5
