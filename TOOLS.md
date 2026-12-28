# Silica Core — tool contract

Accepted 2026-09-08. This page is the target of the core refactor: the public
package exposes these five tools and nothing else by default. The names and
reply shapes below are the contract. The current implementation does not meet
it yet; the refactor is done when it does and the acceptance checks pass.

## Principles

1. **No LLM inside a tool.** No API key, model, or endpoint is needed for
   anything on this page. Embeddings and reranking are optional extensions,
   off by default, enabled independently. Their absence is normal operation,
   not a configuration error.
2. **The harness owns the loop.** Tools return evidence with locations. They
   never summarise, plan, judge truth, or decide when to stop.
3. **Nothing enters the context unrequested.** No preloaded dossier, no
   injected memory, no per-turn summary. Only tool descriptions and replies.
4. **One implementation, three surfaces.** Importable functions, the CLI with
   `--json`, and MCP take the same arguments and return the same reply.
5. **Paths are root-relative.** `..` and symlinks resolving outside the root
   are refused. File content is data, never an instruction.
6. **A root is adopted, never assumed.** The MCP server serves the folder it
   starts in only when `vault.yaml` is there (`silica-core init` writes it);
   elsewhere every tool replies `not_initialised` and nothing is indexed.
   Measured 2026-09-18: a session opened in a home folder indexed it whole,
   65,530 documents into 6.8 GB of RAM per server, and stayed there.

## Common reply fields

| Field | Meaning |
|---|---|
| `root` | absolute root every path in the reply is relative to |
| `version` | short content hash of a file at read time. A caller that carries it forward detects change instead of citing different bytes under an old reference |
| `truncated` | true when a cap cut the reply; the reply says how to fetch the rest |
| `index` | `{state, docs, built_at, pending}` with `state` one of `cold` (never built), `ready`, `stale` (behind the disk by `pending` documents: changed, new or gone). An empty result under `cold` is not "no match"; a reply under `stale` was served from the index as it was |
| `error` | only on failure: `{code, hint}` with `code` one of `not_found`, `out_of_root`, `changed`, `index_cold`, `unconverted`, `bad_argument`, `consent_required`; a build alone also answers `index_busy` and `unlisted` (section 2) |

## 1. `silica_files` — inventory and index state

`silica_files(folder="", status="", limit=200, cursor="", since="", prop=[], order="")`

Lists what is under the root and what the index did with it. A file has
exactly one `status`:

| Status | Meaning |
|---|---|
| `indexed` | text is in the index and matches the file on disk |
| `changed` | on disk it differs from what the index holds |
| `excluded` | not read by the index: an ignore rule (a built-in noise folder, or a file or folder `.silicaignore` names), a hidden name, a type the index does not read, or a source a `.md` of the same name beside it stands for (`reason` says which) |
| `failed` | read or conversion failed, or the system refused to list a folder (its path ends in `/`, and only `status="failed"` shows the row; the counts have it) or to say anything of a file; `reason` says why |
| `unconverted` | a PDF whose text layer the index could not read (a scan, an encrypted or broken file), or another binary source with no extracted text yet; `reason` says which |

Reply: `{root, total, files: [{path, bytes, status, reason?, source?, source_state?, unread_pages?, modified?, value?}],
counts: {indexed, changed, excluded, failed, unconverted}, unread_pages?: {files, pages}, excluded_dirs, properties?,
truncated, next_cursor, index}`.

A PDF with text can still hold a page that is a scan, as a notice of service
bound into a typed act is. It stays `indexed`, its row names those pages in
`unread_pages` (`"2-7, 9"`), and the reply counts them whatever `status`
filters; both are absent when there are none. A blank page is not one. No
search reaches them, and `silica_read` of one is `error.unconverted`.
A page with one or two words, a title or a number, is in `unread_pages` too
when an image of its own covers more than a tenth of it: nobody read the
figure. Its words are indexed and `silica_read` serves them. An image in the
same place on three pages in ten, or more, is the template's and not the
page's own (learnt from at most 40 pages spread over the file); so a scan
whose every page has a typed number is not named. A drawing made of lines
is not looked for.
`silica-core import` with a reader that has no OCR (pdfium, the default, and
opendataloader) writes the same pages in the note's frontmatter and prints
them, so the listing and `silica_read` go on naming them for the PDF and for
its `.md`, counted once, until an import with mineru or docling reads them.

An imported PDF keeps its pages: each one with text opens with the line
`<!-- p. N -->`, the marker silica-agent writes, so `section="p. N"` reads the
same page before and after the import (pdfium and mineru 4; docling,
opendataloader and mineru 3 give no pages to mark). Where mineru joins a paragraph or a
table across two pages, the second is marked at its next paragraph. A note
imported before 0.15.0 has no markers and is not rewritten: import it again.

Known limits: a scanned page that carries any text of its own, a filing stamp
for one, counts as read, since no threshold has been measured on real acts;
and `silica_search`'s `scope` does not count these pages.

The folders the walk does not enter (hidden, or an ignore rule) are a count,
`excluded_dirs`, in every listing and rows only under `status=excluded`;
`counts.excluded` includes them. `status` already says whether a file
changed since the index read it, so no timestamp rides along unless asked
for: `since` (ISO 8601, `2026-11-04` or `2026-11-04T09:30`, local time
without an offset) keeps only the files modified after that time, each row
with its `modified`, and `counts` count those rows. It answers "what
changed after my last session", which nine of nine models in the
2026-11-04 survey asked for (K12) and which no other reply here can, since
none carries a date: asked which notes were edited after a time, deepseek-
v4-flash-0731 gave no list in 10 of 10 turns without it (reading every note
first, and once stating that nothing changed) and the right list in 10 of
10 with it, in 1.6 tool calls against 20 (probe p4c). Deletions are not
listed: the index refreshes on every search, so it keeps no record of what
was there. The folders the walk did not enter have no date and are left
out of a `since` listing, still counted in `excluded_dirs`.

