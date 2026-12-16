# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""ADR-0181: a book cut into part notes is searched as the book. A page
marker (`<!-- p. N -->`, ADR-0108) opens a section titled as a PDF's page;
the index records the file each part was cut from; the document ranking, the
pool and the per-document limit count by that file; a read serves a marked
page whole. On 2026-11-28 a book in 38 parts was found 0.51 to 0.55 of the
time against 0.72 for the same book as one PDF (gate G2)."""
from __future__ import annotations

import os
import re
import shutil

import orjson
import pytest


@pytest.fixture
def root(tmp_path, monkeypatch):
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    import silica_core.core as core
    core._section_cache.clear()
    return core


def part(source: str | None, pages: dict[int, str], title: str = "Part", marks: bool = True) -> str:
    """A part note as silica-agent's write_chapters writes one: the PDF named
    in the frontmatter, a heading, then each page after its marker."""
    head = f'---\nsource_file: "{source}"\nsource_sha256: {"ab" * 32}\n---\n' if source else ""
    return head + f"# {title}\n\n" + "".join((f"<!-- p. {n} -->\n" if marks else "") + f"{body}\n\n"
                                              for n, body in pages.items())


def touch(path, text: str) -> None:
    """Rewrite and move the mtime on, so an incremental build sees the change
    even within the filesystem's timestamp granularity."""
    path.write_text(text, encoding="utf-8")
    st = path.stat()
    os.utime(path, (st.st_atime, st.st_mtime + 10))


# ---------------------------------------------------------------------------
# C1. a page marker opens a section
# ---------------------------------------------------------------------------

def test_a_page_marker_opens_a_section_titled_as_a_pdf_page(root, tmp_path):
    text = part("book.pdf", {326: "Elders meet at dawn by the river.", 327: "The council sits in the great hall.",
                             328: "Votes are cast by every elder present."})
    (tmp_path / "p.md").write_text(text, encoding="utf-8")
    full, secs = root._sections_of("p.md")
    pages = [(off, body, tf, title) for off, body, tf, _dl, title in secs if title.startswith("p. ")]
    assert [title for *_rest, title in pages] == ["p. 326", "p. 327", "p. 328"]
    for (off, body, tf, title), first in zip(pages, ["Elders", "The council", "Votes"]):
        assert full[off:off + len(body)] == body and body.startswith(first)
        assert full[:off].endswith(f"<!-- {title} -->\n"), "the section starts right after its marker"
        assert "<!--" not in body and title.split()[1] not in tf, "the marker is not a word of its page"
    units = dict(root._embed_units("p.md"))
    assert [units[off] for off, *_rest in pages] == [f"p › {t}\n{b}" for _o, b, _tf, t in pages]


def test_a_marker_in_a_fence_or_beside_words_opens_nothing(root, tmp_path):
    text = ("# Notes\n\n```\n<!-- p. 5 -->\nquoted\n```\n\n<!-- p. 6 --> trailing words\n\n"
            "~~~~\n<!-- p. 7 -->\n```\nstill fenced: a backtick line does not close a tilde fence\n~~~~\n"
            "<!-- p. 8 -->\nthe one real page\n")
    (tmp_path / "n.md").write_text(text, encoding="utf-8")
    assert [s[4] for s in root._sections_of("n.md")[1]] == ["Notes", "p. 8"]


def test_a_fence_line_that_never_closes_hides_no_page(root, tmp_path):
    """A text layer's stray `~~~` (OCR of a papyrus, one note of 275 in the
    G2 bench, 2026-11-28) opens no block: the pages after it still cut."""
    text = part("book.pdf", {12: "Before the noise the scribe wrote cleanly.", 13: "~~~E~~,\"separate NN born of NN\"\nmore text",
                             14: "After it the papyrus goes on."})
    (tmp_path / "n.md").write_text(text + "````\n<!-- p. 99 -->\n````\n", encoding="utf-8")
    assert [s[4] for s in root._sections_of("n.md")[1] if s[4].startswith("p. ")] == ["p. 12", "p. 13", "p. 14"]


_OLD_HEADING = re.compile(r"(?m)^(?=#{1,4} )")


def _split_0_13(text: str) -> list[tuple[int, str]]:
    off, out = 0, []
    for piece in _OLD_HEADING.split(text):
        if piece.strip():
            out.append((off, piece))
        off += len(piece)
    return out


@pytest.mark.parametrize("text", [
    "",
    "no heading at all\n",
    "# A\n\nbody\n\n## B\n\nmore\n#### D\n##### five is not a cut\n",
    "preamble\n# A\nx\n",
    "```\n# a heading in a fence still cuts: headings stay fence-blind\n```\n",
    "```\n<!-- p. 5 -->\n```\n<!-- a comment -->\n<!-- p. x -->\n <!-- p. 9 -->\n",
])
def test_notes_without_a_page_marker_split_as_before(root, text):
    assert list(root._split(text)) == _split_0_13(text)


# ---------------------------------------------------------------------------
# C2. the index knows the file a note is a part of
# ---------------------------------------------------------------------------

@pytest.fixture
def book(root, tmp_path):
    """One PDF with its parent note beside it (which hides the PDF from the
    index, as write_chapters leaves it), three parts, and notes that only
    look like parts."""
    from tests.doc_factory import pdf_bytes
    (tmp_path / "book.pdf").write_bytes(pdf_bytes(["One.", "Two.", "Three."]))
    (tmp_path / "book.md").write_text(part("book.pdf", {}, "Book"), encoding="utf-8")
    (tmp_path / "book").mkdir()
    for i in (1, 2, 3):
        (tmp_path / "book" / f"book-{i}.md").write_text(part("book.pdf", {i: f"page {i} text"}), encoding="utf-8")
    (tmp_path / "plain.md").write_text("# Plain\n\nnothing of the book\n", encoding="utf-8")
    (tmp_path / "missing.md").write_text(part("gone.pdf", {1: "named file absent"}), encoding="utf-8")
    (tmp_path / "outside.md").write_text(part("../outside.pdf", {1: "named file outside"}), encoding="utf-8")
    (tmp_path / "nohash.md").write_text('---\nsource_file: "book.pdf"\n---\nno hash\n', encoding="utf-8")
    return root


