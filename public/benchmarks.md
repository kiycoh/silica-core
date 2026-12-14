# Benchmarks

Every number the README leans on, with what produced it. Measured 2026-09-09
unless a paragraph says otherwise. The harnesses are `scripts/bench_beir.py`
for retrieval, `scripts/bench_code.py` for code search, `scripts/baseline.py`
and `scripts/judge.py` for the agentic runs, and
`tests/test_retrieval_check.py` for the acceptance check on a corpus of your
own. The measures of December 2026 are in the
[last section](#documents-and-statutes-december-2026), made with benches kept
outside this repository.

## How search says no, in numbers

Measured on 254 converted papers (22 MB): the answered questions scored
0.69 to 1.00 on their top hit, a question the corpus does not cover scored
0.44. No boolean is derivable from lexical signals alone, so Silica exposes
the numbers and the harness decides to stop, read, or rephrase.

The same column, read down the hits, says whether one document or several
are in contention. Best section per document on that corpus: `0.99 · 0.67 ·
0.60` is one paper, `0.97 · 0.94 · 0.67` is two, `0.79 · 0.73 · 0.72` is
spread, `0.44 · 0.29 · 0.28` is nothing. Only the absolute level tells the
first shape from the last, so Silica reports the column and no ratio between
its neighbours: a ratio scores the first and the last shape alike.

## What the dense leg buys

On the 254-paper corpus: 8,835 sections embed in 161 s, and a paraphrase
with none of the papers' rare words, "should the unit that gets indexed be a
passage or the whole document when the texts are long", goes from the fourth
document to the first, landing on that paper's section 5 rather than its
abstract (`tests/test_retrieval_check.py`). The same question in Italian
stays unanswered with that English model: another language needs a
multilingual embedder, not a bigger one.

## Retrieval benchmark

`scripts/bench_beir.py` scores the document ranking on two BEIR corpora of
paper abstracts with document-level judgements, SciFact (5,183 documents,
300 queries) and NFCorpus (3,633, 323), written as one `.md` per document,
the same folder handed to every arm.

**Lexical only, no model**

| Arm | nDCG@10: SciFact · NFCorpus |
|---|---|
| **Silica**, BM25 over documents, then over their sections | **0.662 · 0.311** |
| zvec-grep 0.2.2, `--fts` | 0.649 · 0.297 |
| ck 0.7.11, `--lex` | 0.630 · 0.289 |

BEIR's published BM25 baselines are 0.665 and 0.325. Only the first row is a
model-free index: `--fts` and `--lex` are served from one their tool builds
with embeddings in it.

**The same embedder on both sides**, `potion-retrieval-32M`, static, no server

| Arm | nDCG@10: SciFact · NFCorpus |
|---|---|
| **Silica**, hybrid, the `[dense]` extra | **0.675 · 0.328** |
| zvec-grep 0.2.2, hybrid, RRF over its lexical and vector arms | 0.672 · 0.330 |

**The best embedder each was measured on**

| Arm | nDCG@10: SciFact · NFCorpus |
|---|---|
| **Silica**, hybrid, `nomic-embed-text` through Ollama | **0.713 · 0.349** |
| ck 0.7.11, `--sem`, `bge-small` | 0.706 · 0.327 |
| ck 0.7.11, hybrid, `bge-small` | 0.668 · 0.319 |

Paired per query with a 95% bootstrap interval, the whole second block is a
tie, and so are zvec-grep's `--fts` on SciFact and ck's `--sem` on SciFact;
every other gap clears zero. So the second block is the one that matters:
the same vectors rank the same, and Silica gets there in 13k lines of Python
with no daemon, no vector store and no bundled model. ck's fusion sits below
its own dense arm on both corpora, the cost of a keyword arm and a score
threshold in front of it. zvec-grep has no row in the third block: its
transformer models run through onnxruntime, whose CUDA provider wants a
cuDNN this machine lacks, and on CPU `local/nomic-embed-text-v1.5` took
25 GB before the kernel killed it.

Inside Silica the dense leg is worth +0.052 and +0.038 with nomic, both
clear of zero. With the static model it is +0.017 on NFCorpus, clear, and
+0.014 on SciFact, inside the interval (-0.010 to +0.037), so potion is
shown to help on one corpus of the two.

**What the fusion adds to the embedder**, measured 2026-09-10 with
`--arm dense`, the same nomic vectors ranked alone, best section per
document, no BM25 and no RRF:

| Arm | nDCG@10: SciFact · NFCorpus |
|---|---|
| BM25 | 0.662 · 0.311 |
| nomic alone | 0.702 · 0.347 |
| BM25 + nomic, RRF | 0.709 · 0.351 |

Paired, the hybrid is +0.007 and +0.003 over nomic alone, inside the
interval on these abstracts, and it wins more queries than it loses (64/44
and 104/88). The lexical leg is what serves `terms_absent` and an exact
identifier, which no embedder does.

Configuration measured and left as it is: one vector per document instead of
per section (0.721 on SciFact, where a document *is* one abstract, at
1,391 ms a query against 239 ms, and on real documents it returns the
introduction rather than the passage), Snowball stemming (+0.002 and +0.005,
MRR@10 down on the second), and nomic's task prefixes (measured 2026-09-10:
`search_document: ` on every section and `search_query: ` on the query, as
its model card requires, -0.004 on SciFact and +0.002 on NFCorpus, both
inside the interval; the knobs stay, `SILICA_EMBEDDING_DOC_PREFIX` and
`SILICA_EMBEDDING_QUERY_PREFIX`, empty by default, and the README's example
sets them because the card asks for them). Query latency is not tabulated
because zvec-grep ran in `direct` mode, one process and one model load per
query.