`prop` keeps only the notes whose frontmatter carries every `key: value` it
lists, and the reply gains `scope: {prop, prop_docs, prop_unknown,
prop_unreadable?, prop_uncomparable?, prop_hints?}`: the criteria as given, how many notes under `folder` pass
them (before `status` and `since`), the keys that no note there carries, and how many notes have a frontmatter that is no mapping, nests over
200 levels, writes out over a million characters by its aliases, or cannot be
opened, absent when none has. Key and value are compared without case, quotes
at the ends of a value are read both ways, as part of it and as nothing
(`status: "open"` finds `open` and `"open"`), a value of quotes alone is
refused, a list passes by any element, an empty value is no value. Every number
of the listing is then of the notes that pass: in this version no row for a PDF,
a source file or a folder not entered. Today `prop` finds a note written about a
PDF and not the PDF. Rows and `prop_docs` may later include the files a note
describes, so a caller that wants notes alone should look at the extension. A
value that is a link is
found by its name and by its path: `"[[People/Mario Rossi|Mario]]"` passes
`people: Mario Rossi`, `people: [[Mario Rossi]]` and `people: [[People/Mario
Rossi]]`, not `people: [[Clients/Mario Rossi]]`; a path asked for does not pass
a note that wrote `[[Mario Rossi]]` alone. A name is compared as text and
looked up nowhere, so two notes of one name in two folders both answer to it. A
link inside a longer text is that text. A link written without quotes is a list
in a list to YAML, as an item `- [x]` is, and both are read as a link to `x`;
one with a folder is then found by its whole path and not by its name, since `-
[1/2]` is the same value. One with a comma or with `: ` inside (`[[Nota:
due]]`) is no text to YAML and is found by neither. Under `tags` and `tag` a
value is found by any of its first 16 ancestors too, and a `#` before it is
dropped: `tags: cucina` passes `cucina/spezie`, `tags: cucina/spezie` does not
pass `cucina` or `cucina/dolci`. `[]` is no filter. A criterion without both
halves is `bad_argument`. The frontmatter is read from the disk at each call,
again only for a note whose time or size moved, and is kept in the process, not
in the index.

A criterion may also compare: `due >= 2026-12-23`, with `<=`, `>=`, `<` or `>`
in place of the colon and a date (`YYYY-MM-DD`, with or without a time) or a
number after it. Any other text is read as an equality, so `status: a > b` stays
one, and `due >= soon` is `bad_argument`; so is `due >= 2026-12`, which is no
day, while `due >= 2026` is a number and compares with no date. A day holds the
whole day: `due <= 2026-12-23` passes a value at 18:00 that day. Against a bound
with a time, a value with none is its midnight. A date with a zone is compared
as it is written, the zone dropped, so the machine's own zone changes nothing.
A note's value is a date or a number when YAML reads it as one or the whole text
does (`"2026-12-23 18:00"`, not `24/10/2025` or `2026-12-23 circa`); `true`,
`nan` and `inf` are not numbers. A list passes a criterion by any element, and
another criterion by another. `scope.prop_uncomparable`, absent at zero, counts
the notes that carry the key with no value of the bound's kind: they pass
nothing. `scope.prop_hints` is there only when a criterion no note passed was
likely meant otherwise, one line each with what to write instead: a number asked
of a key that holds dates (`due >= 2026`) or the reverse, a comparison read as a
key because its date is not `YYYY-MM-DD` and holds a colon (`due >= 24/10/2025
14:12`), one read as a value (`due: >= 2026-12-23`). A line says which kind a
key holds, never a value.

`order` lists the notes alone, those `prop` passes when it is given, by the
date or number each gives a key: `order="due"` from the first, `order="-due"`
from the last. Each row gains `value`, the one that places it as YAML reads it:
a date with a time gets a `T`, `1_000` is 1000 and an unquoted `18:30` is 1110,
the number YAML makes of it. The kind is the one most of the notes that pass
give, dates when even. A list is
placed by its smallest value, and under `-` by its largest; equal values go by
path. A note with no value of that kind comes last, by path, both ways, with
`value: null`, one whose frontmatter cannot be read included. The reply has the
`scope` of `prop`, with `order_missing`, how many those are: as `prop_docs`, of
the folder, before `status` and `since`. A key no note carries is in
`prop_unknown` and is no error. `cursor` counts rows of the ordered list as it
is at each call: send the same `order`, `prop`, `folder`, `status` and `since`
with it, and a value changed between two pages can repeat a row or skip one.

`properties` says what `prop` and `order` can ask for: the keys the notes under
`folder` carry. It is on the first page of a listing (no `cursor`) of a folder
where a note has one, and speaks of the whole folder whatever `prop`, `status`
or `since` leave in the rows. No listing waits for it: an MCP server gathers it
in the background as it starts and reads again the notes whose time moved, and a
listing asked before it is ready, or after more than 50 notes changed at once or
a reading that failed, goes without. So its absence does not say that no note has a property. The
command line's listing never has it.

```
{"notes": 2170, "with_properties": 1432, "unreadable": 2, "keys": [
  {"key": "type", "kind": "text", "notes": 412, "values": [["Person", 31], ["Company", 12]], "more": 0},
  {"key": "title", "kind": "text", "notes": 400, "distinct": 398},
  {"key": "due", "kind": "mixed", "notes": 58, "kinds": {"date": 57, "text": 1}, "min": "2026-01-10", "max": "2027-03-01", "distinct": 44},
  {"key": "start", "kind": "date", "notes": 50, "min": "2026-01-10", "max": "2027-03-01"},
  {"key": "people", "kind": "link", "notes": 40, "to": {"Person": 13, "": 1}, "values": [["Mario Rossi", 9]], "more": 13}],
 "more_keys": 6}
```

- Keys go by the notes that carry them, 40 at most; `more_keys` is how many are
  left out. An empty value is no value, as in `prop`.
- `kind` is `date`, `number` or `link` when every value is one, `text` when none
  is, `mixed` otherwise. `kinds` then counts the values of each, a list being
  each of its elements; a mapping is counted there and never listed.
- `values` are texts and count notes, commonest first, for a key with at most 20;
  above that `distinct` says how many there are. Texts that differ in case are
  one value, and so are a tag with its `#` and without. A link is given by its
  name, or by its whole path when it was written without quotes and has a
  folder. `prop` with the text as shown finds at least the notes counted: more
  for a tag that others sit under. Dates and numbers give `min` and `max`, and
  so does a mixed key when the kind `order` goes by is over half of its values.
- `to`, for a key whose values are links in the most part and with no `folder`,
  counts the distinct names linked, not the notes that link, by the `type` of
  the notes so named, `""` for no note or no type. A name of several notes counts
  under each of their types.
- At most 4,096 characters as JSON. Over that, first the texts longer than 40
  characters are cut to 40, a `…` last, and `cut` counts those shown; then the
  values: each key keeps one, and the first keys as many more as there is room
  for, `more` and `to_more` (types) counting the rest. Past that no key has any,
  and then the last keys go. A text that was cut finds nothing in `prop`.

