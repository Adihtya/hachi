# Writing style guide

This guide covers every piece of text in the Hachi repository that a person reads.
Write so a busy engineer can trust each sentence on the first read.

`scripts/check_prose.py` checks the mechanical rules on every commit and in CI.
The rest is judgment, and reviewers apply it.

## Where it applies

The guide applies to:

- Markdown docs, including READMEs, guides, ADRs, and the bug bank.
- Docstrings and code comments, in Python, TypeScript, YAML, and shell.
- Commit messages, pull request descriptions, and issue text.
- Text users see: CLI output, TUI and web UI copy, error messages, and log messages.

It does not apply to:

- Text written for a model: `.og` skills, system prompts, and tool descriptions.
  Changes there change agent behavior, so they go through the eval and benchmark gates in their own pull requests.
- Standard texts we reuse word for word: `LICENSE` and `CODE_OF_CONDUCT.md`.
- Generated files such as `uv.lock` and the OpenAPI client.
- The `design-system/` bundle, which design tools read.
  Its voice section agrees with this guide.

## The short version

1. Write for the reader, and call them "you".
2. Lead with what the reader needs: what it is, what to do, what happens.
3. Use plain words and short sentences.
4. State facts and numbers; skip adjectives that sell.
5. Don't use em dashes.
6. Don't vouch for your own text with words like `honestly` or `genuinely`.
7. Use American spelling.
8. Use sentence case for headings.
9. Put each sentence on its own line in Markdown.
10. Use bold rarely; never use emoji.
11. Docstrings and comments describe what the code does now, not its history.
12. Name symbols and files, never line numbers.

## Voice

Hachi's docs should sound like a capable colleague explaining something at a whiteboard: clear, friendly, and exact.
Stripe and Linear are good models.

Address the reader as "you".
Use "Hachi" or the component name as the subject when describing behavior: "Hachi stores credentials in the OS keyring."
Use "we" only for things the maintainers promise to do, such as response times in `SECURITY.md`.

Write in the present tense and the active voice.
"The gate rejects the change" is better than "the change will be rejected by the gate".

Prefer the plain word: "use" over "utilize", "start" over "initiate", "help" over "facilitate".

A claim needs its evidence next to it.
If a number depends on conditions, state the conditions in the same sentence.
If you can't measure it, describe what the code does instead of how good it is.

Keep it short.
Cut any sentence that the reader would not miss.
Don't summarize what you just said, and don't announce what you are about to say.

## Words and patterns to avoid

These are the habits that make text read as machine-written.
Each one either sells instead of informing or adds words without adding meaning.

<!-- prose: off -->

| Kind | Examples | Do this instead |
|:--|:--|:--|
| Hype | robust, seamless, powerful, comprehensive, crucial, cutting-edge, first-class, leverage, game-changer, effortless, delve, pivotal | State what it does or give the number. |
| Filler | honestly, genuinely, truly, frankly, it's worth noting, to be clear, in practice, simply, obviously | Delete the word. The sentence is stronger without it. |
| Jargon | moat, god-tier, load-bearing, single source of truth, north star, The Rails, The Net | Use the plain name of the thing. |
| Drama | structurally impossible, here's the thing, not just X but Y, the key insight, let's dive in | State the point directly. |
| British spelling | behaviour, colour, licence, initialise, organisation, analyse | behavior, color, license, initialize, organization, analyze |

<!-- prose: on -->

The check catches the words above.
It can't catch the patterns below, so reviewers look for them:

- A list of exactly three items chosen for rhythm rather than content.
- A rhetorical question followed by its answer.
- A dramatic contrast, such as `It's not a tool. It's a platform.`
- A sentence that only restates the heading above it.
- A closing paragraph that summarizes the section.
- A caveat box that walks back the claim before it.
  Fix the claim instead.

## Punctuation

Don't use em dashes.
Use a period to split the thought, a comma or parentheses for an aside, or a colon to introduce what follows.

<!-- prose: off -->

| Instead of | Write |
|:--|:--|
| The gateway binds loopback — it refuses public interfaces. | The gateway binds loopback. It refuses public interfaces. |
| Skills — the `.og` files — are versioned. | Skills (the `.og` files) are versioned. |
| One rule matters most — tests are the contract. | One rule matters most: tests are the contract. |

<!-- prose: on -->

A spaced en dash counts as an em dash.
The one exception is the marker for an empty value in tables and fields.
Use the `EMPTY_VALUE` constant for it (`hachi.core.display` in Python, `frontend/src/lib/ui/format.ts` in the frontend) instead of writing the character.
An unspaced en dash or a hyphen in a number range, such as 2-3, is fine.

Use straight quotes in code and Markdown source.
End list items with a period only when they are full sentences.

## Markdown