def book_sources(tmp_path) -> dict[str, str]:
    """The map the `book` fixture builds: a source named is the key whether or
    not it is a file now, and one outside the root is keyed by its absolute
    path, which starts with "/" as no root-relative path does."""
    return {"book.md": "book.pdf", "book/book-1.md": "book.pdf", "book/book-2.md": "book.pdf",
            "book/book-3.md": "book.pdf", "missing.md": "gone.pdf",
            "outside.md": os.path.normpath(str(tmp_path.resolve() / ".." / "outside.pdf"))}


def test_the_index_records_the_file_a_note_is_a_part_of(book, tmp_path):
    (tmp_path / "md-target.md").write_text(part("plain.md", {1: "names a note"}), encoding="utf-8")
    book.build_index()
    sources = book._load_meta()["sources"]
    assert sources == book_sources(tmp_path), "a plain note, a note with no hash, one naming a .md: their own"
    assert sources["outside.md"].startswith("/")
    touch(tmp_path / "book" / "book-3.md", "# Rewritten\n\nno longer a part\n")
    (tmp_path / "book" / "book-2.md").unlink()
    book.build_index()
    assert book._load_meta()["sources"] == {k: v for k, v in book_sources(tmp_path).items()
                                            if k not in ("book/book-2.md", "book/book-3.md")}


def _as_left_by_an_old_process(root, tmp_path) -> None:
    """What a process of 0.13.0, or of this branch before it kept sections on
    disk (ADR-0181), leaves of the sections it read: none in memory once it
    ends, none on disk ever. Kept, entries made under the old rules a test
    patches in would be served after it, at the same mtime."""
    root._section_cache.clear()
    shutil.rmtree(tmp_path / ".idx" / "sections", ignore_errors=True)


def _as_built_by_0_13(tmp_path) -> None:
    stamps = tmp_path / ".idx" / "stamps.json"
    meta = orjson.loads(stamps.read_bytes())
    meta.pop("sources")
    meta.pop("source_at", None)
    meta.pop("source_built_at", None)
    stamps.write_bytes(orjson.dumps(meta))


def test_an_index_built_before_the_field_gains_it_at_the_first_search(book, tmp_path, monkeypatch):
    """No manual rebuild: the first search over a 0.13.0 index fills the
    field from the heads of the notes, and indexes again only the notes that
    held page markers then (0.13.0 indexed `<!-- p. 1 -->` as the word `1`)."""
    from silica_core.kernel.recall.lexical import LexicalStore
    book.build_index()
    _as_built_by_0_13(tmp_path)
    upserts: list[str] = []
    real = LexicalStore.upsert
    monkeypatch.setattr(LexicalStore, "upsert", lambda self, path, *a: upserts.append(path) or real(self, path, *a))
    r = book.search("page text")
    assert r["index"]["state"] == "ready"
    assert sorted(upserts) == ["book/book-1.md", "book/book-2.md", "book/book-3.md", "missing.md", "outside.md"]
    assert book._load_meta()["sources"] == book_sources(tmp_path)
    assert {d["path"] for d in r["documents"]} == {"book.pdf"}, "the same search already counts by source"


def test_an_interrupted_first_refresh_saves_the_whole_field(book, tmp_path, monkeypatch):
    """A build saves as it goes; the field it saves first must be whole, or
    the next build would take a partial map for an upgraded one."""
    book.build_index()
    _as_built_by_0_13(tmp_path)
    touch(tmp_path / "plain.md", "# Plain\n\nedited once\n")
    touch(tmp_path / "nohash.md", "edited twice\n")
    monkeypatch.setattr(book, "_FLUSH_S", -1.0)  # a save after every document
    monkeypatch.setattr(book, "_FLUSH_SPACING", 0)
    real, seen = book._read, []

    def read_then_die(full):
        seen.append(full.name)
        if len(seen) == 2:
            raise KeyboardInterrupt
        return real(full)

    monkeypatch.setattr(book, "_read", read_then_die)
    with pytest.raises(KeyboardInterrupt):
        book.build_index()
    assert orjson.loads((tmp_path / ".idx" / "stamps.json").read_bytes())["sources"] == book_sources(tmp_path)


# ---------------------------------------------------------------------------
# C3. ranking, pool and the per-document limit count by source
# ---------------------------------------------------------------------------

FILLER = " ".join(f"filler{i}" for i in range(400))


def write_two_books(folder, with_source: bool, marks: bool = True) -> None:
    """Book A in 20 short parts that all say "council meetings" over and
    over; book B in 2 long parts, one of which holds the answer once. At the
    document stage every part of A outranks B, and 20 parts fill a pool of
    15 documents."""
    for name in ("a", "b"):
        (folder / f"{name}.pdf").write_bytes(b"%PDF-1.4 not really")  # unreadable: a source, not a document
        (folder / name).mkdir()
    src = (lambda name: name) if with_source else (lambda name: None)
    for i in range(20):
        # each page its own text: pages repeated word for word would be one hit (`same_text`)
        body = {100 + 2 * i: f"The council meetings, council meetings {i}. " * 3,
                101 + 2 * i: f"Again the council meetings and council meetings, {i}."}
        (folder / "a" / f"a-{i:02d}.md").write_text(part(src("a.pdf"), body, f"Chapter {i}", marks), encoding="utf-8")
    (folder / "b" / "b-1.md").write_text(part(src("b.pdf"), {
        40: FILLER, 41: "The council holds its meetings on the first Tuesday.", 42: FILLER}, "One", marks),
        encoding="utf-8")
    (folder / "b" / "b-2.md").write_text(part(src("b.pdf"), {
        43: FILLER, 44: "A council was formed.", 45: FILLER}, "Two", marks), encoding="utf-8")


@pytest.fixture
def two_books(root, tmp_path):
    def build(with_source: bool, marks: bool = True):
        write_two_books(tmp_path, with_source, marks)
        return root
    return build


QUERY = "council meetings"


def _fake_embed(texts):
    vocab = ["council", "meetings", "tuesday", "filler1"]
    return [[float(re.findall(r"\w+", t.lower()).count(w)) for w in vocab] for t in texts]


@pytest.fixture(params=["one group", "two groups", "hybrid"])
def mode(request, monkeypatch, tmp_path):
    """The three ways the ranking is formed: one BM25 list; several lists
    fused by rank; and the fusion with the dense list."""
    if request.param == "hybrid":
        from silica_core import embeddings
        from silica_core.config import CONFIG
        monkeypatch.setattr(CONFIG, "embedding_base_url", "http://localhost:9/v1")  # loopback: nothing leaves
        monkeypatch.setattr(CONFIG, "embedding_model", "fake")
        monkeypatch.setattr(embeddings, "embed_texts", _fake_embed)
        monkeypatch.setattr(embeddings, "_CACHE", None)
    return request.param


