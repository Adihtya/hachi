# Memory recall benchmark

The memory recall benchmark measures how well each memory backend finds a fact Hachi stored, so backends can be compared with numbers ([ADR-0009](../architecture/adr/0009-store-memory-in-sqlite.md)).
The code and the corpus are in `benchmarks/memory_bench`.

## What it measures

The corpus in `benchmarks/memory_bench/corpus.json` holds 60 facts about a fictional user and their workspace, and 45 queries.
Each query lists the fact it should find, and belongs to one of three kinds, 15 each:

| Kind | Example | Fact it should find |
|:--|:--|:--|
| `keyword` | `Neovim theme` | The user prefers Neovim as their code editor, with the Gruvbox theme. |
| `natural` | `What editor does the user prefer?` | the same fact |
| `paraphrase` | `Which text tool does the user write software in?` | the same fact |

Many facts are close to each other on purpose, such as several services, meetings, and people, so the ranking matters.

For each backend, the benchmark creates a throwaway folder, stores every fact through the memory provider protocol (`upsert`), checks that all 60 were stored, and runs each query (`search`, top 10).
A result matches a fact when it contains the fact's text.
It reports:

- Recall at 1, 5, and 10: the share of queries whose fact is in the top 1, 5, or 10 results.
- Mean reciprocal rank (MRR): the average of 1 divided by the rank of the right fact, or 0 when it's missing.

## Backends

| Backend | What it is |
|:--|:--|
| `fts5_only` | Keyword search over the `.og` memory files, which an install without the `memory` extra uses. |
| `chroma` | Semantic search on ChromaDB, the default with the `memory` extra. |
| `hybrid` | ChromaDB and the keyword index merged with reciprocal rank fusion (`memory.graph = true`). |
| `sqlite` | Vector search with `sqlite-vec`, with keyword results filling the places left, over the `.og` memory files (ADR-0009). |

## Running it

```bash
uv run python -m benchmarks.memory_bench                         # every backend
uv run python -m benchmarks.memory_bench fts5_only               # one backend
uv run python -m benchmarks.memory_bench --output benchmarks/memory_bench/results.json
```

`fts5_only` runs offline in a few seconds.
`chroma` and `hybrid` need the `memory` extra, and ChromaDB downloads its embedding model the first time, so that run needs a network connection.
None of them needs a model key.

When a change affects recall, rerun the benchmark, update `results.json` and the table below in the same pull request, and say what changed.

## Results

Measured on 2026-12-05, after the fixes in BB-136 and BB-137, with the `sqlite` backend added in #281:

| Backend | Recall at 1 | Recall at 10 | MRR | Keyword, at 1 | Natural, at 1 | Paraphrase, at 1 |
|:--|--:|--:|--:|--:|--:|--:|
| `fts5_only` | 0.71 | 0.82 | 0.74 | 1.00 | 1.00 | 0.13 |
| `chroma` | 0.91 | 1.00 | 0.93 | 1.00 | 1.00 | 0.73 |
| `hybrid` | 0.91 | 1.00 | 0.93 | 1.00 | 1.00 | 0.73 |
| `sqlite` | 0.91 | 1.00 | 0.93 | 1.00 | 1.00 | 0.73 |

The `sqlite` backend matches `chroma` on every number, because it embeds with the same model and its vectors are the same.
Merging its vector and keyword results with equal-weight reciprocal rank fusion scored 0.80 at 1 overall and 0.40 at 1 on paraphrased questions: a fact found by both searches got both scores, so a wrong fact that shared a word with the question outranked the right one.
So the backend lists vector results first, and keyword results fill the places left.

With 60 facts, recall at 10 says little once a backend returns ten results, so recall at 1 and MRR are the numbers to compare.
Paraphrased questions share few words with their facts, which is where vector search is needed (#281).

What changed the numbers:

- BB-136: the ChromaDB recall filter compared squared L2 distances against a threshold written for cosine distance, so it kept at most one result per query.
  Before the fix, `chroma` had recall at 1 of 0.64, and 0.13 on paraphrased questions.
- BB-137: the keyword backend required every word of a query to appear in one fact, so a natural question found nothing.
  Before the fix, `fts5_only` had recall at 1 of 0.29, and 0.00 on natural questions.
