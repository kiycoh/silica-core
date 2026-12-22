# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""ADR-0181: a document's sections are tokenized once per version of it, not
once per process or per query. On 151 PDFs (90 million characters) one search
took 29 to 80 s on every query, 183.7 s of 189 s in `_tokens` called from
`_sections_of`, because one pool was larger than the in-memory cache and a
fresh process tokenized again in any case (profiled 2026-11-28). The terms are
kept beside the index, one entry a document, and a reply is the same whether
the entry is absent, just written or loaded by a new process."""
from __future__ import annotations

import gzip
import os
import shutil

import orjson
import pytest

from tests.test_code_search import SRC
from tests.test_parts_by_source import ANNALS_QUERIES, _fake_vectors, write_annals


@pytest.fixture
def root(tmp_path, monkeypatch):
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    import silica_core.core as core
    core._section_cache.clear()
    return core


def entries(tmp_path) -> list[str]:
    folder = tmp_path / ".idx" / "sections"
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def spy_tokens(root, monkeypatch) -> list[str]:
    seen: list[str] = []
    real = root._tokens
    monkeypatch.setattr(root, "_tokens", lambda text: seen.append(text) or real(text))
    return seen


def sections(root, rel: str) -> list[tuple]:
    """`_sections_of` with the Counter's type and order made visible, which
    `==` on two Counters would not compare."""
    text, secs = root._sections_of(rel)
    return [text] + [(off, part, type(tf), list(tf.items()), dl, title) for off, part, tf, dl, title in secs]


def notes_corpus(tmp_path, monkeypatch) -> tuple[list[str], list[str]]:
    (tmp_path / "a.md").write_text("---\ntags: [river]\n---\nThe preamble names the river.\n\n# Floods\n\n"
                                   "The river rose in spring and the références were lost.\n\n## Dams\n\n"
                                   "Città builders closed the valley with a dam of stone.\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("# Ledgers\n\nThe scribes kept ledgers of grain and salt by the river.\n",
                                   encoding="utf-8")
    (tmp_path / "c.txt").write_text("plain text with no heading about the valley and its dam\n", encoding="utf-8")
    return ["river dam", "ledgers of grain", "références città"], ["a.md", "b.md", "c.txt"]


def pdf_corpus(tmp_path, monkeypatch) -> tuple[list[str], list[str]]:
    from tests.doc_factory import pdf_bytes
    (tmp_path / "book.pdf").write_bytes(pdf_bytes(["The council met at dawn by the river.",
                                                   "Votes were cast by every elder present.",
                                                   "", "The harbour lanterns guided the boats home."]))
    (tmp_path / "n.md").write_text("# Council\n\nA note on how the council votes.\n", encoding="utf-8")
    return ["council votes", "harbour lanterns boats"], ["book.pdf", "n.md"]


def parts_corpus(tmp_path, monkeypatch) -> tuple[list[str], list[str]]:
    stems = write_annals(tmp_path)
    rels = [f"lib/annals/{s}.md" for s in stems] + ["lib/annals.md", "n0.md", "z0.md"]
    return ANNALS_QUERIES, rels


def code_corpus(tmp_path, monkeypatch) -> tuple[list[str], list[str]]:
    from silica_core.config import CONFIG
    monkeypatch.setattr(CONFIG, "index_code", True)
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "store.py").write_text(SRC, encoding="utf-8")
    (tmp_path / "pkg" / "conf.toml").write_text("[store]\nroot = \"/tmp\"\nlimit = 5\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("# Profiles\n\nA user profile is fetched by id from the store.\n",
                                       encoding="utf-8")
    return ["getUserProfile", "fetch a user profile by id", "store limit"], ["pkg/store.py", "pkg/conf.toml",
                                                                              "notes.md"]


CORPORA = {"notes": notes_corpus, "pdf": pdf_corpus, "parts": parts_corpus, "code": code_corpus}


def replies(root, queries: list[str], rels: list[str]) -> tuple[bytes, list]:
    """Every search and a read of every hit's section, as the bytes a client
    gets, then every document's sections and embedded units: what the
    persisted terms could change."""
    out: list = []
    for q in queries:
        r = root.search(q)
        out.append(r)
        out.extend(root.read(h["path"], section=h["section"]) for h in r["hits"])
    return orjson.dumps(out), [(sections(root, rel), root._embed_units(rel)) for rel in rels]


@pytest.mark.parametrize("corpus", CORPORA)
def test_replies_are_the_same_with_the_terms_absent_written_and_loaded(root, tmp_path, monkeypatch, corpus):
    """An index built before this change (no entries) needs no rebuild: the
    first search writes them, and a new process reads them instead of
    tokenizing, with the same replies byte for byte."""
    queries, rels = CORPORA[corpus](tmp_path, monkeypatch)
    root.build_index()
    shutil.rmtree(tmp_path / ".idx" / "sections", ignore_errors=True)  # as an index from before left it
    root._section_cache.clear()
    absent = replies(root, queries, rels)
    assert orjson.loads(absent[0])[0]["hits"], "the corpus answers its first query"
    for rel in rels:
        stored = orjson.loads(gzip.decompress(root._sections_file(rel).read_bytes()))
        assert stored["key"][0] == rel, "one entry a document, plain JSON that names it"
    written = replies(root, queries, rels)
    root._section_cache.clear()  # a new process
    seen = spy_tokens(root, monkeypatch)
    loaded = replies(root, queries, rels)
    assert set(seen) <= set(queries), "no section was tokenized again"
    assert absent[0] == written[0] == loaded[0]
    assert absent[1] == written[1] == loaded[1]
    for (text, *secs), _units in loaded[1]:
        assert all(text[off:off + len(part)] == part for off, part, *_rest in secs), "every part is its slice"


def test_a_part_under_three_tokens_stays_dropped_when_loaded(root, tmp_path, monkeypatch):
    queries, rels = parts_corpus(tmp_path, monkeypatch)
    text = (tmp_path / rels[0]).read_text(encoding="utf-8")
    first = [s[-1] for s in sections(root, rels[0])[1:]]
    root._section_cache.clear()
    assert [s[-1] for s in sections(root, rels[0])[1:]] == first
    assert text.startswith("---") and "# The Harbour of Lanterns" in text and first[0] == "p. 6", \
        "the bare heading (harbour, lanterns) is no section, on disk as in memory"
    assert sections(root, "lib/annals.md")[1:] == [], "a list of parts has no section, loaded or not"


def fresh(root, tmp_path, rel: str) -> list[tuple]:
    """What `_sections_of` gives with no entry and nothing in memory."""
    shutil.rmtree(tmp_path / ".idx" / "sections", ignore_errors=True)
    root._section_cache.clear()
    out = sections(root, rel)
    root._section_cache.clear()
    return out


def keep_mtime(path, text: str) -> None:
    st = path.stat()
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


@pytest.mark.parametrize("change", ["mtime", "text, same mtime", "same length, same mtime", "tokenizer", "rules",
                                    "kind"])
def test_an_entry_whose_key_differs_is_never_served(root, tmp_path, monkeypatch, change):
    from silica_core.config import CONFIG
    monkeypatch.setattr(CONFIG, "index_code", True)
    doc = tmp_path / "doc.py"
    doc.write_text("# Floods\n\ndef river():\n    return 'the river rose'\n", encoding="utf-8")
    sections(root, "doc.py")
    root._section_cache.clear()
    if change == "mtime":
        st = doc.stat()
        os.utime(doc, (st.st_atime, st.st_mtime + 10))
    elif change == "text, same mtime":
        keep_mtime(doc, "# Floods\n\ndef river():\n    return 'the valley flooded twice'\n")
    elif change == "same length, same mtime":
        keep_mtime(doc, "# Floods\n\ndef river():\n    return 'the creek rose'\n")
    elif change == "tokenizer":
        monkeypatch.setattr(root, "TOKENIZER_VERSION", root.TOKENIZER_VERSION + 1)
    elif change == "rules":
        monkeypatch.setattr(root, "_SECTION_RULES", root._SECTION_RULES + 1)
    else:  # the same file read as a note once the code lane is off
        monkeypatch.setattr(CONFIG, "index_code", False)
    seen = spy_tokens(root, monkeypatch)
    got = sections(root, "doc.py")
    assert seen, "computed again"
    assert got == fresh(root, tmp_path, "doc.py")


def _damage(root, tmp_path, how: str) -> None:
    entry = root._sections_file("a.md")
    raw = entry.read_bytes()
    if how == "truncated":
        entry.write_bytes(raw[: len(raw) // 2])
    elif how == "garbage":
        entry.write_bytes(b"\x00\x01 not gzip, not json")
    elif how == "not an object":
        entry.write_bytes(gzip.compress(orjson.dumps([1, 2, 3])))
    elif how == "wrong shape, right key":
        data = orjson.loads(gzip.decompress(raw))
        data["secs"] = [[0, 5, "Floods", ["river", "river"]]]
        entry.write_bytes(gzip.compress(orjson.dumps(data)))
    else:  # another document's entry copied over this one's
        shutil.copyfile(root._sections_file("b.md"), entry)


@pytest.mark.parametrize("how", ["truncated", "garbage", "not an object", "wrong shape, right key", "another document's"])
def test_a_damaged_entry_is_computed_again_and_overwritten(root, tmp_path, monkeypatch, how):
    (tmp_path / "a.md").write_text("# Floods\n\nThe river rose in spring.\n\n# Dams\n\nThe dam held.\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("# Ledgers\n\nGrain and salt.\n", encoding="utf-8")
    want = fresh(root, tmp_path, "a.md")
    sections(root, "b.md")
    sections(root, "a.md")
    root._section_cache.clear()
    _damage(root, tmp_path, how)
    assert sections(root, "a.md") == want
    root._section_cache.clear()
    seen = spy_tokens(root, monkeypatch)
    assert sections(root, "a.md") == want and not seen, "the entry was written again, whole"


def test_an_entry_goes_with_its_document_and_a_rebuild_drops_them_all(root, tmp_path):
    for name in "abc":
        (tmp_path / f"{name}.md").write_text(f"# {name}\n\nthe river and the dam of {name}\n", encoding="utf-8")
    root.build_index()
    for name in "abc":
        sections(root, f"{name}.md")
    assert len(entries(tmp_path)) == 3
    (tmp_path / "b.md").unlink()
    root.build_index()
    assert entries(tmp_path) == sorted(root._sections_file(f"{n}.md").name for n in "ac")
    path = tmp_path / "a.md"
    path.write_text("# a\n\nrewritten, the river and the dam\n", encoding="utf-8")
    os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 10))
    assert "rewritten" in sections(root, "a.md")[0]
    assert len(entries(tmp_path)) == 2, "overwritten, not added"
    root.build_index(rebuild=True)
    assert entries(tmp_path) == []


def test_a_build_that_embeds_writes_the_entries(root, tmp_path, monkeypatch):
    _fake_vectors(monkeypatch, ("river", "dam"))
    for name in "ab":
        (tmp_path / f"{name}.md").write_text(f"# {name}\n\nthe river and the dam of {name}\n", encoding="utf-8")
    assert "error" not in root.build_index(embed=True)
    assert len(entries(tmp_path)) == 2
    root._section_cache.clear()
    seen = spy_tokens(root, monkeypatch)
    sections(root, "a.md")
    assert not seen


def test_an_index_folder_that_cannot_hold_entries_changes_nothing(root, tmp_path):
    """A read-only or vanished folder (a rebuild in another process removes
    it) must not turn into an OSError: `_search` and `_embed_units` read that
    as a document gone and would drop it without a word."""
    (tmp_path / "a.md").write_text("# Floods\n\nThe river rose in spring.\n", encoding="utf-8")
    want = fresh(root, tmp_path, "a.md")
    shutil.rmtree(tmp_path / ".idx" / "sections")
    (tmp_path / ".idx" / "sections").write_text("a file where the folder goes", encoding="utf-8")
    assert sections(root, "a.md") == want
    root._section_cache.clear()
    assert root.search("river spring")["hits"][0]["path"] == "a.md"


def test_a_part_that_is_not_its_slice_of_the_text_is_never_stored(root, tmp_path, monkeypatch):
    """A load rebuilds each part as `text[off:off + length]`, so a rule that
    ever yields anything else must leave its document uncached."""
    from silica_core.config import CONFIG
    monkeypatch.setattr(CONFIG, "index_code", True)
    (tmp_path / "doc.py").write_text("def river():\n    return 1\n", encoding="utf-8")
    monkeypatch.setattr(root, "_code_units", lambda rel, text: [(0, "def river(): rewritten", "river")])
    assert sections(root, "doc.py")[1][1] == "def river(): rewritten"
    assert entries(tmp_path) == []


def test_keeping_the_sections_of_a_document_does_not_wait_for_the_disk(root, tmp_path, monkeypatch):
    """On a busy disk one wait a document was half of a first index: 51 s against
    23 on 2,964 files (2026-12-22). An entry that a power cut tears is made
    again (above); the index's own files still wait."""
    from silica_core.kernel.recall import paths

    waits: list[int] = []
    monkeypatch.setattr(paths.os, "fsync", waits.append)
    (tmp_path / "a.md").write_text("# a\n\nthe river and the dam\n", encoding="utf-8")
    sections(root, "a.md")
    assert len(entries(tmp_path)) == 1 and waits == []
    root.build_index()
    assert waits