```bash
uv run scripts/bench_beir.py                    # downloads SciFact and NFCorpus once into bench/
uv run scripts/bench_beir.py --arm hybrid       # the dense leg, with whatever SILICA_EMBEDDING_* names
uv run scripts/bench_beir.py --compare 'scifact-zg-full-*' 'scifact-hybrid-sections-potion-*'
# n=300  diff nDCG@10 = -0.0034  95% CI [-0.0186, +0.0121]  -> noise
```

## Code search against zvec-grep

Measured 2026-09-10, `scripts/bench_code.py`: the question as the query, the
ranked hits against the code the reference answer rests on. Two task sets.
The 20 SWE-QA questions zvec-grep publishes for its own benchmark, at the
commits it pins, eleven repositories from requests (62 files) to sqlfluff
(4,904); the evidence is the files and symbols the judge's reference answer
names, annotated by four Sonnet agents from those references and checked
mechanically (every recorded line defines its symbol, 138 symbols). And the
twelve local questions of `scripts/baseline.py`, evidence lines located by
grep. Both sides embed with the same model, potion-retrieval-32M, static,
in-process for Silica and `local/potion-retrieval-32m` for zvec-grep 0.2.2.
Silica's index here is the code index (`SILICA_INDEX_CODE`): one unit per
function, method, class or constant, the module residue between them,
80-line windows where no parser applies, BM25 over the units and one vector
per unit, fused by rank; the identifier tokenizer that came with it (the
whole name and its words) left the BEIR abstracts where they were, 0.662 and
0.311.

A hit locates a symbol when its anchor line falls inside the symbol, or its
range overlaps the symbol and is not more than three times longer, so a
whole-class hit earns nothing for a method inside it. `chars` is what the
caller receives for ten hits, the hits' JSON or zg's agent markdown with its
short preview.

**The 20 SWE-QA questions**, k = 10

| Arm | file hit@5 · @10 | file MRR | symbol hit@10 | symbol recall | chars |
|---|---|---|---|---|---|
| **Silica, hybrid** | **0.85 · 0.90** | **0.68** | **0.75** | **0.24** | 8,266 |
| Silica, lexical | 0.65 · 0.75 | 0.47 | 0.45 | 0.14 | 8,194 |
| Silica, vectors alone | 0.80 · 0.85 | 0.67 | 0.65 | 0.21 | 6,225 |
| zvec-grep, hybrid | 0.65 · 0.75 | 0.54 | 0.55 | 0.17 | 7,326 |
| zvec-grep, `--vector` | 0.60 · 0.80 | 0.61 | 0.55 | 0.18 | 6,821 |
| zvec-grep, `--fts` | 0.45 · 0.60 | 0.36 | 0.45 | 0.11 | 6,690 |

