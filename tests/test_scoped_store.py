def _store(tmp_path, docs: dict[str, str]):
    from silica_core.kernel.recall.lexical import LexicalStore
    s = LexicalStore(tmp_path / "x.json")
    for p, body in docs.items():
        s.upsert(p, p, body)
    return s

DOCS = {"a/one.md": "memtable compaction leveled", "a/two.md": "memtable flush",
        "b/three.md": "compaction rossi tiered", "b/four.md": "rossetti appeal " + "filler " * 20,
        "a/one.md#10": "memtable unit"}   # a code unit key: path#offset

def test_a_scoped_view_counts_like_a_store_of_only_its_documents(tmp_path):
    full = _store(tmp_path, DOCS)
    alone = _store(tmp_path / "alone", {k: v for k, v in DOCS.items() if k.startswith("a/")})
    view = full.within(lambda key: key.startswith("a/"))
    terms = {"memtable", "compaction", "rossi", "flush"}
    assert len(view) == len(alone) == 3
    assert view.idf(terms) == alone.idf(terms)          # rossi: None in scope
    assert view.query_idf(terms) == alone.query_idf(terms)
    assert view.bm25("compaction memtable") == alone.bm25("compaction memtable")
    assert sorted(view.paths()) == sorted(alone.paths())
    assert view.paths_with("compaction") == ["a/one.md"]
    assert view.paths_with("memtable") == ["a/one.md", "a/two.md", "a/one.md#10"]
    # b/four.md is long, so the scope's mean length differs from the store's;
    # a bm25 taking avgdl from the full store would no longer equal `alone`.
    assert sum(full._len.values()) / len(full) != sum(alone._len.values()) / len(alone)
    assert dict((p, s) for p, s, _ in view.bm25("memtable")) != dict(
        (p, s) for p, s, _ in full.bm25("memtable") if p in view.paths())

def test_near_offers_only_words_the_scope_holds(tmp_path):
    view = _store(tmp_path, DOCS).within(lambda key: key.startswith("a/"))
    assert view.near("rosi") == []                      # rossi, rossetti live in b/ only

def test_an_empty_scope_is_an_empty_store(tmp_path):
    view = _store(tmp_path, DOCS).within(lambda key: False)
    assert len(view) == 0 and view.bm25("memtable") == [] and view.idf({"memtable"}) == {"memtable": None}

def test_a_view_of_everything_answers_like_the_store(tmp_path):
    full = _store(tmp_path, DOCS)
    view = full.within(lambda key: True)
    terms = {"memtable", "compaction", "rossi", "flush"}
    assert view.idf(terms) == full.idf(terms)
    assert view.query_idf(terms) == full.query_idf(terms)
    assert view.bm25("compaction rossi") == full.bm25("compaction rossi")
    assert view.near("rosi") == full.near("rosi")