def _search(core, mode, **kw):
    if mode == "hybrid":
        assert "error" not in core.build_index(embed=True)
    r = core.search(QUERY, queries=["tuesday council"] if mode == "two groups" else None, **kw)
    assert (r["dense"]["state"] == "ready") == (mode == "hybrid")
    return r


def test_a_book_in_many_parts_takes_two_hits_and_the_other_book_is_reached(two_books, mode):
    r = _search(two_books(with_source=True), mode)
    paths = [h["path"] for h in r["hits"]]
    assert sum(p.startswith("a/") for p in paths) == 2, paths
    assert any(h["path"] == "b/b-1.md" and h["section"] == "p. 41" for h in r["hits"]), paths
    assert all(p.startswith(("a/", "b/")) for p in paths), "a hit names the part, never the PDF"
    assert [(d["path"], d["parts"]) for d in r["documents"]] == [("a.pdf", 20), ("b.pdf", 2)]
    assert r["candidates"] == 22, "candidates still counts the notes that matched"


# What silica-core 0.13.0 (46d981a's core.py) replies on these books with no
# `source_file` and no marker, recorded 2026-11-28 by running that core.py
# over `write_two_books(..., with_source=False, marks=False)`: hits as (path,
# section, line), then the `documents` paths and `candidates`.
GOLDEN_0_13 = {'hybrid': {'candidates': 22,
            'documents': ['a/a-00.md', 'a/a-01.md', 'a/a-02.md', 'a/a-03.md', 'a/a-04.md'],
            'hits': [['a/a-00.md', 'Chapter 0', 1], ['a/a-01.md', 'Chapter 1', 1],
                     ['a/a-02.md', 'Chapter 2', 1], ['a/a-03.md', 'Chapter 3', 1],
                     ['a/a-04.md', 'Chapter 4', 1]]},
 'one group': {'candidates': 22,
               'documents': ['a/a-00.md', 'a/a-01.md', 'a/a-02.md', 'a/a-03.md', 'a/a-04.md'],
               'hits': [['a/a-00.md', 'Chapter 0', 1], ['a/a-01.md', 'Chapter 1', 1],
                        ['a/a-02.md', 'Chapter 2', 1], ['a/a-03.md', 'Chapter 3', 1],
                        ['a/a-04.md', 'Chapter 4', 1]]},
 'two groups': {'candidates': 22,
                'documents': ['a/a-00.md', 'a/a-01.md', 'a/a-02.md', 'a/a-03.md', 'a/a-04.md'],
                'hits': [['a/a-00.md', 'Chapter 0', 1], ['a/a-01.md', 'Chapter 1', 1],
                         ['a/a-02.md', 'Chapter 2', 1], ['a/a-03.md', 'Chapter 3', 1],
                         ['a/a-04.md', 'Chapter 4', 1]]}}


def test_the_same_parts_without_a_source_rank_as_before(two_books, mode):
    """No `source_file` and no marker: every part is its own document and
    every reply is the one 0.13.0 gave."""
    r = _search(two_books(with_source=False, marks=False), mode)
    got = {"hits": [[h["path"], h["section"], h["line"]] for h in r["hits"]],
           "documents": [d["path"] for d in r["documents"]], "candidates": r["candidates"]}
    assert got == GOLDEN_0_13[mode]


def test_unseen_and_exclude_page_through_a_book(two_books):
    """`unseen` and `exclude` stay by note: the parts of a shown book not yet
    shown still count, and excluding the parts read serves the next ones."""
    core = two_books(with_source=True)
    first = core.search(QUERY, k=3, per_doc=2)
    shown = [h["path"] for h in first["hits"]]
    a_shown = [p for p in shown if p.startswith("a/")]
    assert len(a_shown) == 2 and shown[2] == "b/b-1.md" and first["unseen"] == 18
    second = core.search(QUERY, k=3, per_doc=2, exclude=a_shown)
    a_next = [h["path"] for h in second["hits"] if h["path"].startswith("a/")]
    assert second["excluded"] == 2 and len(a_next) == 2 and not set(a_next) & set(a_shown)
    assert second["unseen"] == first["unseen"] - 2
    whole = core.search(QUERY, exclude=["a.pdf"])
    assert whole["excluded"] == 20 and all(h["path"].startswith("b/") for h in whole["hits"]), \
        "the source named leaves whole, and `excluded` counts the notes that left"
    alone = core.search("tuesday")
    assert [(d["path"], "parts" in d) for d in alone["documents"]] == [("b/b-1.md", False)], \
        "a source with one note in the ranking is listed as that note"


# ---------------------------------------------------------------------------
# the section cache holds a pool of sources
# ---------------------------------------------------------------------------

def test_a_second_search_over_a_pool_of_80_parts_tokenizes_none_again(root, tmp_path, monkeypatch):
    """The pool of a book in parts reads every part; a cache cleared past 64
    notes re-tokenized all of them at each search (8.7 s where 15 pooled
    books held 600 parts, against 0.074 s on 0.13.0, 2026-11-28)."""
    (tmp_path / "big.pdf").write_bytes(b"%PDF-1.4 not really")
    (tmp_path / "big").mkdir()
    for i in range(80):
        (tmp_path / "big" / f"p{i:02d}.md").write_text(part("big.pdf", {i + 1: f"council minutes {i}"}),
                                                       encoding="utf-8")
    first = root.search("council minutes")
    assert first["documents"][0]["parts"] == 80
    seen: list[str] = []
    real = root._tokens
    monkeypatch.setattr(root, "_tokens", lambda text: seen.append(text) or real(text))
    again = root.search("council minutes")
    assert again["hits"] == first["hits"]
    assert seen == ["council minutes"], f"{len(seen) - 1} sections tokenized again"