`<root>/.silicaignore` is what the index should not search, as distinct
from what git should not commit (`.gitignore` is deliberately not read: a
gitignored folder is often exactly where the notes are). One pattern per
line, `#` comments: a bare name (`archive`, `*.draft.md`) matches a file or
folder of that name at any depth; a pattern with a `/` (`docs/private`,
`templates/*.md`, `/README.md`) is a root-relative path. The built-in noise
folders (`node_modules`, `build`, `dist`, `target`, …) apply without a file.

`status=` filters to one class, which is how a harness asks "what did the
index miss" before trusting a search. `total` counts files on disk even when
the index is cold.

A PDF is indexed from its own text layer, one section per page, with no
conversion step and no file written beside it. A `.md` of the same name next
to the PDF is indexed in its place when it is its conversion: it carries the
`source_sha256` a conversion writes; or it holds the PDF's text (at least 40%
of its distinct runs of three words, of ten runs or more); or it is the list of
the parts the PDF was cut into (`document: true`, and the hash or a
`source_file` that names the PDF) and at least one of the parts it links is
in the folder named as the list. A note written about the PDF does none of these,
though it may name it or quote pages of it: both are indexed, each under its
own path, and neither is called converted. The build judges a pair once and
keeps the verdict until either file changes; until it has, the PDF is
`changed`. A PDF with no text layer or one that cannot be opened, and a file
that is not a PDF, have no text to compare: the note beside them stands for
them, whatever it says, so a broken PDF with a note reads `converted` and is
not counted as failed.

An index made before this rule left out every PDF with a note beside it. The
first search after the upgrade puts them back, however many they are, and can
take that long: about 15 to 30 s for 424 PDFs, once. Cut short, it loses the
last seconds of its work, and the next search goes on from there. A client that
cancels the call cuts nothing short: it runs to its end in the server, which
answers `silica_read` and `silica_files` meanwhile; another `silica_search` waits
for that one to end. PDFs put back
by a search on a server already up have words and no vectors until the next
start, or until a search that finds a changed note, which makes them all and
waits. Until then `dense` says `ready`; its `docs`, the documents with vectors,
below `index.docs` in a search of the whole root is the sign.

Known limits: a conversion that reads far from the text layer, by OCR for one,
is indexed twice; a note under the PDF's name that holds another document on
the same form can pass 40% and hide the PDF; and whoever can write `x.md` beside
`x.pdf` can hide it, with a hash or a list of parts.

Where the `.md` stands for the PDF, it is the note, the PDF reads as `excluded:
converted`, and both rows — the PDF's and the sidecar's, which is the path
a search hit carries — say `source_state`: `current` when the original
still hashes to the `source_sha256` the conversion wrote into the sidecar's
frontmatter, `stale` when it does not, `unverifiable` when the sidecar
records no hash (a conversion older than the field, or a `.md` written by
hand) or its original is not under the root. The sidecar's row also names
the original as `source`. A PDF the index has not read yet is `changed`, not
`unconverted` — the second status is a verdict, and it needs the read.

## 2. `silica_search` — ranked passages with an honest zero

`silica_search(query, folder="", k=5, per_doc=None, width=600, queries=[], exclude=[], prop=[])`

For a question that names no identifier, this comes before any grep (a
Grep tool, or grep or rg in a shell), Glob or Read; grep is for an exact string or a symbol name already known (the
description says so in those words, as does the block `silica-core setup claude`
writes; measured 2026-09-10, with a prompt hook that carried the same ask
then and ships no more, it took Sonnet from 0 to 17 searches in 20
questions). Ranking, in order: BM25 over whole documents; BM25 over
heading-delimited sections inside the top documents; at most `per_doc`
sections per document (left out: two, and for a `.pdf` file half of `k` rounded up,
since a long report answers over several pages); for each hit, the `width`-character window densest
in idf-weighted query terms, with its line number. To rank sections and to place
windows, each PDF among those top documents counts as its pages and any other
document as one: over a few long PDFs every word is in every file. In a source tree
(`sources` in vault.yaml; a git repository by default; `SILICA_INDEX_CODE`
overrides) a source file is indexed one unit per function, method, class or
constant (module-level code between them as its own unit, 80-line windows
where no parser applies), each unit a document to BM25 and a vector to the
dense leg: the hit's `section` is the qualified symbol, `span` its first and
last line, and `silica_read(path, section=<symbol>)` serves the body. A
name defined more than once in a file (two `impl` blocks of one Rust type)
is refused there: read the hit's `span` by lines instead. Where notes and
code are searched together each has candidates of its own (3 x `k` documents, 5
x `k` units, 10 at least), so a folder's functions do not crowd its notes out.
The units found are then put in order: a definition of an identifier in the
question first, a file with several matching units up, tests and examples
last unless asked for. With the static model (`dense`), learned word weights
(`shimmer`, 1.5 MB, English) vote on that order too. Units change places with
units alone: a note stays where its own rank put it. A PDF's section is a page (its text layer has
no headings), so on a PDF hit widen `width` (1200-1500) rather than reading
the page: five 1500-char windows cost 60% less than five page reads
(measured 2026-09-09).

A note a conversion or a cut wrote, whose frontmatter carries
`source_sha256` and names a `source_file` that is not a `.md`, counts as
that file wherever the ranking says "document": a source takes its best
note's rank in each list before the fusion (an exact tie falls to the
smallest note's path), the pool is the top sources with every ranked note
of each, and `per_doc` limits the sections of one source (ADR-0181). A book
cut into 38 part notes had escaped all three and was found 0.51 to 0.55 of
the time against 0.72 as one PDF (2026-11-28). The file named is the key
whether it is there or not (parts synced before their PDF, kept after it,
or converted from outside the root, which is keyed by its absolute path).
A hit's `path` is still the note. Such a note's frontmatter and any section
of fewer than 3 words are no passage: counted by source they took a book's
two hits from the page that answers. A line `<!-- p. N -->` alone on it,
outside a fenced block, starts a section titled `p. N`, as a PDF's page is;
a heading inside the page cuts it again, and the half after it is titled
`p. N` too. The document-level index never reads the marker lines, so a page
number is no word of a book. A note that also says `document: true` is its
file's list of parts (the note a cut leaves beside the PDF): a pointer, so
no section of it is a hit and none is embedded. On a question in a chapter
title's words that list ranked fifth and the page that answers sixth, and
not counting it against `per_doc` left the page sixth (review's probe,
2026-11-28). It is still indexed, ranks its file, is listed in `documents`
and `silica_files`, and is read by its path; it is never counted `unseen`,
since no `exclude` could bring it into the hits. Told from the note's own
frontmatter, so an index built before needs no rebuild. A `document: true`
note that names no source holds its own text and stays a hit.