**The 12 local questions**

| Arm | file hit@5 · @10 | file MRR | symbol hit@10 | symbol recall |
|---|---|---|---|---|
| **Silica, hybrid** | **0.75** · 0.83 | **0.45** | **0.75** | **0.68** |
| Silica, lexical | 0.67 · 0.83 | 0.43 | 0.67 | 0.53 |
| zvec-grep, hybrid | 0.67 · 0.83 | 0.43 | 0.67 | 0.57 |
| zvec-grep, `--vector` | 0.58 · 0.75 | 0.32 | 0.50 | 0.50 |
| zvec-grep, `--fts` | 0.67 · 0.75 | 0.36 | 0.50 | 0.43 |

Paired per question, Silica hybrid against zvec-grep hybrid: on the 20
SWE-QA questions file MRR +0.135 with a 95% interval of +0.010 to +0.271,
eight wins and two losses, and file recall, symbol hit and symbol recall
clear of zero too; on all 32 the sign holds and the intervals touch zero
(file MRR +0.091, -0.001 to +0.186), because on the local twelve the two
hybrids tie. Against `--vector`, zvec-grep's best mode here, symbol hit
+0.219 (+0.062 to +0.375) and the rest noise. Inside Silica the fusion is
worth file MRR +0.135 and symbol hit +0.219 over the lexical leg, both
clear; against the vectors alone it is neutral on SWE-QA and decisive on
the local set (0.45 against 0.31), so no fusion weight was tuned.
Indexing, from nothing to lexical index plus vectors: sympy 34 s + 31 s
against `zg index` 79 s, django 28 + 26 against 71, at under 280 MB. Query
time is not comparable: zg's process loads its model per query in `direct`
mode. Raw runs, gold and provenance are kept under `bench/swe-qa/`.