def test_the_cache_evicts_the_least_recently_used_and_never_the_note_just_read(root, tmp_path, monkeypatch):
    monkeypatch.setattr(root, "_SECTION_CACHE_CHARS", 250, raising=False)
    for name in "abcde":
        (tmp_path / f"{name}.md").write_text(f"# {name}\n\n" + "x" * 95, encoding="utf-8")  # 100 characters
    (tmp_path / "huge.md").write_text("# huge\n\n" + "y" * 400, encoding="utf-8")
    cached = lambda: [stamp[0] for stamp in root._section_cache]
    for name in "abc":
        root._sections_of(f"{name}.md")
    assert cached() == ["b.md", "c.md"], "the oldest left, not the whole cache"
    root._sections_of("b.md")  # read again: now the most recent
    root._sections_of("d.md")
    assert cached() == ["b.md", "d.md"]
    root._sections_of("huge.md")
    assert cached() == ["huge.md"], "over the budget alone, the note just read stays"
    touch(tmp_path / "huge.md", "# huge\n\nrewritten\n")
    assert "rewritten" in root._sections_of("huge.md")[0], "a changed file is read again"


# ---------------------------------------------------------------------------
# C4. a read resolves a marked page
# ---------------------------------------------------------------------------

PAGE_326 = ("Opening line of the page.\nA line markdown reads as a heading\n---\n"
            "After the rule.\n# Not a chapter\nLast line of page 326.")


def test_a_read_serves_a_marked_page_whole_and_never_a_prefix(root, tmp_path):
    """On 0.13.0 a page held as a `#### p. 326` heading was served as 12
    characters of the wrong lines when its text held a setext heading (G2,
    2026-11-28): a page's bounds are its markers, never the outline."""
    text = part("book.pdf", {325: "Before.", 326: PAGE_326, 327: "Next page."})
    (tmp_path / "p.md").write_text(text, encoding="utf-8")
    lines = text.splitlines()
    r = root.read("p.md", section="p. 326")
    assert "error" not in r, r
    assert lines[r["start"] - 1] == "<!-- p. 326 -->" and lines[r["end"]] == "<!-- p. 327 -->"
    assert "Last line of page 326." in r["text"]
    assert "Next page." not in r["text"] and "Before." not in r["text"]
    assert root.read("p.md", section="p. 327")["text"].startswith("<!-- p. 327 -->\nNext page.")

    (tmp_path / "q.md").write_text(part("book.pdf", {3: "page three", 32: "page thirty-two"}), encoding="utf-8")
    assert "page three" in root.read("q.md", section="p. 3")["text"]
    assert "thirty" not in root.read("q.md", section="p. 3")["text"]
    (tmp_path / "r.md").write_text(part("book.pdf", {32: "page thirty-two", 33: "x"}) +
                                   "```\n<!-- p. 7 -->\n```\n", encoding="utf-8")
    assert root.read("r.md", section="p. 3")["error"]["code"] == "not_found", "p. 3 is not p. 32"
    assert root.read("r.md", section="p. 7")["error"]["code"] == "not_found", "a fenced marker is no page"


@pytest.mark.parametrize("query, words", [("opening rule", "Opening line"), ("last line", "Last line")])
def test_a_hit_on_either_half_of_a_page_reads_back_that_page(root, tmp_path, query, words):
    """A `# ` line inside a page still cuts the index's section there (headings
    stay as they are), but the half after it is titled by its page too, so
    reading a hit's section serves that page and never runs into the next:
    titled by its heading, the read ran to the end of the note (review of
    2026-11-28)."""
    (tmp_path / "p.md").write_text(part("book.pdf", {325: "Before.", 326: PAGE_326, 327: "Next page.",
                                                     328: "Another page entirely."}), encoding="utf-8")
    hit = root.search(query)["hits"][0]
    assert hit["path"] == "p.md" and hit["section"] == "p. 326" and words in hit["window"]
    r = root.read(hit["path"], section=hit["section"], expect_version=hit["version"])
    assert r["start"] <= hit["line"] <= r["end"] and "Last line of page 326." in r["text"]
    assert "Next page." not in r["text"] and "Another page" not in r["text"]


# ---------------------------------------------------------------------------
# review of 2026-11-28 (R1 to R7)
# ---------------------------------------------------------------------------

def write_botany(folder, parent: bool) -> None:
    """A book in three parts whose frontmatter and `# Title` name the topic
    of the question, and whose answer is one page (p. 15); with `parent`, the
    note write_chapters leaves beside the PDF, its frontmatter and the list
    of its parts and nothing else."""
    (folder / "lib").mkdir()
    (folder / "lib" / "botany.pdf").write_bytes(b"%PDF-1.4 x")
    (folder / "lib" / "botany").mkdir()
    for i, (t, p0) in enumerate([("Photosynthesis", 10), ("Respiration", 40), ("Growth", 70)], 1):
        pages = {n: "lorem ipsum dolor sit amet " * 40 + (" chlorophyll absorbs light in the leaf" if n == p0 + 5 else "")
                 for n in range(p0, p0 + 20)}
        text = part("lib/botany.pdf", pages, t).replace("---\n# ", f'segment_title: "{t}"\nsource_pages: 90\n---\n\n# ', 1)
        (folder / "lib" / "botany" / f"botany-{i}-{t.lower()}.md").write_text(text, encoding="utf-8")
    if parent:
        rows = "".join(f"- [[botany-{i}-{t}]]\n" for i, t in enumerate(["photosynthesis", "respiration", "growth"], 1))
        (folder / "lib" / "botany.md").write_text(
            f'---\nsource_file: "lib/botany.pdf"\nsource_sha256: {"ab" * 32}\ndocument: true\n---\n\n'
            "The 3 chapters of botany.pdf, in order.\n\n" + rows, encoding="utf-8")
    for i in range(10):
        (folder / f"z{i}.md").write_text(f"# Z{i}\n\nunrelated {i} lorem dolor light\n", encoding="utf-8")