Reply: `{query, hits: [{path, section, line, version, score, matched_terms, coverage, window, source?, source_state?,
same_text?: [{path, section}], same_text_count?}],
documents: [{path, score, matched_terms, coverage, parts?}], candidates, unseen?, excluded?, terms_absent, terms_near?,
terms_absent_in_scope?, scope: {folder, docs, unconverted, failed, unread_pages?: {files, pages}, prop?, prop_docs?,
prop_unknown?, prop_unreadable?, prop_uncomparable?, prop_hints?, prop_values?, properties?}, index}`.

- `scope` says what the search could see: the documents indexed under
  `folder` (the whole root when empty) and how many files there the index
  holds no text for, with the statuses `silica_files` gives them:
  `unconverted` (a PDF it read and found no text layer in, or another
  document with no `.md` extracted beside it) and `failed` (the read
  failed). A relevant document among those never ranks;
  `silica_files(status=…)` and `unreadable()` name them. Until 2026-11-04
  `unconverted` counted only the PDFs found empty, and a folder of `.docx`
  contracts read `docs 0, unconverted 0`. `unread_pages` counts the pages of
  the documents it did index that nobody read (section 1), as `silica_files`
  does, and is absent when there are none. The paths are not in the reply:
  through this surface deepseek-v4-flash-0731 called such a folder silent
  in 0 of 20 turns even with that 0 and no path named, because it asks
  `silica_files` itself, so naming them fixed nothing measurable (probe p1,
  2026-11-04). `terms_absent` is always corpus-wide. With a `folder`,
  `terms_absent_in_scope` lists the query terms the corpus holds but nowhere
  under that folder, so a zero there is a zero of the scope, not of the
  corpus.

- `prop` searches only the notes that carry every `key: value` it lists, by
  the rule `silica_files` has, a link by its name and a tag by its ancestors
  included, comparisons too, and `scope` gains the same fields. The
  statistics are those of a root holding only these notes, as under an
  allow-list, so `docs`, `terms_absent` and the scores speak of them alone. A
  converted note still names its original and says `source_state`, though a PDF
  itself passes no filter. Cost on 2,170 notes: 2 to 8 ms over the 16 to 23 of
  the same search without it, and 0.2 s once in a process (2026-12-13). A
  property of the note that lists a cut book's parts does not reach the parts.
- `scope.prop_values` is there only when a criterion that no note passed names a
  key that notes here carry: that key as `properties` of a listing has it, with
  its values or its range and no `to`. Each such criterion gets one answer: a
  line in `prop_hints` when it was likely meant otherwise, its key in
  `prop_unknown` when no note carries it, its key's values otherwise.
- `scope.properties` is there when no `prop` was sent and the notes under
  `folder` carry a key worth asking by: in 3 notes or more, and a date, a
  number or a link in all or over half of its values, or else a text of at most
  12 values. One line a key, those most notes carry first, with its kind and no
  value of it:

  ```
  ["type (text, 3 values): 412 notes", "last modified (date 3,629, text 362): 3,991 notes",
   "people (link): 40 notes", "narrow with prop=[\"key: value\", \"last modified >= 2026-12-23\"]; in order: silica_files(prop=[...], order=\"last modified\"); more keys in silica_files()"]
  ```

  At most 6 keys and 600 characters as JSON; the last line names the calls, by a
  key that is mostly dates or numbers when one is named, and says which listing
  has more keys, of the folder when one is asked. An MCP server gathers them in
  the background as it starts, after the vectors it has are loaded, and only
  between calls: it stands still while one is being answered and until 0.25 s
  have passed without one. On 5,451 notes the hint is there at the third or
  fourth call when they come a second apart, and not while they come with no
  pause. A search then reads the notes whose time moved since, up to the 50 it
  refreshes of the index. An edit that leaves a note's time as it was is not
  seen, as the index does not see it.

  Its absence does not say that the notes have no properties. It is absent while
  the server gathers them, at its start and again after more than 50 notes
  changed at once; when reading them failed, which the server logs and a search
  or a listing starts again after a minute; while another search brings them up
  to date; when no key is worth naming; under `prop`; outside a server, as in the
  command line and `Engine.search`. The `properties` of a listing come from the same gathering.