**The ask that puts the search first**, `scripts/baseline.py`, arm S on the
20 SWE-QA questions with Sonnet, one repetition, judged blind against
zvec-grep's reference answers by `scripts/judge.py`. Three texts carry the
ask: `silica_search`'s description opens with it and names what not to do
("for a question that names no identifier, call this before Grep, Read or
Glob; do not grep for the words of a question"); a `UserPromptSubmit` hook
in the plugin adds one line before a question that names no identifier,
asking the model to say whether the search applies and blocking nothing
(16 of the 20 questions qualify); and the block `silica-core setup claude` writes
between markers into `~/.claude/CLAUDE.md`. With the ask the search ran in
17 of 20 runs (27 calls, 6 reads) at 4.7 turns and 24 s a question, judge
59.7; the same plugin without it searched in none, at 6.5 turns and 28 s,
judge 50.6. Paired, turns -1.75 (-3.05 to -0.55) and seconds -4.5 clear of
zero, cost +$0.018 (-0.005 to +0.041) and judge +9.1 (-8.2 to +25.7) inside
the interval at one repetition, 13 wins and 6 losses. Against the same
morning's grep-and-reads arm the judge is +15.4 (+3.3 to +28.6). In the same
grid zvec-grep's MCP search, with the guidance `zg install` writes, was
chosen once in its 20 runs. The hook was removed on 2026-09-18: it fired on
every question in every session, root or not; the description and the
guidance block stay.

**Half the description, the same ask.** The description above ran at 2,046
characters; on 2026-09-11 a copy cut to 1,047 by deletion alone (the
opener and the grep sentence kept, the ranking internals `TOOLS.md` already
records dropped) ran against it with nothing else changed: same hook, same
guidance block, same server instructions, the same 20 questions, Sonnet at
medium effort, three repetitions, judged blind. The search ran in 50 of 60
runs in both arms; paired, cost -$0.001 (-0.012 to +0.012), turns +0.25
(-0.47 to +0.98), judge +2.1 (-5.2 to +9.7), 22 wins and 26 losses. The
short text is the one served now, and the test that guards the description
caps it at 1,500 characters.

## What the harness measurements say

Leave the choice to the harness. Measured with Opus on 2026-09-09, 144 runs,
every run correct: no arm of any experiment separated on the answer, so what
moves is the work spent reaching it. Twelve questions over a 5.5M-token
corpus of papers, Silica reached for spontaneously, against the same harness
without the plugin: 3.9 turns instead of 5.0, 2.9 tool calls instead of 4.0,
$0.20 instead of $0.22 a task at a warm cache. The same answers for a
quarter fewer calls. The code questions in that set all named identifiers,
where the descriptions say grep wins and the model greps; what a question
that names none does with a code index on is the section above.

Put the pair in front of the model instead: `silica-core mcp` marks
`silica_search` and `silica_read` `anthropic/alwaysLoad`, so a client that
defers MCP tools behind its own tool search keeps those two in the list and
the other three ride behind them. On the same twelve document tasks the model
reached for a deferred search once, and a resident one twelve times. The
marker is declared, never inferred, and it has to reach the wire as `_meta`:
a wrapper that rebuilds the tool list carries it over itself.

**What `code_pack` adds to grep**, measured 2026-09-10 with Haiku 4.5, the
same runner (`scripts/baseline.py`), the four code tasks on this repository
and the eight on competitors' checkouts (168 to 4,386 files), three
repetitions, 72 runs, no timeout. The "before" arm is grep and file reads
with the plugin disabled. The "after" arm keeps grep and makes
`silica_code_pack` the only reader: `Read`, `cat`, `sed`, `head`, `tail`,
subagents and the other Silica tools are refused, and the prompt orders the
two steps, locate with grep, read with the pack. It measures what the
structure the code graph keeps is worth once grep has found the symbol, not
whether a model picks it.

| | grep + read | grep → `code_pack` |
|---|---|---|
| this repository, C1–C4, correct | 11 of 12 | 12 of 12 |
| cost at a warm cache | $0.048 | $0.057 |
| turns · tool calls · seconds | 5.0 · 4.0 · 19 | 6.2 · 5.2 · 24 |
| competitors' repositories, H1–H8, correct | 18 of 24 | 18 of 24 |
| cost at a warm cache | $0.037 | $0.037 |
| turns · tool calls · seconds | 4.9 · 3.9 · 19 | 6.3 · 5.3 · 23 |

No task separated the arms on the answer. Where the answer is one symbol's
body in a file not worth reading whole the pack halves the cost: H5, two
constants in two files, $0.067 to $0.034; H8, a twelve-line label function,
$0.054 to $0.033. Where grep output already was the answer the extra call
shows up as cost instead: C2, call sites as `path:line`, $0.012 to $0.027.

**The same four tasks with Sonnet**, the ones Haiku failed (C1, H3, H4, H6),
`claude-sonnet-5`, both arms, three repetitions, 24 runs. Correct by the
rubric: 10 of 12 with grep and reads, 11 of 12 with the pack; cost at a warm
cache $0.140 and $0.146; turns 6.6 and 8.1, seconds 23 and 35. Sonnet entered
every repository and called the pack in all twelve runs of its arm. On C1 the
pack is a third cheaper with Sonnet ($0.200 to $0.134, 6.0 turns against
7.3), where the stronger model finds the symbol inside the pack that the grep
arm hunts across files. No separation on correctness with either model.

## Documents and statutes, December 2026

Measured from 2026-12-12 to 2026-12-14 on Italian legal text. The benches are
kept outside this repository, so nothing in this section can be rerun from it,
and the rows are not published. The texts are public:

| Text | Licence | Used for |
|---|---|---|
| Italian insolvency code, 394 articles, exported from Normattiva | an official act | 150 questions in a layperson's words |
| ITACaseHold, rulings of Italian administrative courts, as excerpts | Apache-2.0 | 200 questions |
| MuPLeR-retrieval, Italian: passages of EU acts | EUPL-1.2 | 200 questions |
| MultiEURLEX, Italian: whole EU acts | CC BY 4.0 | filler, to grow the folder |
| A case file of 51 documents, with scanned pages | invented for the test | 114 questions |

How to read every number below:

- A rule was written before each run. "Shown" means the 95% interval of the
  paired difference is above zero. Not shown does not mean equal.
- Only the expected document counts as right. Another may answer as well, and
  that was counted once, on the statute.
- A model wrote the questions on the statute and the case file.
- The model in the loop is Claude Haiku 5.5. Nothing here was measured with
  another one.
- The embedder is EmbeddingGemma 2 and the reranker `bge-reranker-v2-m3`, served
  by PyTorch in these runs. The llama.cpp build that `models install` downloads
  was then shown to give the same MRR within 0.01, below.

### Retrieval on the statute

No model in the loop: 150 paraphrases against 394 articles.

| Search | Article first | In the first 20 | MRR@20, 95% interval |
|---|---:|---:|---:|
| words alone | 0.087 | 0.387 | 0.148, 0.10 to 0.20 |
| words and Gemma 2 | 0.180 | 0.593 | 0.261, 0.20 to 0.32 |
| words, Gemma 2 and the reranker | 0.287 | 0.593 | 0.376, 0.31 to 0.44 |

Vectors over words: +0.113, +0.067 to +0.159. Vectors over words with the
reranker on both: +0.098, +0.046 to +0.154. The reranker on top of the vectors
takes MRR from 0.261 to 0.376, and the run recorded no interval for that
difference.

What the agent does to the question matters more than either. On the same
articles, both models score 0.275 on the question as the person wrote it and
0.538 on the first search Haiku writes from it.

### Answers on the statute and the case file

295 questions: 150 paraphrases, 114 on the case file in two variants, 11 that
name the wrong article on purpose and 20 with no answer in the folder. Two
rounds, the last set one: 570 answers a configuration, 2,280 rows, 3 of them
malformed. Right answers:

| Set | grep and reads | words alone, 0.14.1 | both models | both, and grep |
|---|---:|---:|---:|---:|
| paraphrases, of 300 | 222 | 231 | 245 | 250 |
| case file, of 228 | 214 | 219 | 217 | 219 |
| wrong article named, of 22 | 21 | 19 | 20 | 19 |
| no answer, of 20 | 20 | 20 | 20 | 20 |
| all, of 570 | 477 | 489 | 502 | 508 |
| strict paraphrases, apart, of 300 | 193 | 192 | 209 | 211 |

The strict paraphrases avoid the 12 most distinctive words of their article, so
they favour vectors by construction.

- **Both models over words alone:** +0.022 a question, +0.001 to +0.043. Shown.
- **Both models over grep and reads:** +0.042, +0.014 to +0.071, which passes
  the rule written first. A check made afterwards does not hold it up. 260
  other articles cited in failed paraphrase rows were judged by two blind
  readers, and 53 of them, on 38 questions, answer as well as the expected one.
  With those accepted the paraphrases read 273 of 300 for grep, 265 for words
  and 277 for both models, and both over grep is +0.009, -0.013 to +0.030. The
  check's rule was written after the run's numbers were seen, so it is a
  correction and not a second result. What stays shown against grep is 1.3
  fewer tool calls a question, for about 4,500 more tokens read.
- **Words alone over grep and reads:** +0.020, -0.008 to +0.049. Not shown.
- **Grep added to both models:** +0.010, -0.011 to +0.032. Not shown.
- **Which model carries the gain:** on the paraphrases, Gemma 2 over words is
  +0.043, +0.009 to +0.077, and the reranker on top of it +0.008, -0.019 to
  +0.036. The reranker over words, with no vectors, is +0.037, +0.004 to
  +0.069, all of it on the strict paraphrases. Right of 600: words 423,
  reranker 445, vectors 449, both 454. The three cannot be told apart on 445
  documents, and a difference up to about 0.03 may be there.
- **Rank against answers:** without a model in the loop the reranker takes
  the vectors' MRR from 0.261 to 0.376. In the answers it adds +0.008, so a better rank
  did not become a better answer here.
- **Questions with no answer:** every configuration says there is none, 20
  times of 20.

Limits. The first stage was thrown away for a defect of the scorer and the run
restarted from zero. Of 22 paraphrases read by hand, 4 had an expected article
that was too narrow, so every configuration's paraphrase score is below the
truth. The grep arm read text that was already extracted and read by OCR, which
a folder of PDFs would not give it.

### The folder as it grows

400 questions, right document in the first 10, no model in the loop.

| Passages | Words alone | With Gemma 2 | Difference, 95% interval | Index, words | Index, Gemma 2 |
|---:|---:|---:|---:|---:|---:|
| 25,001 | 0.895 | 0.970 | +0.075, +0.048 to +0.102 | 13 s | 929 s |
| 100,019 | 0.840 | 0.943 | +0.102, +0.070 to +0.135 | 63 s | 67.5 min |
| 385,972 | 0.795 | 0.905 | +0.110, +0.077 to +0.145 | 334 s | 4 h 5 min |

The index times with Gemma 2 are on a PyTorch server, on one NVIDIA laptop
card. At 100,019 passages the index is 173 MiB against 84, and a search takes
0.75 s against 0.57 at the median. That first run is an upper bound, because
the embedder was serving other work; the rounds below are faster.

That vectors hold up better than words as the folder grows is not shown. From
100,019 to 385,972 passages words lose 0.045 and vectors 0.038: +0.007, -0.018
to +0.033.

### Six configurations at 100,019 passages

The whole question is the query, MRR@20, 400 questions.

| Configuration | MRR@20 | Median search |
|---|---:|---:|
| words | 0.754 | 327 ms |
| words, reranker | 0.792 | |
| static model | 0.536 | 576 ms |
| static model, reranker | 0.776 | |
| Gemma 2 | 0.825 | 628 ms |
| Gemma 2, reranker | 0.870 | 906 ms |

- The reranker over Gemma 2: +0.045, +0.018 to +0.072, all of it on EU acts.
- Gemma 2 and the reranker over the static model and the reranker: +0.094,
  +0.064 to +0.126. On 445 documents the two tied.
- The static model against words: -0.218, -0.257 to -0.179. It is
  `potion-retrieval-32M`, the model the plugin ran on every folder until this
  measure, and now runs on code alone.

### Answers at 100,019 passages

400 questions asked twice, 3,200 rows, all answered. No configuration could
narrow a search to a subfolder. Right of 800:

| words | words, static model | static model, reranker | Gemma 2, reranker |
|---:|---:|---:|---:|
| 664 | 657 | 671 | 681 |

- **Gemma 2 and the reranker over the static model:** +0.030 a question, +0.009
  to +0.051. Shown, all of it on EU acts (+0.050). On rulings +0.010, not shown.
- **The static model against words:** -0.009, -0.030 to +0.013. Not shown. Its
  loss in retrieval does not reach the answers when Haiku writes the searches.
- **Neither model alone:** the reranker over the static model +0.018, -0.001 to
  +0.037. Gemma 2 under the reranker +0.013, -0.006 to +0.031.
- **The rulings cannot show a better search.** Haiku opens the right ruling in
  372 to 374 of 400 rows in every configuration, and 284 of the 396 wrong rows
  had it open and said "not found", because the dataset's texts are excerpts.

### Scanned pages

24 PDFs with 58 scanned pages, 40 questions asked twice.

| | Right of 80 | Wrong answers given as found |
|---|---:|---:|
| 0.14.1, which read none of the 24 files | 14 | 12 |
| grep and reads, no OCR | 12 | |
| the fix that 0.15.0 carries | 75 | 4 |

The fix over 0.14.1: +0.762 an answer, +0.575 to +0.925. Without a model in the
loop, on 57 questions, every needed page is in the first 10 for 0.684 with the
scans read by OCR and for 0.649 on the full text, so OCR loses nothing that can
be measured on clean scans. The scans are clean, and the comparison says a
folder of scans went from unreadable to readable, not how the import compares
with another.

### Under Claude Code

2026-12-12, Claude Haiku 5.5, plugin 0.14.1, 40 questions asked twice on a
repository with its design records, 5,577 files, 35 of the questions scored.
Three arms, 80 rows each, none stopped.

| | Claude Code | plugin, words only | plugin |
|---|---:|---:|---:|
| Every expected decision named, of 70 | 61 | 58 | 60 |
| Right date, of 46 | 40 | 37 | 36 |
| Decisions invented | 0 | 0 | 0 |
| Tool calls a question | 5.99 | | 3.95 |
| USD for the 80 rows | 0.495 | | 0.361 |

- Plugin against Claude Code, decisions: -0.014, -0.099 to +0.071. Not shown
  either way.
- Tool calls: -2.04, -2.61 to -1.46. Spend a question: -0.0017 USD, -0.0024 to
  -0.0010. Both shown.
- Plugin against plugin with words only: +0.029, -0.051 to +0.108, at the same
  cost. The static model showed no value here.
- The dates, 40 against 36, are worth a look and are not shown.

An earlier run on the same corpus, 2026-11-16, plugin 0.13.0, one pass, went
the other way on decisions: 27 of 35 against 33 for Claude Code alone, for 0.205 USD against
0.294. In that run both arms were also handed an instruction file of ours that
tells the agent to search before it greps, so it is not a clean comparison.
The December arms were not audited for the same leak.

### The model server

The official Vulkan build of llama.cpp against what ran in the measures above,
on 300 questions. The rule: equal if the paired MRR@20 difference stays within
0.01.

| | llama.cpp, Vulkan | Other | Difference, 95% interval |
|---|---:|---:|---:|
| Gemma 2 vectors | 0.466 | 0.465, PyTorch | +0.001, -0.001 to +0.002 |
| reranker | 0.508 | 0.510, llama.cpp CUDA | -0.001, -0.005 to +0.002 |

Equal by the rule. The order of the 20 hits changes in most searches, and the
first hit in 10 and 13 of 900.

Speed of the embedder alone, 394 articles cut at 6,000 characters, batches of
8: PyTorch 29.2 texts a second, llama.cpp Vulkan 56.5, llama.cpp CUDA 70.5. A
whole index of 24,989 sections, in a separate run: 349 s on llama.cpp and
835 s on PyTorch, MRR 0.8718 and 0.8719. The first ten hits were the same in
294 of 400 questions, against 370 for PyTorch run twice, so the order of the
hits differs while the MRR does not.

The first search of a session that nobody watches: with the vectors already on
disk it has them 9 times of 9 with the wait of up to 3 s, and 2 of 9 without.

### Changes that were tried and left out

Filtered first without a model, on the first search Haiku wrote for each
question, MRR@20, against both models. Differences with their 95% interval.

| Change | Statute | EU acts, 25,001 passages | |
|---|---:|---:|---|
| No keyword groups, the query alone | +0.011, -0.006 to +0.029 | +0.018, -0.005 to +0.043 | no harm seen, no gain shown |
| A statute-like sentence written by Haiku, in place of the query | +0.022, -0.016 to +0.060 | -0.032, -0.065 to +0.000 | not passed |
| The same sentence, added to the query | -0.013, -0.035 to +0.009 | -0.053, -0.083 to -0.024 | worse on EU acts |
| The chain of titles above each article, in words and vectors | +0.008, -0.000 to +0.017 | | not passed |
| Three questions written by Haiku for each section, added to the words | | +0.010, -0.003 to +0.025 | not shown over both models |
| The vectors given as many votes as the word groups | +0.036, +0.012 to +0.059 | | helps here, hurts on code: off |

One went on to a paid run. Twenty shorter hits in place of eight, 300
paraphrases, four rounds: 930 of 1,200 right against 915, +0.013, -0.011 to
+0.037. Not shown. Answers whose citations are all real go down, -0.018, -0.032
to -0.006, and a row costs 26% more.

On EU acts and by words alone, with no model installed, the three added
questions do gain: +0.046, +0.022 to +0.074, on the whole question, and +0.021,
+0.001 to +0.041, on Haiku's first search. They are not built.

### Defects the measuring found

All fixed in 0.15.0.

- From 0.10.2 to 0.14.1 a PDF's pages shifted after its first read. On a
  90-page article 22 pages opened on another page's text, on 107 pages 10, on
  34 pages 3.
- A scanned page inside a text PDF was dropped without a word.
- `silica-core import` wrote no page marks, so a page could not be cited after
  an import.
- The plugin replaced a configured embedder with its static model and kept the
  other model's prefixes, so each query went out with a prefix written for
  another model. Its weight was not measured.
- The first search of a session nobody watches was by words alone, because the
  server needs about 3 s for its vectors and the question arrives at 0.5 s.

One is by design and stays: with N keyword groups in a search, the vectors are
one vote among N+2. Giving them more helps on statutes and hurts on code.