@pytest.mark.parametrize("hybrid", [False, True])
@pytest.mark.parametrize("parent", [False, True])
def test_r1_a_parts_frontmatter_and_bare_title_never_take_the_books_slots(root, tmp_path, monkeypatch, hybrid, parent):
    """Counted by source, a book has two slots; its parts' frontmatter (the
    title, the file's name) and a `# Title` of a word won them and the
    answering page never showed (review of 2026-11-28). The parent note's
    list of parts is body, not frontmatter, and took a slot of its own: with
    it, on these vectors, p. 15 ranked sixth behind four short notes and that
    list, until the list was no hit (`_lists_parts`)."""
    write_botany(tmp_path, parent)
    if hybrid:
        from silica_core import embeddings
        from silica_core.config import CONFIG
        vocab = ("photosynthesis", "chlorophyll", "light", "leaf", "lorem", "botany", "absorb")
        monkeypatch.setattr(CONFIG, "embedding_base_url", "http://localhost:9/v1")
        monkeypatch.setattr(CONFIG, "embedding_model", "fake")
        monkeypatch.setattr(embeddings, "embed_texts",
                            lambda texts: [[1.0 + t.lower().count(w) for w in vocab] for t in texts])
        monkeypatch.setattr(embeddings, "_CACHE", None)
        assert "error" not in root.build_index(embed=True)
    for q in ["photosynthesis chlorophyll light", "how does chlorophyll absorb light in photosynthesis"]:
        r = root.search(q)
        assert (r["dense"]["state"] == "ready") == hybrid
        book = [(h["path"].rsplit("/", 1)[-1], h["section"]) for h in r["hits"] if h["path"].startswith("lib/")]
        assert ("botany-1-photosynthesis.md", "p. 15") in book, (q, book)
        assert all(sec.startswith("p. ") for _name, sec in book), (q, book)
    plain = root.search("unrelated lorem")["hits"]
    assert any(h["path"] == "z0.md" and h["section"] == "Z0" for h in plain), "a plain note's sections as before"


def test_r2_parts_an_older_process_indexed_are_grouped_at_the_next_search(book, tmp_path):
    """A 0.13.0 process sharing the index folder (the plugin does) indexes
    new parts and writes no source for them; the field is kept per note, so
    the next search here reads them, not only an index without the field."""
    book.build_index()
    for i in (4, 5):
        (tmp_path / "book" / f"book-{i}.md").write_text(part("book.pdf", {i: f"page {i} text"}), encoding="utf-8")
    book.build_index()
    stamps = tmp_path / ".idx" / "stamps.json"
    meta = orjson.loads(stamps.read_bytes())
    for i in (4, 5):  # what 0.13.0's build leaves: the notes stamped, no source and no record of one read
        meta["sources"].pop(f"book/book-{i}.md")
        meta.get("source_at", {}).pop(f"book/book-{i}.md", None)
    meta["built_at"] += 1.0  # and its own save's time, which it knows no other stamp beside
    stamps.write_bytes(orjson.dumps(meta))
    r = book.search("page text")
    assert [(d["path"], d.get("parts")) for d in r["documents"]] == [("book.pdf", 5)]
    assert book._load_meta()["sources"]["book/book-5.md"] == "book.pdf"


def test_r3_parts_group_by_the_file_they_name_whether_or_not_it_is_there(root, tmp_path):
    """Grouped before their PDF arrives, after it is deleted, and when it was
    converted from outside the root; a `documents` row names the source only
    when it is a file here, else its best note."""
    (tmp_path / "book").mkdir()
    for i in (1, 2, 3):
        (tmp_path / "book" / f"b{i}.md").write_text(part("book.pdf", {i: "council meetings " * 3}), encoding="utf-8")
    elsewhere = tmp_path.parent / f"{tmp_path.name}-laptop" / "book.pdf"
    (tmp_path / "far").mkdir()
    for i in (1, 2):
        (tmp_path / "far" / f"f{i}.md").write_text(part(str(elsewhere), {i: "river crossing " * 3}), encoding="utf-8")
    (tmp_path / "plain.md").write_text("# Plain\n\ncouncil meetings once, river crossing once\n", encoding="utf-8")
    rows = lambda q: [(d["path"], d.get("parts")) for d in root.search(q)["documents"]]
    assert rows("council meetings")[0] == ("book/b1.md", 3), "grouped before the PDF exists"
    (tmp_path / "book.pdf").write_bytes(b"%PDF-1.4 x")
    assert rows("council meetings")[0] == ("book.pdf", 3), "the PDF arrived: nothing to re-read"
    (tmp_path / "book.pdf").unlink()
    first = rows("council meetings")[0]
    assert first == ("book/b1.md", 3) and "error" not in root.read(first[0])
    assert rows("river crossing")[0] == ("far/f1.md", 2), "a source outside the root still groups its parts"
    key = root._load_meta()["sources"]["far/f1.md"]
    assert key.startswith("/") and key.endswith("book.pdf"), "an outside key cannot be a root-relative path"


def test_r4_exclude_takes_out_what_it_names_and_counts_what_left(root, tmp_path):
    from tests.doc_factory import pdf_bytes
    fm = lambda src: f'---\nsource_file: "{src}"\nsource_sha256: {"ab" * 32}\n---\n'
    (tmp_path / "x.md").write_text("# X\n\nnothing relevant here\n", encoding="utf-8")
    (tmp_path / "y.md").write_text(fm("x.md") + "# Y\n\ncouncil meetings\n", encoding="utf-8")
    (tmp_path / "a.md").write_text(fm("b.md") + "# A\n\ncouncil meetings\n", encoding="utf-8")
    (tmp_path / "b.md").write_text(fm("a.md") + "# B\n\ncouncil meetings\n", encoding="utf-8")
    r = root.search("council meetings", exclude=["x.md"])
    assert "y.md" in {h["path"] for h in r["hits"]} and r["excluded"] == 0, "a .md is never another note's source"
    r = root.search("council meetings", exclude=["a.md"])
    assert {h["path"] for h in r["hits"]} == {"y.md", "b.md"} and r["excluded"] == 1
    (tmp_path / "book.pdf").write_bytes(pdf_bytes(["council meetings on page one", "council meetings on page two"]))
    (tmp_path / "book").mkdir()
    for i in (1, 2):
        (tmp_path / "book" / f"p{i}.md").write_text(part("book.pdf", {i: f"council meetings on page {i}"}),
                                                    encoding="utf-8")
    r = root.search("council meetings")
    assert ("book.pdf", 3) in [(d["path"], d.get("parts")) for d in r["documents"]], "the PDF indexed beside its parts"
    r = root.search("council meetings", exclude=["book.pdf"])
    assert not any(h["path"].startswith("book") for h in r["hits"]) and r["excluded"] == 3


def test_r5_an_exact_tie_is_broken_by_the_notes_path_as_on_0_13(root, tmp_path):
    """A converted note is keyed by its PDF, which sorts before the plain
    note it ties with; 0.13.0 put the plain one first by its path."""
    (tmp_path / "attachments").mkdir()
    (tmp_path / "notes").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "attachments" / "alpha.pdf").write_bytes(b"%PDF-1.4 x")
    (tmp_path / "notes" / "alpha.md").write_text(
        f'---\nsource_file: "attachments/alpha.pdf"\nsource_sha256: {"ab" * 32}\n---\ncouncil council council river\n',
        encoding="utf-8")
    (tmp_path / "b" / "beta.md").write_text("---\nx: 1\n---\ncouncil river river river\n", encoding="utf-8")
    for i in range(5):
        (tmp_path / f"z{i}.md").write_text(f"unrelated words {i}\n", encoding="utf-8")
    r = root.search("council", queries=["river"])
    assert [d["path"] for d in r["documents"]] == ["b/beta.md", "notes/alpha.md"]