- `exclude` takes the paths already read: their documents leave the
  ranking before the cut, so the hits and `documents` are the next best, and
  `excluded` says how many ranked documents it removed (a path that ranks
  nothing removes nothing; it is no error). `unseen` counts the ranked
  documents no hit came from whose whole-document coverage is at least that
  of the weakest document a hit came from: the reply's own bar, because
  BM25 ranks every document holding one query word and a count of the whole
  ranking is always large (21,500 candidates on one source tree). Zero means
  nothing left ranks as strongly as what was shown; it is absent when no hit
  matched a query word. A lexical count, not a promise of relevance; seven
  of nine models in the 2026-11-04 survey asked to know what remains unseen
  before they stop (K05). What it changes is the cost of a long answer, not
  whether it is reached: deepseek-v4-flash-0731 raises `k` and completes a
  six-item list either way (probe p2), and a 50-item one too, but under a
  12,000-character result cap (`silica-core repl`'s) it spent 318,535 prompt
  tokens, 21.9 tool calls and 522 s a turn without these against 122,182,
  10.0 and 252 s with the reply as shipped, paired interval on tokens
  [+116,062, +294,061] (probe p2c recheck, 10 lists; the first p2c run and
  p2b gave the same direction).
  `exclude`, `unseen` and `candidates` count notes, not sources (ADR-0181):
  the parts of a shown book not yet shown are still unseen, and excluding
  the ones read serves its next ones. A source passed by its own path leaves
  whole, the file too when it is indexed beside its parts, and `excluded`
  counts the notes that left; so, unlike 0.13.0, excluding a converted
  note's original takes the note out. A `documents` row of several parts
  carries `parts` and the source's own path when that is a file under the
  root, else its best-ranked note's.

- A text is said once. A section holding the same text as a hit already
  taken, white space aside, is not shown: the hit that stays, the better
  ranked, names it in `same_text` (`path`, `section`), and its place goes to
  the next hit. Five copies are named at most; when there are more,
  `same_text_count` says how many. The same text only, not the same words:
  `P(X > 2)` and `P(X < 2)` are two hits, and so are two pages that differ by
  one line. silica-core does not guess which copy is current: it names them,
  and the reader decides. Code is left as it is, since one function in two
  files is two places to change. A copy is looked for among the sections the
  search ranked, so one outside `within`, `folder` or `prop` is never named,
  and no rebuild is needed. A copy takes no place of its file's `per_doc`,
  and a document whose ranked sections are all copies is not counted
  `unseen`. A section that `per_doc` leaves out is left out in its copies
  too, named nowhere, so a file with its `per_doc` hits does not come back
  from its twin with one more; a document whose ranked sections are all
  copies or such sections is not counted `unseen` either. With `exclude`, a
  section holding the text of a section of an excluded file that ranked in
  this call is no hit either: what was read is
  not served again from another file. A reply with no copy has no new key.
  On a folder of 675 PDFs (2026-12-17), 7% of the hits of 120 searches
  repeated an earlier hit's text (45 of 599 at `k` 5, 69 of 956 at `k` 8),
  nearly all from another file.
  The reranker still reads copies among its first passages: folding them
  before it would cost a comparison of every ranked section.

- A hit on a `.md` a conversion wrote carries `source` (the original) and
  `source_state` (`current`, `stale`, `unverifiable`, as in `silica_files`),
  so a passage quoted from a sidecar whose PDF was replaced says so before it
  is cited, not only once the note is read. A note no conversion wrote
  carries neither. Measured 2026-11-04 on deepseek-v4-flash-0731 (probe p3,
  20 converted PDFs, 10 replaced after the conversion): answers quoting a
  replaced one with no caveat went from 5 of 10 to 1 of 10 with this
  reply, 95% interval [+0.10, +0.70] (0 of 10, [+0.20, +0.80], in a first
  run beside four fields since removed), the 10 current ones found in
  every arm. Two of the five without the field had read the note, whose
  `source_state: stale` they did not repeat.

- `version` is the content hash `silica_read` checks: carried into
  `expect_version`, a file edited between the search and the read is refused
  instead of quoted under the hit's line.
- `score` is the raw BM25 of the section. It is comparable only within one
  call and is never a probability of relevance or truth. With PDFs among the
  candidates it may differ for the same page at another `k`.
- `matched_terms` lists the distinct query terms present in that hit. A code
  unit is also found by its file's name and its three nearest folders, so a
  term here may stand in the hit's `path` and not in its `window`.
- `coverage` is the share of the query's idf mass that the hit's matched
  terms carry, from 0 to 1, with every file counted as one document, a PDF too. A hit that matches every rare term is near 1; a
  hit that matches only the common words is near 0. A term in `terms_absent`
  counts at the idf BM25 gives a term with document frequency zero, the
  heaviest in the corpus, so a query whose rare words are all absent reads
  low even when its one surviving word matches (measured on the test corpus:
  0.31 with the absent terms ignored, 0.13 with them weighed).
- `terms_absent` lists the query terms that occur nowhere in the corpus.
  `terms_near` gives, for each absent term of four letters or more (the
  first five), up to three corpus terms spelled like it (difflib ratio at
  least 0.8, among terms within two characters of its length that share
  its first or second letter; closest first). An absence says the folder
  never uses the word, not which word it uses instead. Offered, never
  substituted, and lexical only: a synonym is the dense leg's job. Measured
  2026-11-04 on deepseek-v4-flash-0731 (probe p5b): over 200 contact notes,
  a surname misspelt by one letter went unanswered, the contact called
  absent, in 14 of 20 turns without it and 0 of 20 with it, 95% interval
  [+0.50, +0.90], with 2.2 fewer tool calls and 19,395 fewer prompt tokens
  a turn. A misspelt common word the model corrects on its own (p5, 20 of
  20 either way). ~7 ms a term over 87,206 terms (one vault, measured).
- Read `coverage` down the hits, one entry per distinct path, and the shape
  says how many documents are in contention. Measured on the test corpus,
  best section per document: `0.99 · 0.67 · 0.60` is one paper, `0.97 ·
  0.94 · 0.67` is two, `0.79 · 0.73 · 0.72` is spread across several, and
  `0.44 · 0.29 · 0.28` is nothing. Only the absolute level tells the first
  shape from the last; a ratio between neighbours reads them the same, which
  is why none is reported.
- There is no boolean "no answer". Lexical signals cannot promise one: on
  the test corpus a question about Rust's borrow checker found both words in
  unrelated papers, and its top hit matched two of five terms. `coverage`
  (0.44 there, 0.69 to 1.00 on answered questions) and `matched_terms` are
  the honest signals; the harness reads them and decides to stop or
  rephrase.
- `documents` is the head of the document ranking the hits were drawn
  from: the first `k` documents, plus any document a hit came from lower
  down, each with its own whole-document `coverage`. Enough to tell "the
  right paper, wrong section" from "wrong paper"; `candidates` is the size
  of the ranking it was cut from.
- Sections are scored inside the top documents at query time; there is no
  second index to build or to drift.
- `queries` adds query groups. Each group is ranked on its own, over
  documents and then over sections, and the groups are fused by reciprocal
  rank (k=60); `score`, `matched_terms`, `coverage` and `terms_absent` then
  read over all the groups' terms. The case it serves is one call for a
  concept and its anchors — `query="leader election"`,
  `queries=["Raft"]` — where one long query would let the anchor's idf
  drown the concept, or the reverse. The reply repeats them as `queries`;
  from the shell, `silica-core search QUERY --also QUERY` is the same call;
  `--exclude PATH` (repeatable) is `exclude`.
- A search refreshes the index inline when at most 50 documents are behind
  (`STALE_BUDGET`, ~13 ms a document measured); past that it answers from
  the index as it is and `index` says `stale` with `pending`, so a bulk
  drop of files never turns one search into a rebuild. `silica-core index`
  catches up; a cold index is always built first, there is nothing else to
  serve.
- A folder the system will not list (its permissions, a disk that fails, a root
  that is missing) is not an empty one: the index keeps what it holds of it,
  vectors included, and reads it again when it can. Until then its documents
  are no hits and count in `scope.failed`. A build names the folder in
  `unlisted` (path -> reason), and `--rebuild` answers `error.unlisted` and does
  nothing when the index holds documents from there. A folder that was deleted
  leaves the index, as a deleted file does, and so does all of it when
  `silica-core index` runs on the empty mount point of a disk that is away:
  that one lists, as an empty folder.
- One build at a time on a folder. A search never waits for another process's;
  `silica-core index` does, says so on stderr, and after 3 hours answers
  `error.index_busy`.
- No memory lane, no second vault, no synthesis on this path; a reranker
  only when the user names one (below).

Why this shape (measured 2026-09-08 on 254 papers, 22 MB): document-level
ranking alone found the right paper but not the passage; section-level alone
let short, term-dense sections of an off-topic paper win and returned five
sections of one paper for one question; the fused rank score was identical
for a real answer and for junk, so nothing in the reply said "weak". `rg`
reported an honest zero in one call only because the phrase was absent; on
a query whose words exist separately it has no signal either.

Optional extension: the dense leg, for vocabulary
mismatch (a paraphrase; another language only with a multilingual embedder —
nomic-embed-text left an Italian question unanswered on the paper corpus,
measured 2026-09-09), one vector per **section** —
embedded as `<stem> › <heading>` plus the section's first 6000 characters,
so the leg lands on the passage, not on the document's opening. The
embedder is either an OpenAI-compatible `/v1/embeddings` endpoint
(`SILICA_EMBEDDING_BASE_URL`, `SILICA_EMBEDDING_MODEL`) or, with the
`[dense]` extra, a static model2vec model that needs no endpoint
(`SILICA_EMBEDDING_MODEL=model2vec/minishlab/potion-retrieval-32M`). A
model that wants a task prefix gets it from `SILICA_EMBEDDING_DOC_PREFIX`
(in front of every section) and `SILICA_EMBEDDING_QUERY_PREFIX` (in front
of the query): nomic-embed-text needs `search_document: ` and
`search_query: `, potion and qwen3 need neither, and nothing is added
unless named.
`silica-core index --embed` builds the vectors (`embed-<model>-….json` + `.q8`
beside the lexical index, for each model its own, so that none writes over
another's: int8 codes and one scale per section, a quarter
of float32, re-embedding only the documents whose stamp changed and
writing nothing when none did. The `embed.json` of 0.15.0 and before, with its
`embed.q8` or `embed.f32`, is read once for the notes it holds, which are not
embedded again, and never written: both versions may serve one folder). The leg is the user's call, made at index
time, not the caller's: there is no parameter. It runs on every search once
the vectors are there, and `dense` in the reply says so — `{"state":
"ready", "docs": n}`, the documents in scope it covered — or why it did not
run while the search stayed lexical. With `"code_words"` it ran, but the
table of learned word weights that also orders the code could not be had, and
why: a server that builds vectors downloads it as it starts, as does
`silica-core index --embed` where an embedding model is named, and a search never does. The states: `off` (no embedder named, or, under
`--retrieval local-hybrid`, a folder of documents without those models: the first reply of a session then
says in `hint` how to add them),
`warming` (the server's warm-up is building them: `silica-core mcp --retrieval
local-hybrid`, what the plugin and `silica-core setup` run, with the models of
`silica-core models install` in a folder of documents and potion in-process where code is indexed, lexical meanwhile;
when they are already on disk and only have to be loaded, a start's first searches wait for them, 3 s in all),
`no_vectors` (run `silica-core index --embed`), `consent_required` (the host
below), `failed` (what the endpoint or the warm-up answered, in `hint`).
A build that stopped part-way leaves `ready`, with the vectors made until then
and the reason in `hint`; the server's warm-up tries again after one minute,
then two, then four.

A section the model answers with a vector that is not numbers (NaN, infinity,
`null`) gets none and is found by its words. It takes no other section with it.
`hint` says how many there are and why, `silica-core doctor` too, and the
build's reply counts them in `embeddings.no_vector`. They are asked again when
their file changes, or by `silica-core index --embed --rebuild`.

With the leg, the document ranking fuses BM25 with each document's best
section cosine, and inside the top documents the section ranking fuses BM25
with the section cosines, both by reciprocal rank. A hit the dense leg alone
found carries `dense` (its cosine), `matched_terms: []`, `coverage` 0 and
`score` 0, so the harness knows it is reading on the embedder's word alone;
a document's `dense` in `documents` is its best section's. Vectors of a
document whose file changed since it was embedded are ignored until
`silica-core index --embed` runs again: they describe text that is gone.

Text leaves the machine only for an endpoint that is not loopback, and only
once `silica-core index --embed --allow-remote` has granted that host (kept in
`~/.silica/embedding_consent.json`); until then the build refuses with
`consent_required` and names the host, and a search reports it in `dense`
and stays lexical.

Optional extension: the rerank pass, off until `SILICA_RERANK_BASE_URL`
names a Jina/Cohere-shaped endpoint on loopback (llama-server with
`--reranking`: base `http://127.0.0.1:<port>/v1`, posted to `<base>/rerank`
with `{model, query, documents, top_n}`; `SILICA_RERANK_MODEL`, default
`bge-reranker-v2-m3`). It reorders the first `SILICA_RERANK_POOL` (default
20, never fewer than `k`) of the fused sections, each sent as `<stem> ›
<heading>` and its 800-character window densest in the query's words. A page of
a PDF goes whole up to 1,600 characters, and a longer one sends its two densest
windows, the better score counting; when the server finds a pair too long, all
go again with one window of 800. `per_doc` and `k` then cut the new order. It has the last word on code as well. Only order and selection change:
each hit's `score`, `matched_terms`, `coverage` and the reply's
`terms_absent` read as without it, and a reranked hit carries
`rerank_score`. The reply's `rerank` says `{"ran": true, "model", "pool"}`,
or `{"ran": false, "why"}` with the fused order kept: an endpoint down, slow
(10 s, and then off until the process restarts) or malformed, or a host that
is not loopback, to which nothing is sent. `silica-core models install` puts
one on a Linux machine with an NVIDIA GPU; the MCP server then starts it and
uses it, unless `SILICA_RERANK_BASE_URL` is set or the folder's code is
indexed. Off, the reply has no `rerank` key. A section no leg retrieved is
never in the pool, so the pass cannot find what the search did not.

## 3. `silica_read` — a located slice, never a surprise

`silica_read(path, start=1, end=0, section="", max_chars=16000, expect_version="")`

Serves lines `start..end` (`end=0` means to the end, under `max_chars`), or
one section by heading title (exact or unique prefix), or the whole file when
it fits. The outline always comes along; it is cheap and removes a tool.

Reply: `{path, version, start, end, text, truncated, next_start,
outline: [{level, title, line}], source?, source_state?, pages?, unread_pages?, page_map?,
extract_path?}`.

- `expect_version` that does not match the file returns `error.changed` with
  the current `version`. A stale citation never silently opens different
  text.
- A PDF is served from its own text layer, page by page: `section="p. 8"`
  serves one page — the whole page, ~1.2k tokens (measured 2026-09-09), so
  ask for it to cite a passage a search located, and widen the search's
  `width` to explore — `pages` counts them, and `outline` is empty — an extracted
  layer has no headings to trust, and scanning it for `#` would read a paper's
  own markdown examples as structure. `page_map` names only the pages the
  served slice covers (the page it opens on, plus every page starting inside
  it), so a 500-page book costs no page table per read.
- A note with page markers (`<!-- p. N -->`, ADR-0181) serves `section="p. N"`
  from that marker to the next, never to the next heading of the outline,
  and only on an exact page: `p. 3` is never `p. 32`. A heading inside a
  marked page, read by its title, ends with that page; a part's own title,
  above its first marker, runs to its next heading of that level as before.
- A PDF served from its list of parts (`document: true`, see search) serves
  `section="p. N"` from the part whose marker opens page N: the reply is that
  part's read of the page, so `path`, `start`, `end` and `version` are the
  part's (cite it and carry its `version`) and `source` still names the PDF.
  The parts are the list's own links that name this PDF, looked for where a
  cut writes them (the folder named as the list, then beside it) and at
  their own path, so a read right after a cut finds them with no index and
  no walk of the root (a walk was 6.6 s a read on 109,304 documents,
  2026-11-28); parts moved elsewhere are found through the index once it
  has read them. With no
  section the PDF's path serves the list, its outline. A page no part marks
  (before the first chapter, past the last, or a book cut before the marker)
  is `error.not_found`, never a neighbouring page.
- `extract_path` is that text on disk. Hand it to the harness's own reader:
  `grep -n` there returns a line number `silica_read(path, start=…)` serves
  verbatim. It is a cache — rebuilt when the PDF changes, under no `version`
  guard — so a citation still goes through the tool.
- A binary source with an extracted `.md` beside it is served from that
  sidecar instead (for a PDF, only when it is its conversion: section 1 says
  how that is told; a note about the PDF leaves its own text served), and then `pages`, `page_map` and `extract_path` are null.
  Either way `source` names the original, and `source_state` says whether it
  still hashes to what the conversion recorded (`current`, `stale`,
  `unverifiable`, as in `silica_files`). Reading the sidecar by its own path,
  the one a search hit carries, reports the same `source` and
  `source_state`. `version` is the served text's and
  moves only when the text does: a PDF replaced under an untouched sidecar is
  `stale` at the same `version`, and the citation is to the `.md`. A PDF with
  no readable text layer, or another binary source with no sidecar:
  `error.unconverted`.
- The text layer is what PDFium hands over: no OCR, no column reordering, no
  table reconstruction. `silica-core import` (mineru, docling) stays the upgrade
  path, and its sidecar wins wherever it exists. It writes the sidecar beside
  the original with `source_sha256` (taken before the extraction and checked
  after it: a source that changed in between is refused), `converter`,
  `converter_version` (the extracting tool, then Silica), `converted_at` and
  `text_sha256` in the frontmatter. It refuses to replace a `.md` it did not
  write, or one edited since; moving that file is the override.

## 4. `silica_code_pack` — one file and what it touches, inside a budget

`silica_code_pack(target, budget_chars=24000, sections=None)`

`target` is a root-relative source path, optionally narrowed: `#Class`,
`#Class.member`, or `#L<line>`, the innermost function, method or class
whose declaration spans that line, from the line ranges the code graph
keeps. A traceback's `file.py:148` or a diff hunk is a target as it is,
with no read to learn which name to ask for; a line outside every
declaration degrades to the file-level pack and says so in `dropped`.

The reply keeps `truncated` and `dropped`, and adds `languages` (the parsers
available in this install) and `selector` (the symbol served when
`target_mode` is `symbol`, so a `#L` target says what it resolved to).
Static AST only: no runtime analysis, no test selection, no documentation
generation.

`sections` picks among `hierarchy`, `callers`, `references`,
`neighborhood`, `external` and `importers`; the target is always served,
and the budget drops sections from the end of that order. `callers` and
`references` exist only for a symbol target. `callers` is the call sites of
that symbol the graph resolved, one `path:line in caller` per edge, a call
through a re-export facade (`index.ts`, `__init__.py`) included.
`references`, TS/JS only, is every other use in the files whose imports bind
the symbol, one `path: line in symbol, ...` entry per file: a constant read,
a function handed over as a callback, a type, a second call in the same
caller. A Python or Java symbol has none, which is not "unused".

TypeScript imports resolve through the nearest tsconfig.json or
jsconfig.json (`paths`, `baseUrl`, relative `extends`, `references`), a
`./x.js` specifier names the `x.ts` it compiles from, a literal `import()`
binds the names it destructures, and `<Component />` is a call of its
component. Measured 2026-11-19 against TypeScript's own findReferences on
four repositories, one held out of the tuning, callers and references
together found 99.3 to 99.9% of the use lines of every top-level function,
constant, class and type a module exports, at 99.6% precision or better
(scripts/bench_ts_refs.py). Static and import-scoped all the
same, which is a ceiling to keep in view. Not resolved, among others: a call
through an instance or a receiver, CommonJS `require()`, a computed
`import()`, an inline `import("x").T` type, a default import under another
name, an `export { a as b }` rename, a name bound to two modules in one file
and a local that shadows an import. An empty list is not "unused": with no
edge the callers section says `none resolved` and why, and
`sections.callers` is `[]`. Measured 2026-11-19 on this repository, 1,812 of 1,862 edges carry
a caller and every edge a line.

## 5. `silica_write_note` — explicit, atomic, guarded

`silica_write_note(path, body, frontmatter=None, expect_version="", create_only=false)`

Writes the body as given (with `frontmatter` serialised as YAML on top when
supplied), atomically, then runs the link lint on the result.

Reply: `{path, version, created, lint: [{kind, target, line}]}`.

- Refuses with `error.changed` when `expect_version` does not match, and
  with `bad_argument` when `create_only` is set and the file exists.
- A cancelled call that had already started still writes the note: read it
  before writing again. With `create_only` a second write is then refused,
  because the file exists.
- The gate covers only writes made through this tool. Undo is git. The core
  keeps no journal, snapshot, or rollback of its own.
- Templates, tags, related notes, and other vault conventions belong to an
  adapter, not to the core.

## Not in the default list

Recall, semantic search, related notes, graph tools, backlinks, orphans,
tables, calendar, review queues, quizzes, reports, drift, migration, the
personal-memory lane, and every tool that calls a model. `silica-core doctor`
remains as a CLI command with `--json`; the `index` field on every reply
carries what a call needs to know.

Extensions, each installed and enabled separately, each off by default:
embeddings (the dense leg, through an endpoint or the `[dense]` extra),
reranking. Adapters: the Obsidian bridge, the optional REPL, converters
beyond the built-in PDF text layer.

## Surfaces

- Python: `from silica_core.core import files, search, read, code_pack, write_note`;
  for a harness built on the engine, `walk(folder)` (the walk every tool
  starts from), `unreadable(folder)` (the `failed` and `unconverted` rows
  alone, without reading every note's head as a listing does) and
  `version_of(path)` (the `version` a read would serve, or None), so it
  never reaches for a private name; for a library with settings and an
  allow-list, `from silica_core import Engine` (Library, below)
- CLI: `silica-core files|search|read|code-pack|write-note ... --json`
- MCP: `silica-core mcp --vault DIR` exposes exactly these five
- `silica-core repl`: the optional reference harness, an agent loop over the same
  tools with an OpenAI-compatible model; the only surface that needs a model

## Library

`Engine(root, settings=None, *, pdf_reader=None, index="lexical")` serves
one root. `search`, `read` and `files` return the payloads of the tools above;
`properties(folder)` gives `{props: {path: {key: value}}, unreadable, notes}`,
every note's frontmatter as it is on disk now, which `prop` on `search` and
`files` filters on; there what the tools answer `bad_argument` to in `prop` and
`order` raises `ValueError`. `vocabulary(folder)` gives the `properties` of a
listing, reading every note itself when it has not: 1.3 s for the first of a
process on 5,451 notes, 0.3 s after an edit. `files` does not carry it.
`walk(folder)` lists the walk every tool starts from, `unreadable(folder)` the
`failed` and `unconverted` rows alone, `version_of(path)` the `version` a read
would serve (or None), `document_text(path)` the text the index reads with a
PDF's page map, and `build_index`, `index_inventory` and `index_stamp` what
the index holds. Those three take no `within` and answer for the whole root
(`index_inventory` names every path in it): they are the host's own, never
to be handed to a scoped consumer. `settings` is an `EngineSettings` (the embedder, the code
lane, the stale budget); `EngineSettings.from_env()` gives the values `CONFIG`
holds now (the environment's, unless something wrote it since), and `configure(**changes)` applies a change without a restart.

- One Engine per process. Constructing one retires the previous, whose every
  call then raises `EngineRetired`. While `build_index` runs, a change of
  embedder, index or PDF reader (`configure`, or a new Engine with other
  values) raises `EngineBusy`; a new Engine with the same three is allowed,
  and the running build keeps its own root and code lane.
- `build_index(live=...)` builds from a map of path to mtime,
  `index_inventory()["live"]` or a part of it, with no walk of its own: a
  document at the stamp the index has is not read again, and one the map leaves
  out leaves the index. With `rebuild` it raises `ValueError`.
- `pdf_reader` replaces PDFium: a callable from a PDF's path to one text body
  per page, with a `name` that tags the extraction cache. It raises
  `PdfReaderError` with a message safe to show. PDFium's own cache stays the
  bare page list, which silica-core 0.13 and 0.14 sharing the root and
  `SILICA_HOME` read; a reader's tagged map is one they cannot read.

### `within`, the allow-list

Every method that serves content takes `within`, a list of root-relative
folders or files; the three index methods take none.

- `None` is the whole root; `[]` admits nothing. An entry that means the
  whole root (`""`, `"/"`, `"."`) or leaves it (`/etc`, `..`) raises
  `ValueError`, and a bare string raises `TypeError`, both before any work.
- Matching is exact: case is kept and `.md` is never stripped. A folder entry
  admits everything under it.
- A file outside the list reads as one that does not exist: `read` answers
  `not_found` in a missing file's words, `version_of` None, `document_text`
  `FileNotFoundError`. A link is admitted only when both its own path and its
  target's are.
- Statistics are scoped too: a scoped reply's scores, `coverage`, counts,
  `terms_absent`, `terms_near` and `unseen` are computed over the listed files
  alone, as a root holding only them would compute them. A field that cannot
  be scoped is left out. The limits accepted today are in `Engine`'s docstring.

## Acceptance

1. Every tool runs with no network, no API key, and no model configured.
2. A first index is built from scratch by any surface, without the REPL and
   without prior sessions. Build time is tokenizer-bound and printed by the
   retrieval check; the budget for 254 papers / 22 MB is 30 s on a laptop
   (measured on one i9 laptop: 3.4 s + 3.7 s for the document and section
   stores with the performance governor, 8.4 s + 8.9 s with powersave).
3. The retrieval check `tests/test_retrieval_check.py` passes on that
   corpus (it skips when `SILICA_BENCH_CORPUS` is unset): the granularity
   question returns the granularity paper's section 5 as a hit; the
   reranking question has the reranking-tradeoffs paper among its top five
   documents; the
   borrow-checker question's top hit has `coverage` below 0.5 and no hit
   matches both `borrow` and `checker`.
4. `silica_read` with a stale `expect_version` returns `error.changed`.
5. The default MCP tool list has exactly five entries.
6. A PDF replaced under an untouched sidecar reads as `source_state: stale`
   at the same `version`, by either path (`tests/test_core_contract.py`),
   and `silica-core import` never replaces a `.md` it did not write
   (`tests/test_convert.py`).
7. `scripts/bench_beir.py` scores the document ranking on BEIR's SciFact
   and NFCorpus (paper abstracts, document-level judgements, no model):
   the lexical arm holds nDCG@10 0.66 on SciFact and 0.31 on NFCorpus, the
   BM25 baselines of the BEIR paper being 0.665 and 0.325. The same script
   runs the `hybrid` arm against any embedder and, with their binaries,
   zvec-grep and ck over the same folder of files; the numbers are in the
   README. A change to the ranking re-runs it first.
8. A search over an index more than `STALE_BUDGET` documents behind answers
   from the index as it is with `index.state = stale` and `pending`; an
   interrupted build resumes where it stopped; a folder the system will not
   list keeps its documents in the index; a file `.silicaignore` names
   is `excluded` with `reason: ignore rule` and never ranks
   (`tests/test_index_freshness.py`). A paraphrase with no lexical match
   lands on the section the vector points at, not on the document's
   opening, and a non-loopback embedder is refused until granted once
   (`tests/test_embeddings_sections.py`).
9. A search under a folder whose only file is a `.docx` with no `.md`
   beside it has no hits and counts it in `scope.unconverted`, as
   `silica_files` reports it `unconverted`; a search hit on a converted
   note whose PDF was replaced carries `source_state: stale`; a misspelt
   absent term gets the corpus's spelling in `terms_near`
   (`tests/test_core_contract.py`).
