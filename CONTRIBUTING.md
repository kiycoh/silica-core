# Contributing to Silica

Thanks for looking. Silica is a solo, pre-1.0 project under active development, so the bar is simple: keep the diff small, keep the vault safe, and match the code that's already there.

## Dev setup

Silica uses [uv](https://github.com/astral-sh/uv). Everything runs through it:

```bash
git clone https://github.com/kiycoh/silica-core.git
cd silica-core
uv sync --extra dev --extra mcp   # drop --extra mcp if you don't touch the MCP server
uv run silica-core doctor              # sanity-check the environment
```

## Before you open a PR

```bash
uv run pytest -q                                                              # tests must pass
uv run lint-imports && uv run mypy silica_core && uv run ruff check silica_core tests   # so must these
```

If you touch ranking, run the acceptance check on a corpus of your own and the
BEIR benchmark before and after; `public/benchmarks.md` says what each measures:

```bash
SILICA_BENCH_CORPUS=/path/to/markdown uv run pytest tests/test_retrieval_check.py -s
uv run scripts/bench_beir.py                    # nDCG@10 on SciFact and NFCorpus, downloads them once into bench/
uv run scripts/bench_beir.py --arm hybrid       # the dense leg, with whatever SILICA_EMBEDDING_* names
uv run scripts/bench_beir.py --compare A B     # two saved runs, paired per query, with a 95% interval
```

- Every change to non-trivial logic (a branch, a parser, a write/gate path) leaves at least one runnable test behind. Follow the existing `tests/test_*.py` style; no new frameworks or fixtures unless the change genuinely needs them.
- If you touch the write path, the invariant you must not break is the one the whole project exists for: **no mutation reaches the vault except through the Injector FSM**, and every write is verify-or-revert. A PR that adds a side channel to the vault will be rejected on principle, not on style.

## Conventions

- **English only.** All code, comments, identifiers, UI copy, and error messages are in English, even though a vault's *content* may be in any language. This keeps the codebase navigable.
- **Conventional commits.** The changelog is generated from history with [git-cliff](https://github.com/orhun/git-cliff), so commit messages matter: `feat(scope): …`, `fix(scope): …`, `docs: …`, `refactor: …`, `test: …`. One logical change per commit.
- **Smallest diff that works.** Follow existing patterns before introducing new ones. No speculative abstractions, no dependency added for what a few lines of stdlib can do.
- **Flag, don't work around.** If you find a leak or an anti-pattern, name it and fix the root cause. Don't route around it with a side channel.

## Reporting

- **Bugs / features:** open a GitHub issue with a minimal reproduction.
- **Security:** do **not** open a public issue. Follow [SECURITY.md](SECURITY.md).

## License

silica-core is licensed under **AGPL-3.0-only**, and its copyright holder also sells commercial
licenses ([LICENSE-COMMERCIAL.md](LICENSE-COMMERCIAL.md)). Both rest on one condition: the copyright
holder can license every line either way. A pull request is therefore merged only after its author has
signed the [Contributor License Agreement](CLA.md). It leaves you the copyright on what you wrote and
gives the copyright holder the right to license it under other terms, commercial ones included. You
sign once, by adding the file the agreement describes to your first pull request.

Every source file keeps its `SPDX-License-Identifier: AGPL-3.0-only` header. See [LICENSE](LICENSE).