def test_r6_a_page_number_is_no_word_of_the_document(root, tmp_path):
    """`<!-- p. 104 -->` was indexed as the word `104`: "article 104" ranked
    a part for holding page 104, and every page number became a term of
    every book of a library."""
    (tmp_path / "book").mkdir()
    for i in range(1, 9):
        (tmp_path / "book" / f"b{i}.md").write_text(part("book.pdf", {100 + i: "unrelated prose about rivers"}),
                                                    encoding="utf-8")
    (tmp_path / "book" / "b9.md").write_text(part("book.pdf", {109: "the toll was 104 coins"}), encoding="utf-8")
    (tmp_path / "law.md").write_text("# Law\n\nArticle 104 says the council meets.\n", encoding="utf-8")
    r = root.search("article 104")
    assert sorted(d["path"] for d in r["documents"]) == ["book/b9.md", "law.md"] and r["candidates"] == 2


def test_r7_vectors_at_offsets_from_before_the_markers_are_embedded_again(root, tmp_path, monkeypatch):
    """A note that held marker lines when 0.13.0 embedded it has vectors at
    that version's offsets, and its mtime does not move: the first build here
    drops them, and it is embedded again by its pages."""
    from silica_core import embeddings
    from silica_core.config import CONFIG
    vocab = ("river", "council", "tuesday")
    monkeypatch.setattr(CONFIG, "embedding_base_url", "http://localhost:9/v1")
    monkeypatch.setattr(CONFIG, "embedding_model", "fake")
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: [[1.0 + t.lower().count(w) for w in vocab] for t in texts])
    monkeypatch.setattr(embeddings, "_CACHE", None)
    (tmp_path / "p.md").write_text("# Part\n\n<!-- p. 1 -->\nriver river river\n\n<!-- p. 2 -->\ncouncil meets on tuesday evening\n",
                                   encoding="utf-8")
    for i in range(3):
        (tmp_path / f"z{i}.md").write_text(f"# Z{i}\n\nunrelated {i}\n", encoding="utf-8")
    with monkeypatch.context() as old:  # 0.13.0: no marker opens a section, and the store reads them as words
        old.setattr(root, "_page_marks", lambda text: [])
        root.build_index(embed=True)
        _as_left_by_an_old_process(root, tmp_path)
    _as_built_by_0_13(tmp_path)
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 2, "p.md, by its two pages"
    hit = root.search("council tuesday")["hits"][0]
    assert (hit["path"], hit["section"]) == ("p.md", "p. 2") and hit.get("dense")


def test_r7_vectors_already_at_the_pages_offsets_are_kept(root, tmp_path, monkeypatch):
    """An index from this change's first revision has `sources` and no
    `source_at`: its marker notes are read again for their words, but their
    vectors already sit at the pages' offsets and stay (embedding is the
    slow half: 2 h for a library on a laptop CPU, 2026-11-08)."""
    from silica_core import embeddings
    from silica_core.config import CONFIG
    vocab = ("river", "council", "tuesday")
    monkeypatch.setattr(CONFIG, "embedding_base_url", "http://localhost:9/v1")
    monkeypatch.setattr(CONFIG, "embedding_model", "fake")
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: [[1.0 + t.lower().count(w) for w in vocab] for t in texts])
    monkeypatch.setattr(embeddings, "_CACHE", None)
    (tmp_path / "p.md").write_text("# Part\n\n<!-- p. 1 -->\nriver river river\n\n<!-- p. 2 -->\ncouncil meets on tuesday evening\n",
                                   encoding="utf-8")
    root.build_index(embed=True)
    stamps = tmp_path / ".idx" / "stamps.json"
    meta = orjson.loads(stamps.read_bytes())
    meta.pop("source_at")
    meta.pop("source_built_at", None)
    stamps.write_bytes(orjson.dumps(meta))
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 0
    hit = root.search("council tuesday")["hits"][0]
    assert (hit["path"], hit["section"]) == ("p.md", "p. 2") and hit.get("dense")


# ---------------------------------------------------------------------------
# the parent note is its book's list of parts: a pointer, not evidence
# ---------------------------------------------------------------------------

LEDGER = ("the scribes kept the ledgers of grain and salt while the river rose and fell with the seasons " * 6).strip()
CHAPTERS = ["The Harbour of Lanterns", "A Winter Census", "The Salt Roads", "Bridges and Tolls", "The Last Ferry"]
ANSWER = "At the harbour the lanterns were hung on every mast to guide the boats home."


def fm(source: str, extra: str = "") -> str:
    """The frontmatter write_chapters gives a part and its parent."""
    return (f'---\nsource_file: "{source}"\nsource_sha256: {"ab" * 32}\nsource_bytes: 1000\nsource_pages: 105\n'
            f"{extra}type: Note\nadded: 2026-11-28\n---\n\n")


def write_annals(folder, parent: bool = True) -> list[str]:
    """A book cut by write_chapters: five parts of 20 marked pages each under
    `lib/annals/`, the answer once on p. 7, and with `parent` the note beside
    the PDF that lists them; four short notes that say the chapter's title
    words outrank the page, as four did in the review's probe (2026-11-28).
    Returns the parts' stems, in order."""
    (folder / "lib" / "annals").mkdir(parents=True)
    (folder / "lib" / "annals.pdf").write_bytes(b"%PDF-1.4 x")
    rows, stems, first = [], [], 6
    for i, title in enumerate(CHAPTERS, 1):
        last = first + 19
        stem = f"annals-{i}-" + "-".join(title.lower().split())
        pages = "\n\n".join(f"<!-- p. {n} -->\n{LEDGER}" + (f"\n{ANSWER}" if n == 7 else "")
                            for n in range(first, last + 1))
        (folder / "lib" / "annals" / f"{stem}.md").write_text(
            fm("lib/annals.pdf", f'segment_title: "{title}"\nsource_page: {first}\nsource_page_end: {last}\n')
            + f"# {title}\n\n{pages}\n", encoding="utf-8")
        rows.append(f"- [[{stem}]] (pages {first} to {last})")
        stems.append(stem)
        first = last + 1
    if parent:
        (folder / "lib" / "annals.md").write_text(
            fm("lib/annals.pdf", "document: true\n") + f"The {len(CHAPTERS)} chapters of annals.pdf, in order.\n\n"
            + "\n".join(rows) + "\n", encoding="utf-8")
    for i in range(4):
        (folder / f"n{i}.md").write_text(f"# Note {i}\n\nA word on the harbour and its lanterns, item {i}, kept short.\n",
                                         encoding="utf-8")
    for i in range(10):
        (folder / f"z{i}.md").write_text(f"# Z{i}\n\nunrelated {i} grain salt\n", encoding="utf-8")
    return stems


