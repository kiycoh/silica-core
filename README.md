<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/kiycoh/silica-core/main/assets/banner.svg" />
  <img src="https://raw.githubusercontent.com/kiycoh/silica-core/main/assets/banner-light.svg" alt="Silica Core" width="720" />
</picture>

**Lightweight, local evidence retrieval tools for code and research**

Silica locates the source, symbol, page, or passage you and your agents need. Maximum signal, minimum machinery.

<p align="center">
  <a href="https://pypi.org/project/silica-core/"><img src="https://img.shields.io/pypi/v/silica-core?style=flat&labelColor=000000&color=000000" alt="PyPI" /></a>
  <a href="https://github.com/kiycoh/silica-core/blob/main/LICENSE"><img src="https://img.shields.io/github/license/kiycoh/silica-core?style=flat&labelColor=000000&color=000000" alt="License" /></a>
</p>

</div>

<!-- The MCP registry proves ownership of the PyPI package by finding this
     string in the description PyPI renders, which is this file. -->
<!-- mcp-name: io.github.kiycoh/silica-core -->

Silica indexes the markdown, code, PDFs and office files under one root and
serves them to [Claude Code, Cursor, Hermes, Codex, OpenCode and every other popular harness](#harnesses), as MCP tools or as shell commands that print the same
JSON. A hit is a path, a section, a line, a window of text and the numbers
to judge it by. The harness owns the loop.

<p align="center">
  <img src="https://raw.githubusercontent.com/kiycoh/silica-core/main/assets/overview.gif" alt="silica-core in 58 seconds: an agent that makes 2.9 tool calls a task where it made 4.0, the three commands that install it, a search reply with its file, page, line and coverage, a reply that says two of the words are nowhere in the folder, Claude Code answering with the PDF, page and line it read, and four measured use cases each with its limit" width="900">
</p>

Three commands, then a question asked the way you would ask any other. The
harness calls `silica_search`, and the answer carries the file, the page and
the line it came from.

## Install

In Claude Code, install [the plugin](#how-the-claude-code-plugin-works)
instead: it brings its own server.

```bash
uv tool install 'silica-core[mcp]'         # BM25 over documents and their sections (faster, lighter)
uv tool install 'silica-core[mcp,dense]'   # in addition the dense leg: numpy, a static model (still fast, more precise)
```

The second line adds the dense leg: `numpy` and a static model2vec model, no
torch and no GPU. It stays inert until the model is named and the sections
are embedded, in the last stanza of the Quickstart. Take it when the questions
are paraphrases that share no words with the text; an exact term or an
identifier is answered by the lexical leg either way, and only that leg
reports `terms_absent`.

`pipx` works the same. The package and the command are `silica-core`, the
tools are `silica_*`.

Upgrading from 0.9 or older: the `silica` command is `silica-core` since
0.10.0 (`silica` belongs to silica-harness). A client registered by an older
`silica setup` still launches `silica mcp`, which stops starting once uvx
fetches 0.10.0. Run `silica-core setup <client>` once and it rewrites that
entry.

## Quickstart

In any folder of markdown, code, PDFs or office files:

```bash
silica-core init                              # adopt the folder: ignore file, vault.yaml, first index; the MCP server serves adopted folders only
silica-core search "leveled compaction" -k 5  # the best located passages
silica-core setup claude                      # register the MCP server, write the guidance block into ~/.claude/CLAUDE.md

# optional, with the [dense] extra: the dense leg, a static model, nothing leaves the machine
export SILICA_EMBEDDING_MODEL=model2vec/minishlab/potion-retrieval-32M
silica-core index --embed
```

<p align="center">
  <img src="https://raw.githubusercontent.com/kiycoh/silica-core/main/assets/search-hit.png" alt="silica-core search &quot;leveled compaction&quot; over nine LSM papers: the hit carries the file, p. 5 and the passage; beside it the PDF is open on that page with the same passage highlighted" width="900" />
</p>

Nine arXiv papers, indexed in 2.1 s. The hit names the file, the page and
the passage; the page beside it is the check.

## Tools

| Tool | Shell | Returns |
|---|---|---|
| `silica_files` | `silica-core files` | the inventory and what the index did with each file: `indexed`, `changed`, `excluded`, `failed`, `unconverted`; with `since`, only what changed after a time |
| `silica_search` | `silica-core search` | ranked passages: path, section, line, BM25, matched terms, `coverage`, the query terms absent from the corpus and the corpus's closest spellings of them, what the search could not read, how many as strong matches it did not show (pass the read ones as `exclude` for the next), and on a converted note whether its original changed since |
| `silica_read` | `silica-core read` | a slice by lines or by heading (a page, in a PDF), the outline, and a `version` to carry forward |
| `silica_code_pack` | `silica-core code-pack` | an AST context pack for one source file inside a character budget |
| `silica_write_note` | `silica-core write-note` | one atomic write, linted for structure and unresolved wikilinks |

In a source tree every function, method, class and constant is its own unit:
a hit's `section` is the symbol, `span` its lines, and
`silica_read(path, section=…)` serves the body. For a symbol whose name is
known, grep wins; for a question that names none, the search comes first:
the tool description and the block `silica-core setup claude` writes say so. The
contract, the reply shapes and the acceptance checks are in
[TOOLS.md](TOOLS.md). Nothing needs an API key or a network.

## Commands

The five above, and these. `silica-core <command> --help` lists the options,
and `--vault DIR` before the command names another root than the folder you are
in. The Claude Code plugin alone puts no `silica-core` on your `PATH`: write
`uv run --frozen --project <plugin folder> --extra mcp --extra dense` before it
([which folder](#what-it-runs-reads-and-downloads)).

| Command | What it does | To go back |
|---|---|---|
| `silica-core init` | adopts the folder: writes `vault.yaml`, and `.silicaignore` in a code repository, and builds the index under `~/.silica/index/` | [delete them](#uninstall) |
| `silica-core setup <client>` | registers the MCP server in that client. `--list` names the clients, `--dry-run` shows the change and writes nothing | restore the `.bak.<date>` file it leaves beside the config. For `claude`: `claude mcp remove --scope user silica-core`, and delete the Silica block in `~/.claude/CLAUDE.md` |
| `silica-core index` | brings the index up to date. A search does it by itself; this does it ahead. `--rebuild` starts from nothing | |
| `silica-core index --embed` | also makes the vectors of the sections, with the model `SILICA_EMBEDDING_MODEL` names. For an endpoint on another machine, `--allow-remote` lets the text leave this one, and is remembered for that host | unset the variable; for the permission, delete `~/.silica/embedding_consent.json` |
| `silica-core index --prune` | lists the indexes whose folder is gone and deletes nothing. `--prune --yes` deletes what it lists, `--prune --json` prints the list as JSON | `silica-core index` in the folder builds it again |
| `silica-core import <file>` | writes the text of a PDF or an office file into a `.md` beside it; with MinerU, scans and images too | delete the `.md` |
| `silica-core doctor` | checks this install and this folder: index, embedder, reranker, parsers, what it can convert. `--json` for a script | |
| `silica-core models install` | downloads an embedder and a reranker for an NVIDIA GPU or an Apple Silicon Mac, about 980 MB, and turns them on | [Turn them off](#turn-them-off-or-remove-them) |
| `silica-core mcp` | the MCP server, which your client starts. `--retrieval local-hybrid` uses [the models on this machine](#the-models-on-your-gpu), `--extended` adds the wikilink tools | |
| `silica-core repl` | a small agent over the same tools, in the terminal. It needs `SILICA_MODEL` | |
| `silica-core connect` | the bridge to the Obsidian app, with the `[connect]` extra | |
| `silica-core update` | says whether a newer version is out and which command installs it; in a git checkout it pulls it. `--check` only looks | |

## Library

```python
from silica_core import Engine
eng = Engine("path/to/folder")
eng.search("compaction", within=["projects/lsm"])
eng.read("projects/lsm/notes.md", section="Flush", within=["projects/lsm"])
eng.files(within=["projects/lsm"])
eng.search("compaction", prop=["status: open"])
eng.properties(folder="projects")["props"]   # each note's path and its frontmatter, now
```

One `Engine` is live per process: constructing another retires the first.
`within` scopes the statistics too: a scoped reply's scores, counts and word lists are computed over the listed files alone.
Outside `within` a file reads as missing.

## How search says no

A ranked list always has a top, even when the corpus does not answer. Three
fields say how much the result is worth:

- `coverage`: the share of the query's idf mass the hit's matched terms carry. Near 1, every rare term matched; near 0, only common words did.
- `terms_absent`: query terms that occur nowhere in the corpus.
- `matched_terms`: the words this hit actually contains.

<p align="center">
  <img src="https://raw.githubusercontent.com/kiycoh/silica-core/main/assets/search-says-no.png" alt="silica-core search &quot;raft consensus log replication&quot; over the same nine papers: terms_absent lists raft and consensus, coverage falls to 0.19, and the top hit is a passage about data replication rather than Raft" width="900" />
</p>

`raft consensus log replication` over the same nine papers: `raft` and
`consensus` occur in none of them, `coverage` falls to 0.19, and the top hit
is about data replication. On 254 papers the top hit of an answered question
carries 0.69 to 1.00; a question the corpus does not cover, 0.44. Silica
exposes the signals; the harness decides whether to stop, read or rephrase.

## What a reply also says (0.12)

Asked in November 2026, nine models named what they need from a knowledge
layer; each of these was kept only where a probe on a production model
showed the failure it fixes ([TOOLS.md](TOOLS.md) has the numbers):

- `scope` counts every file the search could not read, an office file with no extracted `.md` beside it included, so a folder of `.docx` no longer reads as silent.
- A hit from a converted note carries `source_state`: `stale` when its PDF was replaced after the conversion, before the passage is quoted.
- `terms_near` offers the corpus's closest spelling of an absent word (`quitanllu` → `quitanlu`) instead of leaving a misspelt name to read as absent.
- `unseen` counts the ranked documents as strong as the weakest shown that were not shown; `exclude` takes the paths already read and serves the next ones, so a long list is paged instead of re-fetched.
- `silica_files(since=…)` lists only what changed after a time, dated: what changed since the last session.

## Notes by property

Both tools take `prop`, a list of `key: value` read in the notes' frontmatter
(the shell commands do not):

```
silica_files(prop=["status: open"])
silica_search("payment terms", prop=["type: contract", "company: [[Acme]]"])
silica_files(prop=["due >= 2026-12-23"], order="due")   # a date or a number, closest first; "-due" turns it round
```

A note passes when it carries all of them. Case is ignored, quotes around the
value too, and a list passes by any of its elements. Write a link in
frontmatter between quotes, `company: "[[Acme]]"`: without them YAML reads a
list inside a list. The frontmatter is read from the disk at every call, so an
edit counts at once and no index has to be rebuilt.

A filtered search ranks as if the folder held only the notes that pass. Its
`scope` says how many they are (`prop_docs`), which keys no note carries, often
a typo (`prop_unknown`), and how many notes have a frontmatter that cannot be
read and so pass no filter (`prop_unreadable`). Only Markdown notes have
properties: a PDF is found through the `.md` converted from it.

## Benchmarks

Each run had its rule written first. A difference counts as shown when the 95%
interval of the paired difference stays above zero. The rest is under
[what did not show](#what-did-not-show), and not shown does not mean equal.

### What it is measured to do

| You have | Measured | Its limit |
|---|---|---|
| A coding agent on a repository | With the same embedder, file MRR 0.68 against zvec-grep's 0.54 on 20 SWE-QA questions. Under Claude Code, the same answers for 2 fewer tool calls a question and 27% less spend. | The Claude Code run is one repository, ours, on Claude Haiku 5.5. Better answers were not shown. |
| A folder of documents that keeps growing | At 100,019 passages the right document is in the first 10 for 0.943 of 400 questions with EmbeddingGemma 2, and for 0.840 by words alone. | That index took 67 minutes on a GPU. Words alone took 63 seconds. |
| Statutes, asked about in a layperson's words | With both models the right article comes first for 0.287 of 150 questions, against 0.087 by words. Claude Haiku then answers 502 of 570 right, against 489. | Against grep and file reads the answers are not shown to be better. They take 1.3 fewer tool calls. |
| PDFs with scanned pages | Read since 0.15.0: 75 of 80 answers right. Version 0.14.1 read none of the 24 files and got 14. | The scans were clean. The test shows the folder can be read and does not grade the reading. |

### Against other local retrievers

nDCG@10 on BEIR SciFact · NFCorpus, the same documents and queries for every
arm. BEIR's published BM25 baselines are 0.665 · 0.325. Silica's lexical index
needs no model; the others serve lexical search from an index that also holds
embeddings.

| Mode | Silica | zvec-grep 0.2.2 | ck 0.7.11 |
|---|---:|---:|---:|
| Lexical | **0.662 · 0.311** | 0.649 · 0.297 | 0.630 · 0.289 |
| Hybrid, same `potion-retrieval-32M` embedder | **0.675 · 0.328** | 0.672 · 0.330 | |

Code, on the twenty SWE-QA questions zvec-grep publishes for its own
benchmark, same embedder, k = 10, scored on the files and symbols the
reference answer rests on.

| Arm | file hit@5 · @10 | file MRR | symbol hit@10 | symbol recall | chars returned |
|---|---:|---:|---:|---:|---:|
| **Silica**, hybrid | **0.85 · 0.90** | **0.68** | **0.75** | **0.24** | 8,266 |
| Silica, vectors | 0.80 · 0.85 | 0.67 | 0.65 | 0.21 | **6,225** |
| Silica, lexical | 0.65 · 0.75 | 0.47 | 0.45 | 0.14 | 8,194 |
| zvec-grep 0.2.2, hybrid | 0.65 · 0.75 | 0.54 | 0.55 | 0.17 | 7,326 |
| zvec-grep 0.2.2, vector | 0.60 · 0.80 | 0.61 | 0.55 | 0.18 | 6,821 |
| zvec-grep 0.2.2, FTS | 0.45 · 0.60 | 0.36 | 0.45 | 0.11 | 6,690 |

On BEIR the two hybrids tie at the 95% interval: the same vectors rank the
same, with no daemon and no vector store. On code, Silica's hybrid file MRR
is +0.135 over zvec-grep's hybrid (95% interval +0.01 to +0.27), paired per
question. The fusion also gains +0.21 MRR and +0.30 symbol hit over Silica's
lexical arm; no reranker or graph expansion is involved.

On this measured scope, Silica matches zvec-grep 0.2.2 on BEIR and leads
the paired SWE-QA code-localization replay with the same embedder. Later
versions of zvec-grep were not run.

The static model is kept for code. On documents, at 100,019 passages and with
the whole question as the query, it ranked below words alone (MRR@20 0.536 against
0.754), which is why a folder of documents
[no longer gets it](#what-each-folder-gets).

### Documents, with the models on your GPU

Measured on 2026-12-12 and 2026-12-13 on Italian legal text, with the code that
became `silica-core models install`. The 400 questions are 200 on rulings of
Italian administrative courts (ITACaseHold, Apache-2.0) and 200 on passages of
EU acts (MuPLeR-retrieval, EUPL-1.2). Whole EU acts (MultiEURLEX, CC BY 4.0)
fill the folder out. Right document in the first 10:

| Passages in the folder | Words alone | With EmbeddingGemma 2 | Difference, 95% interval |
|---:|---:|---:|---:|
| 25,001 | 0.895 | **0.970** | +0.075, +0.048 to +0.102 |
| 100,019 | 0.840 | **0.943** | +0.102, +0.070 to +0.135 |
| 385,972 | 0.795 | **0.905** | +0.110, +0.077 to +0.145 |

At 100,019 passages, MRR@20 with the whole question as the query:

| Words | Words, reranker | Gemma 2 | Gemma 2, reranker |
|---:|---:|---:|---:|
| 0.754 | 0.792 | 0.825 | **0.870** |

The reranker adds +0.045 to Gemma 2 (+0.018 to +0.072), all of it on the EU acts.
At the median a search took 327 ms by words, 628 with Gemma 2 and 906 with both,
in the faster of two rounds; the other gave 364, 806 and 1,162 ms.

The answers were measured on the same folders. Claude Haiku 5.5 writes its own
searches, and an answer is right when it cites the expected document in words
that are in it.

- **A statute and a case file.** 394 articles of the Italian insolvency code and
  51 invented documents, 295 questions written by a model, 570 answers a
  configuration. Grep and file reads got 477 right, words alone 489 and both
  models **502**. Both over words is +0.022 a question, +0.001 to +0.043.
- **100,019 passages.** 400 questions asked twice. Words alone got 664 of 800
  right, words with the static model 657 and both models **681**. Both over the
  static model, which the plugin ran then, is +0.030, +0.009 to +0.051, all of
  it on the EU acts.

The models cost most when the index is built. At 100,019 passages it took 67.5 minutes
with Gemma 2 on a PyTorch server, against 63 seconds for words, and 173 MiB
against 84. The llama.cpp server that `models install` sets up embedded 56.5
texts a second where PyTorch embedded 29.2, on the statute's articles. In a
separate run an index of 24,989 sections took 349 s with it against 835 s, at
the same MRR.

### Under a harness

Retrieval matters only if the agent does less work without losing the answer.
These are separate experiments and are not pooled:

| Workload and arm | Runs | Quality | Search used | Turns | Tool calls | Seconds | Warm cost |
|---|---:|---:|---:|---:|---:|---:|---:|
| Repository, search-first contract | 20 | Judge 59.7 | 17/20 | **4.7** | | **24** | $0.197 |
| Repository, same plugin without contract | 20 | Judge 50.6 | 0/20 | 6.5 | | 28 | **$0.180** |
| Documents, resident Silica tools | 12 tasks | 12/12 correct | 12/12 | **3.9** | **2.9** | | **$0.20** |
| Documents, no plugin | 12 tasks | 12/12 correct | | 5.0 | 4.0 | | $0.22 |

The repository result is one repetition: turns improve by 1.75 (95% interval
0.55 to 3.05 fewer), while Judge and cost remain inconclusive. The document
rows belong to a 144-run study over twelve questions and a 5.5M-token corpus.
They establish less work on that workload, not a universal agent claim.

Measured again on 2026-12-12, with Claude Haiku 5.5 and plugin 0.14.1: 40
questions asked twice on this project's own repository and design records,
5,577 files. Claude Code alone named every expected decision in 61 of 70 scored
answers, the plugin arm in 60 (-0.014, -0.099 to +0.071), and neither invented
one. The plugin arm made 3.95 tool calls a question against 5.99 (-2.04, -2.61
to -1.46) and spent 0.361 USD against 0.495. The same plugin without its vectors
scored 58 of 70 at the same cost, so the static model showed no value on that
corpus.

### What did not show

- **Better answers than grep.** On the statute, both models beat grep and file
  reads by the rule written first, 502 of 570 against 477. A check made
  afterwards did not hold that up. Two blind readers judged the other articles cited in
  failed rows, and 53 of them answer as well as the expected one. With those
  accepted the difference is +0.009, -0.013 to +0.030.
- **Better answers under Claude Code.** 35 scored questions cannot see a
  difference under about 9 points.
- **The reranker without Gemma 2.** Over words and the static model: +0.030 a
  question, -0.001 to +0.061. On 445 documents the test cannot tell vectors,
  reranker and both apart. At 100,019 passages it can.
- **The models on code.** In replays of an agent's recorded code searches,
  Gemma 2 found the right function less often and the reranker's gain was not
  shown, so a code folder keeps the static model. The tasks are on closed code
  and their rows are not published.
- **Vectors holding up better as the folder grows.** From 100,019 to 385,972
  passages words lose 0.045 and vectors 0.038.
- **A case file whose questions use its words.** On the invented documents every
  configuration answers about 95 times in 100, and none is told apart.
- **Four changes to the search.** Twenty shorter hits in place of eight (+0.013,
  -0.011 to +0.037, for 26% more spend), a statute-like sentence written by the
  model in place of its query, the chain of titles above each article added to
  the index, and the model's keyword groups left out. None passed, and the
  search is as it was.

Every table with its sets, intervals and limits is in
[benchmarks](public/benchmarks.md), which also says what can be rerun from this
repository. The December benches are kept outside it and their rows are not
published. The texts are public and named there.

## Harnesses

`silica-core setup <client>` writes the registration into the client's own config
and backs up what was there; for `claude` it also puts a guidance block, when
to search before grep, into `~/.claude/CLAUDE.md`. `silica-core setup --list`
names the clients: `claude`, `codex`, `cursor`, `windsurf`, `zed`, `cline`,
`roo`, `continue`, `goose`, `opencode`, `openhands`, `gemini`, `antigravity`, `dsh`,
`hermes`, `openclaw`, `agent-zero`, `claude-desktop`, `lmstudio`,
`anythingllm` and `librechat`; `shell`, `python` and `generic` print recipes
for anything else. The server serves the folder the client opens in;
`--vault DIR` or `SILICA_VAULT` fixes the root.

Every written block, and the Claude Code plugin, run `silica-core mcp --retrieval
local-hybrid`: the index, and the vectors where there is
[a model for the folder](#the-models-on-your-gpu), are built in the background at
start. Until the vectors land the search is lexical and says `dense: warming`; on
later starts the first search waits up to 3 s for the ones on disk. Nothing leaves
the machine. `npx skills add kiycoh/silica-core` installs the skills (the one
that tells an agent when to reach for the tools, and five that explain,
summarize, compare, schematize and diagram from the indexed documents), and
nothing else. Shell recipes,
Docker and the REPL are in [public/harnesses.md](public/harnesses.md).

## The models on your GPU

By words alone, a search finds the passages that use the question's words. Two
models add the ones that say it in other words: an embedder, EmbeddingGemma 2,
and a reranker, `bge-reranker-v2-m3`, which reads the question and each of the
first 20 passages together and reorders them. They run on this machine's GPU,
never on its processor, and one command installs both:

```bash
silica-core models install
```

### What each folder gets

This is what the Claude Code plugin and every entry `silica-core setup` writes do:

| Folder | With the models installed | Without them |
|---|---|---|
| documents | words, EmbeddingGemma 2 and the reranker | words alone |
| code | words, `potion-retrieval-32M` and, for the order of the code, `shimmer`: small static models that need no GPU | the same |

Without the models, the first search of a session in a folder of documents says
in its `dense` field that it ranked by words alone, and which command adds them.

A folder counts as code when it is under git and holds at least one source file
that git does not ignore: the `venv/` of a folder of documents does not make it one.
Notes and PDFs kept under git are documents, and so are configuration, data and
web pages (`.json`, `.yaml`, `.toml`, `.ini`, `.cfg`, `.html`, `.css`). What
`.silicaignore` names, hidden folders and dependencies such as `node_modules` are
not looked at. One script is enough, though: to search such a folder as documents,
write `sources: [prose]` in its `vault.yaml`, which wins over what the folder
holds and leaves the code out of the index. `silica-core doctor` names the file
that made a folder count as code.

The rule goes by folder, not by file: a search uses the vectors of one model, so
the documents inside a repository are searched with potion too. A static model you name yourself in `SILICA_EMBEDDING_MODEL`
(`model2vec/…`) takes the embedder's place in every folder.

**On documents** (2026-12-13). Claude Haiku 5.5 answered 400 questions over
100,019 passages, twice, with each setup. An answer counts when it quotes the
right document.

| Against words and potion, what the plugin ran up to 0.15.0 | Right answers in 100 | |
|---|---|---|
| the embedder and the reranker together | 3.0 more, 95% interval 0.9 to 5.1 | shown |
| the reranker alone | 1.8 more, 95% interval -0.1 to 3.7 | not shown |

That is why the command installs both or neither.

**On code** neither of the two was shown to help, so potion stays. The case for
it is small: on [20 questions in plain language](#benchmarks) the file MRR is
0.68 with it and 0.47 by words alone. When an agent was asked for the decision
records of a repository, potion did not show a gain: 35 questions, +0.029, 95%
interval -0.051 to +0.108.

### If you used 0.15.0 or older

The plugin and the entries `silica-core setup` writes used potion in every
folder. In folders of code it still does. In folders of documents, notes kept
under git included:

- **Without the models installed,** search is by words alone. The vectors potion
  made are not used and not deleted. To search with them as
  before, add this line to `~/.silica/.env`, which silica-agent reads too:

  ```bash
  SILICA_EMBEDDING_MODEL=model2vec/minishlab/potion-retrieval-32M
  ```

- **With the models installed,** the first session in each folder makes vectors
  with EmbeddingGemma 2. Potion's are kept. The command says so before it asks.

In every folder where a search uses vectors, those of PDFs are made once more, in
the first session after the update: they are now stored by page number, so that
silica-agent and the plugin, which read a PDF's text differently, can share them.
The vectors of notes are taken over as they are. The old files, `embed.json` and
`embed.q8` (or `embed.f32`) in the folder's index under `~/.silica/index/`, stay on
disk, 17 to 34 MB for 32,000 sections by the model: an older version that opens the same folder still
uses them. When none does, they can be deleted by hand. Nothing here deletes them.

Code is the other way round. This version cuts fourteen more languages by
function, Go and Rust among them. An older silica-core that searches an index
this version built finds none of their functions until it rebuilds the index
itself, with its own `silica-core index --rebuild`.

### When a folder changes kind

The first source file in a folder of documents, or the last one gone from a
folder of code, changes the folder's model at the next session. That session
makes the new model's vectors if they are not there yet, and its first search says
so in the `dense` field, naming the source file when there is one. Nothing is
deleted: each model's vectors have files
of their own in the folder's index, under `~/.silica/index/`
(`embed-<model>-….json` and `.q8`), so going back embeds only what changed in
between. The words index is not touched.

### Install them

It works on Linux x86-64 with an NVIDIA GPU. It names the GPU and its free
memory, says what it downloads, and asks before it does:

| | Linux | Mac |
|---|---|---|
| [llama.cpp](https://github.com/ggml-org/llama.cpp) b13171, the official build, MIT | 37 MB | 17 MB |
| EmbeddingGemma 2, Apache 2.0 | 310 MB | 310 MB |
| `bge-reranker-v2-m3`, Apache 2.0 | 636 MB | 636 MB |

Each file is checked by checksum and goes into `~/.silica/models`. Then the
command starts the two servers and tries them. From the next session every
`silica-core mcp --retrieval local-hybrid`, the plugin's included, starts them
and uses them. `silica-core search` in a shell does not. Run again, the command
downloads nothing and only tries them.

```bash
silica-core models install --yes              # download without asking
silica-core models install --device Vulkan0   # another card, by llama.cpp's name; only NVIDIA ones were tried
```

**On a Mac** with Apple Silicon the command takes llama.cpp's build for it and
its Metal GPU. **It was never run on a real Mac:** we have none. If one of the
models does not answer there, the command says `not installed` and search stays
as it is. Intel Macs are refused, because llama.cpp's build for them has no
Metal.

**Without a GPU** it says `no NVIDIA GPU found: nothing was installed, search
stays as it is`. With under 1,700 MiB of GPU memory free it stops before
downloading, too.

**Terms of use.** EmbeddingGemma 2 comes under Apache 2.0, and its model card
adds that whoever deploys it must adhere to Google's
[Gemma Prohibited Use Policy](https://ai.google.dev/gemma/prohibited_use_policy).
Among other things it speaks of personal data and of the unlicensed practice of
a profession: read it before using the model in one.

### See whether they are on

`silica-core doctor` has a `models` line: `off`, or each model with `running on
port …` or `not running`, and whether this folder uses them. What a search used
is in its own reply:

- `dense`: whether the vectors took part, or why not.
- `rerank`: `{"ran": true, ...}`, or `{"ran": false, "why": ...}` with the order it would have had without. No `rerank` at all means the reranker is off.

### What they hold

One server per model for the whole machine, on ports 12411 (embedder) and 12410
(reranker), with about 1,100 and 400 MiB of GPU memory. They keep running when
the session ends. After 15 minutes without a search they give back all but 400 MiB
of it, and the next search takes about 3 s instead of 0.2.

No search waits for a server that is still starting. Each session first asks
both servers once by itself; until they answer, searches go on without them and
say so. The first time ever, and after a driver update, the card takes a minute or
two to prepare: measured, 62 s for the embedder and 22 for the reranker. A server
that does not start, for instance because another program filled the card or has
its port, is tried again a minute later.

### Turn them off or remove them

There is no command for it. Delete the record of the installation, and the next
session does not use them; `silica-core models install` turns them on again
with nothing to download.

```bash
rm ~/.silica/models.json
```

To remove them, also stop the servers and delete the downloads. Not the whole
`~/.silica/models`: silica-agent keeps a model of its own there.

```bash
pkill -f -- '--port 1241[01] --device'
rm -r ~/.silica/models/driver-cache ~/.silica/models/*-llama-b*.tar.gz ~/.silica/models/*-bge-reranker-v2-m3-*.gguf ~/.silica/models/*-embeddinggemma-2-*.gguf
```

### With servers of your own

Start them by hand:

```bash
llama-server -m embeddinggemma-2-Q8_0.gguf --embeddings --host 127.0.0.1 --port 1240 -c 16384 -b 4096 -ub 4096 -np 4
llama-server -m bge-reranker-v2-m3-Q8_0.gguf --reranking --host 127.0.0.1 --port 1241 -b 1024 -ub 1024
```

llama.cpp's build 10053 could not load the embedder; b13171 does. Name them in
`~/.silica/.env`, which the CLI and every MCP server read when they start, the
trailing spaces included:

```bash
SILICA_EMBEDDING_BASE_URL=http://127.0.0.1:1240/v1
SILICA_EMBEDDING_MODEL=embeddinggemma-2
SILICA_EMBEDDING_DOC_PREFIX="title: none | text: "
SILICA_EMBEDDING_QUERY_PREFIX="task: search result | query: "
SILICA_RERANK_BASE_URL=http://127.0.0.1:1241/v1
```

- **The reranker** is then the one used everywhere, in shell searches and in code folders as well, and `models install` does nothing while that line is there. Only a server on this machine works: another address is refused.
- **The embedder** is used by the shell commands and by `silica-core mcp` without `--retrieval local-hybrid`. That option never uses an endpoint of yours. Build the vectors with `silica-core index --embed`, and again when files change: a search does not embed them by itself.

Delete the lines to go back.

## How the Claude Code plugin works

In Claude Code the plugin is all you need: it brings its own server and the
skills. The [Install](#install) section above and `silica-core setup claude`
are for other clients; with both, two servers serve the same folder.

### Install

It needs [uv](https://docs.astral.sh/uv/) on `PATH`, which starts the server.

```bash
claude plugin install silica-core --marketplace kiycoh/silica-core
```

That one step works on Claude Code 2.1.275 or later, and
`/plugin install silica-core --marketplace kiycoh/silica-core` does the same
inside a session. On an older client, add the marketplace first:
`claude plugin marketplace add kiycoh/silica-core`, then
`claude plugin install silica-core@silica-core`.

### First run

1. Start Claude Code in the folder you want to search.
2. Wait for the first start. It is slower than the next ones: uv installs the
   packages, once.
3. Press **Index** above the prompt, or type `/silica-init`. Nothing is
   indexed until you do.
4. Ask a question about the folder. Claude searches it with `silica_search`.
   In a folder whose code is indexed the server downloads two small models the
   first time, and until the vectors are built the search is lexical and its
   replies say `dense: warming`. In a folder of documents it searches by words
   alone, until you [install the models](#the-models-on-your-gpu).

### Update

Refresh the marketplace, then the plugin. The new version loads in the next
session.

```bash
claude plugin marketplace update silica-core
claude plugin update silica-core@silica-core
```

### What it runs, reads and downloads

The plugin is an MCP server plus a small mod in `hooks/`. Neither
one sends your files, prompts or conversation anywhere.

- **The server** starts with `uv run --frozen --project <plugin folder>`.
  The plugin folder is
  `~/.claude/plugins/cache/silica-core/silica-core/<version>`, with the
  version `claude plugin list` shows. The first time, uv installs the
  packages pinned in `uv.lock` from PyPI (and a Python build if the machine
  has no Python 3.11 or newer). In a folder whose code is indexed the server
  also downloads, once each, the `potion-retrieval-32M` and `shimmer` (1.5 MB)
  models from Hugging Face and the parsers of the languages it reads (19 MB on Linux) from GitHub.
  Without the parsers a source file is indexed in unnamed 80-line windows;
  once they can be downloaded, the server's next start or `silica-core index` names them.
  Nothing else is downloaded. If you ran `silica-core models install`, in
  folders of documents it starts [those models](#the-models-on-your-gpu).
- **Indexing.** In a folder that isn't indexed yet, the mod shows an
  **Index** button above the prompt; `/silica-init` does the same. Either one
  runs `uv run --frozen --project <plugin folder> --extra mcp --extra dense
  silica-core init` in that folder, which writes `vault.yaml` there (plus
  `.silicaignore` in a code repository) and builds the index under
  `~/.silica`. **Not here** hides the button for that folder. Nothing is
  indexed until you ask.
- **Search hints.** In an indexed folder, when you ask a question that names
  no file or symbol, the mod adds one line asking Claude to try
  `silica_search` before grep. It also adds the search guidance to the system
  prompt, unless your `CLAUDE.md` already has it. The mod reads three
  environment variables, `CLAUDE_CONFIG_DIR`, `HOME` and `USERPROFILE`, only
  to find that `CLAUDE.md` and to skip your home folder.
- **Docs upkeep.** In an indexed folder with a `docs/` folder, the mod helps
  Claude keep the docs in step with the code. It asks; Claude decides, and
  no write is ever refused.
  - After a write worth recording (a new file, a manifest, 30 changed lines
    in a turn, or a file an ADR lists), Claude gets one reminder: bring
    `docs/` up to date, or say there is nothing to record.
  - When a turn that wrote under `docs/` ends, the mod checks those files
    for links and code paths that lead nowhere, two ADRs with one number,
    and an accepted ADR whose Decision changed. Claude fixes what it agrees
    is a defect or says why it is not; the check asks at most twice a turn.
  - At the start of an interactive session it reads `docs/adr/` and
    `docs/specs/` and runs `git`, then shows above the prompt how many
    records name what is not there and how many have files that changed
    since. `/silica-docs` lists them.
  - A record whose frontmatter has `implementation:` (`implemented`,
    `partial`, `pending`, `draft`, `dropped` or `n/a`) is held to it:
    `implemented` and `partial` name a commit or a path in `implemented_in`,
    `pending` and `draft` name none, `partial` and `dropped` carry an
    `implementation_note`.

### On an older Claude Code

The **Index** button, `/silica-init`, the search hints and the docs upkeep
come from the mod, which needs Claude Code 2.1.293 or later. An older client
still runs the server and the skills. Index a folder from a terminal opened
in it instead:

```bash
uv run --frozen --project <plugin folder> --extra mcp --extra dense silica-core init
```

### When it does not work

- **The silica tools are missing, or Claude Code says it could not connect to
  `plugin:silica-core:silica-core`.** The server did not start; `/mcp` shows
  its state. The usual causes are uv missing from `PATH` and a first install
  that failed. Start the server by hand in the folder to read the error:

  ```bash
  uv run --frozen --project <plugin folder> --extra mcp --extra dense silica-core mcp --retrieval local-hybrid
  ```

  When all is well it prints `serving 5 tools on stdio, waiting for a client`;
  Ctrl+C ends it.
- **No Index button.** It never shows in your home folder or in `/`, which
  are too large to index whole. After **Not here** it stays hidden in that
  folder, and `/silica-init` still indexes it. On a client older than
  2.1.293, see above.
- **What this machine can read.** `silica-core doctor` checks the install
  and the folder:

  ```bash
  uv run --frozen --project <plugin folder> --extra mcp --extra dense silica-core doctor
  ```

### Uninstall

```bash
claude plugin uninstall silica-core@silica-core
```

The plugin leaves two things behind:

- `vault.yaml`, and `.silicaignore` in a code repository, in each folder you
  indexed;
- the indexes in `~/.silica/index/`, one folder each.

Delete them by hand. An index deleted while the plugin is still installed is
rebuilt the next time its folder is searched. `silica-core index --prune`
lists the index folders whose folder is gone and deletes nothing;
`--prune --yes` removes exactly what it lists. The index of a folder on a disk
that is not mounted stays, and so does one that does not say which folder it
is for.

## Notes

- **What it reads:** markdown, `.txt`, `.rst` and PDFs with a text layer directly, one PDF page per section; DOCX, EPUB, FB2, RTF, XLS and ODF converted with no extra; scanned PDFs, images, PPTX and XLSX through `silica-core import` with [MinerU](https://github.com/opendatalab/MinerU); audio and video with `ffmpeg` plus `SILICA_STT_BASE_URL`; CSV readable by line, excluded from search. In a source tree the code lane adds source files and their `json`, `yaml`, `toml`, `cfg` and `ini`: by function, class and method in Python, TypeScript, JavaScript, Java, C, C++, C#, Go, Rust, Ruby, PHP, Kotlin, Swift, Scala, Bash, Lua, Elixir, Haskell and Zig; in 80-line windows in SQL, Dart, Julia, R, Perl, Clojure, Erlang, OCaml, F#, Objective-C (`.m`), Groovy, Vue and Svelte. `silica_code_pack` has callers and imports for the first six alone. `silica-core doctor` says which lanes this machine has.
- **The dense leg:** section embeddings that catch a paraphrase sharing no rare word with the answer. `uv tool install` stays lexical until `silica-core index --embed`, with the `[dense]` extra's local model or any OpenAI-compatible `/v1/embeddings` endpoint. Text leaves the machine only for a remote endpoint, and only after `silica-core index --embed --allow-remote` grants that host once. Variables and reply states in [TOOLS.md](TOOLS.md), the ollama recipe in [public/harnesses.md](public/harnesses.md).
- **More surfaces:** `silica-core mcp --extended` adds the wikilink tools; `silica-core connect` (extra `[connect]`) hosts the bridge the Obsidian plugin dials into, so writes land through the vault API while the app is open; `silica-core repl` runs a small reference agent over the same tools, the one surface that needs a model (`SILICA_MODEL`).
- **Not in the core:** no memory lane, prompt injection, summaries or undo journal. Undo is git.

## License

AGPL-3.0-only: see [LICENSE](LICENSE). Running silica-core as it ships, from the command line, as an MCP server or behind an agent harness, costs nothing for any purpose, paid work included, and neither does building on it inside your own organization. A closed product or service built on it, by importing it or by reusing its code, needs a commercial license: see [LICENSE-COMMERCIAL.md](LICENSE-COMMERCIAL.md).

Versions up to and including 0.14.1 were released under MIT and remain under it.