Use sentence case for headings: capitalize the first word and proper nouns only.
Write "Supported versions", not "Supported Versions".
If the check flags a real proper noun, add it to `scripts/prose_rules.toml`.

Put each sentence on its own line, and don't wrap a sentence across lines.
The rendered page looks the same, and a diff then shows exactly which sentence changed.

Don't put `---` rules between sections; headings already separate them.

Use bold for a label the reader must find on screen, or for the one warning on a page.
Don't start list items with a bold phrase.
Use italics only for a term you are defining.

Don't use emoji.
Images belong in the README banner and in diagrams that explain something.

Link to files with relative links, and check that they exist.
Refer to code by file and symbol, such as `core/agent/_loop.py` `ExecutionLoop.run`, never by line number.

## Docstrings and comments

Python docstrings follow the Google style.
Start with a one-line summary in the imperative mood.
Add `Args`, `Returns`, and `Raises` sections when the signature doesn't make them obvious.

```python
def compact_history(messages: list[Message], budget: int) -> list[Message]:
    """Shrink the history so it fits in the token budget.

    Keeps the system prompt and the latest turn, and summarizes older turns first.

    Args:
        messages: The conversation so far, oldest first.
        budget: The most tokens the result may use.

    Returns:
        A new list. The input is not modified.

    Raises:
        BudgetError: If the system prompt alone is over budget.
    """
```

`scripts/check_docstrings.py` checks the layout in every file a change touches under `src/`, and the whole file has to pass.
Public classes and functions need a docstring; methods, modules, and `__init__` don't.

A docstring describes what the code does now.
History belongs in git, in the bug bank, and in ADRs, so don't write "Phase 1 update" or a list of past fixes.

A comment explains why the code is the way it is, when the code can't say it.
Don't restate what the next line does.

You may cite a bug bank entry (`# BB-114: ...`) or an ADR, because both are public and kept current.
Don't cite internal audit or task ids such as `HIGH-003` or `ADV-023`; say the reason in words.

## Commit messages and pull requests

Commit headers follow Conventional Commits: `type(scope): summary`.
The type is one of `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `perf`, `build`, `ci`, `style`, or `revert`.
Keep the header to 72 characters, in the imperative mood, with no period at the end.

The body says why the change was made and anything a reviewer can't see in the diff.
The same writing rules apply.

A pull request description says what changed, why, and how you verified it.
Paste the real test results, not a summary of them.

## Text users see

CLI output, UI copy, errors, and log messages follow the same rules.

Product copy also follows the brand voice in `design-system/readme.md`: calm, plain, and never alarming.
Hachi refers to itself by name in the third person, as in "Hachi is resting", and never as "I".
Use sentence case for every label and button.

An error message says what went wrong and what to do next.
For example: `No API key found. Run hachi quickstart to add one.`.
Don't blame the user, and don't apologize.

Log messages are for the person debugging later.
Include the values that matter, and keep the wording stable so people can search for it.

## The check

Run it on the whole repo, on some paths, or on a message:

```bash
uv run python scripts/check_prose.py                 # every tracked file in scope
uv run python scripts/check_prose.py docs/guides     # one folder
uv run python scripts/check_prose.py --stats         # counts per rule
uv run python scripts/check_prose.py --commit-msg .git/COMMIT_EDITMSG
```

`pre-commit` runs it on staged files and on your commit message.
CI and `scripts/preflight.py` run it on the whole repo.

| Rule | What it flags |
|:--|:--|
| `em-dash`, `en-dash` | Em dashes, and spaced en dashes used as em dashes. |
| `mojibake` | Garbled text from a wrong encoding, such as an em dash saved as three characters. |
| `hype`, `filler`, `jargon`, `drama` | The word lists in `scripts/prose_rules.toml`. |
| `spelling` | British spellings. |
| `tracking-id` | Internal audit and task ids. |
| `line-ref` | References such as `file.py:120`. | <!-- prose: ignore[line-ref] -->
| `dead-path` | Links and repo paths that don't exist. |
| `emoji` | Emoji in docs, comments, docstrings, and commit messages. |
| `md-heading-case` | Title Case headings. |
| `md-one-sentence`, `md-wrapped` | Two sentences on one line, or one sentence across two. |
| `md-bold-lead`, `md-rule` | List items that open in bold, and `---` dividers. |
| `commit-header` | Commit headers that don't follow Conventional Commits. |

In Python files the check reads comments and strings only, so names in code are never flagged.

Sometimes a rule is wrong for a line, such as when you quote someone or write a test fixture.
Add `prose: ignore[rule-id]` in a comment on that line, or wrap a block in `prose: off` and `prose: on`.
Prompts written for a model that live in Python files go in such a block too.
Use these sparingly; a reviewer will ask why.

To change a word list or allow a proper noun, edit `scripts/prose_rules.toml` in its own pull request.