ANNALS_QUERIES = ["harbour lanterns", "the harbour of lanterns", "where were the lanterns of the harbour"]


@pytest.mark.parametrize("parent", [True, False])
def test_the_parents_list_of_parts_never_costs_the_answering_page_its_place(root, tmp_path, parent):
    """On a question in a chapter title's words the parent's list of parts
    (pointers, no evidence) ranked fifth and the page that answers sixth;
    with the parent removed the page was in the first five (independent
    review's probe, 2026-11-28, 6 of 6 queries)."""
    write_annals(tmp_path, parent)
    for q in ANNALS_QUERIES:
        hits = [(h["path"], h["section"]) for h in root.search(q)["hits"]]
        assert ("lib/annals/annals-1-the-harbour-of-lanterns.md", "p. 7") in hits, (q, hits)
        assert "lib/annals.md" not in {p for p, _s in hits}, (q, hits)


def _fake_vectors(monkeypatch, vocab: tuple[str, ...]) -> None:
    from silica_core import embeddings
    from silica_core.config import CONFIG
    monkeypatch.setattr(CONFIG, "embedding_base_url", "http://localhost:9/v1")  # loopback: nothing leaves
    monkeypatch.setattr(CONFIG, "embedding_model", "fake")
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: [[1.0 + t.lower().count(w) for w in vocab] for t in texts])
    monkeypatch.setattr(embeddings, "_CACHE", None)


@pytest.mark.parametrize("origin", ["0.13.0", "before the list was a pointer"])
def test_an_index_built_before_stops_returning_the_list_at_the_first_search(root, tmp_path, monkeypatch, origin):
    """No manual rebuild: the list is told from the note's own frontmatter
    when its sections are read, so neither an index of 0.13.0 nor one this
    change's earlier revision built, vectors of the list included, returns it."""
    write_annals(tmp_path)
    _fake_vectors(monkeypatch, ("harbour", "lanterns", "ledgers"))
    with monkeypatch.context() as old:  # the list's sections indexed and embedded as any note's
        old.setattr(root, "_lists_parts", lambda rel, text: False)
        assert "error" not in root.build_index(embed=True)
        assert "lib/annals.md" in {h["path"] for h in root.search("harbour lanterns")["hits"]}, "the defect, as built"
        _as_left_by_an_old_process(root, tmp_path)
    if origin == "0.13.0":
        _as_built_by_0_13(tmp_path)
    for q in ANNALS_QUERIES:
        r = root.search(q)
        assert r["dense"]["state"] == "ready"
        hits = [(h["path"], h["section"]) for h in r["hits"]]
        assert "lib/annals.md" not in {p for p, _s in hits}, (q, hits)
        assert ("lib/annals/annals-1-the-harbour-of-lanterns.md", "p. 7") in hits, (q, hits)


def test_the_list_stays_a_document_of_its_book_for_all_but_hits(root, tmp_path):
    """Listed, counted with its book, never `unseen`, readable by path: only
    a hit it can no longer be. Counted as unseen it kept a reply's `unseen`
    at 1 that no `exclude` could ever bring to 0."""
    stems = write_annals(tmp_path)
    r = root.search("harbour lanterns")
    assert ("lib/annals.pdf", 2) in [(d["path"], d.get("parts")) for d in r["documents"]], "the list and part 1"
    assert r["unseen"] == 0, r["unseen"]
    row = next(f for f in root.files("lib")["files"] if f["path"] == "lib/annals.md")
    assert row["status"] == "indexed"
    assert f"[[{stems[0]}]]" in root.read("lib/annals.md")["text"]


def test_a_document_flag_without_a_source_and_a_source_without_a_heading_stay_hits(root, tmp_path):
    """The two notes the rule must not take: a deep research's parent names
    no source and holds its own protocol, and a converted note with no
    heading is all its text."""
    (tmp_path / "research.md").write_text("---\nsource: deep-research\ndocument: true\n---\n\n"
                                          "The harbour lanterns guided the boats, the protocol says.\n", encoding="utf-8")
    (tmp_path / "attachments").mkdir()
    (tmp_path / "attachments" / "memo.pdf").write_bytes(b"%PDF-1.4 x")
    (tmp_path / "memo.md").write_text(fm("attachments/memo.pdf") + "Harbour lanterns were lit at dusk, the memo says.\n",
                                      encoding="utf-8")
    for i in range(5):
        (tmp_path / f"z{i}.md").write_text(f"# Z{i}\n\nunrelated {i}\n", encoding="utf-8")
    assert {h["path"] for h in root.search("harbour lanterns")["hits"]} == {"research.md", "memo.md"}


# ---------------------------------------------------------------------------
# a read of the PDF's own path serves its pages from its parts
# ---------------------------------------------------------------------------

def test_a_page_of_the_pdfs_path_is_read_from_the_part_that_marks_it(root, tmp_path):
    """Once the parts exist the PDF is served from the list beside it, and
    `section="p. 7"` found no heading there (ADR-0181 stage 1: "a read of a
    PDF whose parts exist serves its pages from them"). The reply is the
    part's read of that page: its path, lines and version, and the PDF as
    `source`."""
    stems = write_annals(tmp_path)
    part1 = f"lib/annals/{stems[0]}.md"
    r = root.read("lib/annals.pdf", section="p. 7")
    assert "error" not in r, r
    assert r == root.read(part1, section="p. 7")
    assert (r["path"], r["source"]) == (part1, "lib/annals.pdf") and r["source_state"] in ("current", "stale")
    assert r["text"].startswith("<!-- p. 7 -->\n") and ANSWER in r["text"] and "<!-- p. 8 -->" not in r["text"]
    again = root.read("lib/annals.pdf", section="p. 7", expect_version=r["version"])
    assert "error" not in again and again["text"] == r["text"], "the version is the bytes served"
    ten = root.read("lib/annals.pdf", section="p. 10")
    assert ten["text"].startswith("<!-- p. 10 -->\n") and "p. 100" not in ten["text"], "p. 10 is never p. 100"
    assert root.read("lib/annals.pdf", section="p. 100")["path"] == f"lib/annals/{stems[4]}.md"
    touch(tmp_path / part1, (tmp_path / part1).read_text(encoding="utf-8").replace(ANSWER, "Rewritten."))
    assert root.read("lib/annals.pdf", section="p. 7", expect_version=r["version"])["error"]["code"] == "changed"


def test_the_pdfs_path_with_no_page_serves_the_list_of_its_parts(root, tmp_path):
    """Decided, not left to chance: with no section the PDF's path serves its
    outline, the list beside it, as it did before the parts were pages."""
    stems = write_annals(tmp_path)
    r = root.read("lib/annals.pdf")
    assert (r["path"], r["source"]) == ("lib/annals.md", "lib/annals.pdf")
    assert all(f"[[{s}]]" in r["text"] for s in stems)


def test_a_page_no_part_holds_is_the_unknown_section_error(root, tmp_path):
    """Before the first chapter, past the last, or a book cut before the
    marker existed: the error a read gives for a section it cannot find,
    never a neighbouring page."""
    write_annals(tmp_path)
    for page in ("p. 1", "p. 106", "p. 0"):
        assert root.read("lib/annals.pdf", section=page)["error"]["code"] == "not_found", page
    for name in os.listdir(tmp_path / "lib" / "annals"):  # the same book as cut before ADR-0108's marker
        note = tmp_path / "lib" / "annals" / name
        touch(note, re.sub(r"(?m)^<!-- p\. \d+ -->\n", "", note.read_text(encoding="utf-8")))
    assert root.read("lib/annals.pdf", section="p. 7")["error"]["code"] == "not_found"


def test_a_heading_inside_a_marked_page_is_read_to_that_pages_end(root, tmp_path):
    """Read by its own title a heading inside a page ran on through the pages
    after it to the next heading of its level (ADR-0181, left open by round
    1). The part's own title, above its first marker, is no page's and still
    serves the part to its next heading of that level, as before."""
    (tmp_path / "p.md").write_text(part("book.pdf", {325: "Before.", 326: PAGE_326, 327: "Next page."}), encoding="utf-8")
    inside = root.read("p.md", section="Not a chapter")
    assert inside["text"] == "# Not a chapter\nLast line of page 326.\n", inside["text"]
    (tmp_path / "q.md").write_text(part("book.pdf", {1: "First page.", 2: "Second page."}), encoding="utf-8")
    whole = root.read("q.md", section="Part")
    assert "First page." in whole["text"] and "Second page." in whole["text"]


def test_parts_moved_from_beside_the_list_are_found_once_indexed_and_never_outside_the_root(root, tmp_path, monkeypatch):
    """The list's links are looked for where a cut writes them, with no walk
    of the root (6.6 s a read on 109,304 documents, 2026-11-28); a part a person
    moved elsewhere is found through the index's map once the index has read
    it. A link that leaves the root serves nothing, whatever it holds."""
    from silica_core.config import CONFIG
    vault = tmp_path / "root"  # the root one folder down, so the note outside it is still the test's
    vault.mkdir()
    monkeypatch.setattr(CONFIG, "vault_path", str(vault))
    stems = write_annals(vault)
    (vault / "elsewhere").mkdir()
    (vault / "lib" / "annals" / f"{stems[0]}.md").rename(vault / "elsewhere" / f"{stems[0]}.md")
    assert root.read("lib/annals.pdf", section="p. 7")["error"]["code"] == "not_found", "not met yet"
    root.build_index()
    assert root.read("lib/annals.pdf", section="p. 7")["path"] == f"elsewhere/{stems[0]}.md"
    (tmp_path / "out.md").write_text(fm("lib/annals.pdf") + "<!-- p. 3 -->\nnot this root's page\n", encoding="utf-8")
    listed = vault / "lib" / "annals.md"
    touch(listed, listed.read_text(encoding="utf-8") + "- [[../../out]]\n")  # lib/../../out.md is tmp_path/out.md
    assert root.read("lib/annals.pdf", section="p. 3")["error"]["code"] == "not_found"


def test_an_index_of_0_13_searched_here_replies_as_a_fresh_build(root, tmp_path, monkeypatch):
    """0.13.0 embedded the list of parts as any note. Upgraded, its vectors
    must not go on ranking its book: the reply, scores and the dense leg's
    count of documents included, is the one a build by this code gives. Kept,
    they put the book third in `documents` where a fresh build has it fifth.
    The incremental embed is the one a start's warm-up runs, as in r7."""
    from silica_core import embeddings
    write_annals(tmp_path)
    _fake_vectors(monkeypatch, ("harbour", "lanterns", "ledgers"))
    with monkeypatch.context() as old:  # 0.13.0: no marker opens a section, and the list is a note
        old.setattr(root, "_page_marks", lambda text: [])
        old.setattr(root, "_lists_parts", lambda rel, text: False)
        assert "error" not in root.build_index(embed=True)
        _as_left_by_an_old_process(root, tmp_path)
    _as_built_by_0_13(tmp_path)
    older = tmp_path / ".idx" / "embed.json"  # its one name for any model's vectors
    embeddings._rows_path().rename(older.with_suffix(".q8"))
    embeddings._meta_path().rename(older)
    embeddings._CACHE = None
    before = older.read_bytes()
    assert "lib/annals.md" in orjson.loads(before)["docs"], "as 0.13.0 left it"
    assert "error" not in root.build_index(embed=True)
    assert older.read_bytes() == before
    upgraded = [root.search(q) for q in ANNALS_QUERIES]
    shutil.rmtree(tmp_path / ".idx")
    root._section_cache.clear()
    monkeypatch.setattr(embeddings, "_CACHE", None)
    assert "error" not in root.build_index(embed=True)
    fresh = [root.search(q) for q in ANNALS_QUERIES]
    assert [{k: v for k, v in r.items() if k != "index"} for r in upgraded] == \
        [{k: v for k, v in r.items() if k != "index"} for r in fresh]
