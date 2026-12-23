# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""The dense leg, section by section: a paraphrase lands on the passage, a
changed file's vectors are ignored, text leaves the machine only with
consent; and `queries`, several groups fused by rank."""
from __future__ import annotations

import os
import re

import pytest

from silica_core.embeddings import embed_texts as _real_embed_texts  # `root` puts a fake in its place

# A bag-of-words embedder over a synonym-folded vocabulary: cosine is high
# between texts that say the same thing in different words, which is the
# one property of a real embedder the search relies on.
_SYN = {"car": "auto", "cars": "auto", "automobile": "auto", "vehicle": "auto", "dog": "canine", "hound": "canine"}
_VOCAB = ["auto", "canine", "engine", "wheels", "compaction", "memtable", "barks"]


def fake_embed(texts):
    out = []
    for t in texts:
        toks = [_SYN.get(w, w) for w in re.findall(r"\w+", t.lower())]
        out.append([float(toks.count(w)) for w in _VOCAB])
    return out


@pytest.fixture
def root(tmp_path, monkeypatch):
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths
    from silica_core import embeddings

    (tmp_path / "a.md").write_text("# Cars\n\n## Engines\n\nAn automobile has an engine.\n\n## Wheels\n\nA vehicle rolls on wheels.\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("# Dogs\n\n## Breeds\n\nA hound barks at night.\n", encoding="utf-8")
    (tmp_path / "c.md").write_text("# LSM\n\n## Compaction\n\ncompaction merges memtable runs\n", encoding="utf-8")
    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(CONFIG, "embedding_base_url", "http://localhost:9/v1")  # loopback: nothing leaves
    monkeypatch.setattr(CONFIG, "embedding_model", "fake")
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    monkeypatch.setattr(embeddings, "embed_texts", fake_embed)
    monkeypatch.setattr(embeddings, "_CACHE", None)
    import silica_core.core as core
    core._section_cache.clear()
    return core


def test_a_paraphrase_lands_on_the_section_not_the_opening(root):
    assert root.search("car")["dense"]["state"] == "no_vectors"
    built = root.build_index(embed=True)
    assert built["embeddings"] == {"docs": 3, "sections": 4, "embedded": 4, "model": "fake"}  # the `# Cars` preamble is too short to embed
    r = root.search("car")
    assert r["terms_absent"] == ["car"], "the lexical leg has nothing"
    assert r["dense"] == {"state": "ready", "docs": 3}
    top = r["hits"][0]
    assert top["path"] == "a.md" and top["section"] in {"Engines", "Wheels"} and top["matched_terms"] == []
    assert top["coverage"] == 0 and top["dense"] > 0.5 and top["score"] == 0
    assert r["documents"][0]["path"] == "a.md" and r["documents"][0]["dense"] == top["dense"]
    both = root.search("compaction")["hits"][0]
    assert both["path"] == "c.md" and both["matched_terms"] == ["compaction"] and both["dense"] > 0.5


def test_a_changed_file_keeps_no_vectors(root, tmp_path):
    root.build_index(embed=True)
    a = tmp_path / "a.md"
    a.write_text("# Cars\n\n## Engines\n\nRewritten without the word.\n", encoding="utf-8")
    os.utime(a, (a.stat().st_atime, a.stat().st_mtime + 10))
    r = root.search("car")
    assert r["index"]["state"] == "ready", "the lexical index refreshed inline"
    assert r["dense"] == {"state": "ready", "docs": 2}, "the changed document is not among the covered"
    assert not any(h["path"] == "a.md" for h in r["hits"]), "stale vectors describe text that is gone"
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 1, "only the changed document is re-embedded"


def test_text_leaves_the_machine_only_with_consent(root, monkeypatch):
    from silica_core.config import CONFIG
    monkeypatch.setattr(CONFIG, "embedding_base_url", "https://api.example.com/v1")
    r = root.build_index(embed=True)
    assert r["error"]["code"] == "consent_required" and "api.example.com" in r["error"]["hint"]
    assert r["docs"] == 3, "the lexical index was still built"
    assert root.build_index(embed=True, allow_remote=True)["embeddings"]["docs"] == 3
    assert "error" not in root.build_index(embed=True), "granted once, remembered"
    assert root.search("car")["hits"][0]["path"] == "a.md"
    monkeypatch.setattr(CONFIG, "embedding_base_url", "https://other.example.net/v1")
    r = root.search("car")
    assert r["dense"]["state"] == "consent_required" and "other.example.net" in r["dense"]["hint"]
    assert r["hits"] == [], "lexical only, and `car` is a word the corpus never contains"


def test_a_failing_endpoint_leaves_the_search_lexical(root, monkeypatch):
    from silica_core import embeddings
    root.build_index(embed=True)

    def refused(texts):
        raise RuntimeError("connection refused")
    monkeypatch.setattr(embeddings, "embed_texts", refused)
    r = root.search("compaction")
    assert r["dense"]["state"] == "failed" and "connection refused" in r["dense"]["hint"]
    assert r["hits"][0]["path"] == "c.md" and "dense" not in r["hits"][0], "the lexical hit, on its own"


def test_query_groups_fuse_by_rank(root):
    r = root.search("memtable", queries=["hound"])
    assert r["queries"] == ["hound"] and r["candidates"] == 2
    assert {h["path"] for h in r["hits"]} == {"b.md", "c.md"}
    assert sorted(r["hits"], key=lambda h: h["path"])[0]["matched_terms"] == ["hound"]
    assert r["terms_absent"] == []
    one = root.search("memtable hound")
    assert {h["path"] for h in one["hits"]} == {"b.md", "c.md"}, "one group with both words finds both too"
    assert "queries" not in one


def test_the_store_is_read_once_while_unchanged(root):
    from silica_core import embeddings
    root.build_index(embed=True)
    first = embeddings.load()
    assert first is not None and embeddings.load()[1] is first[1]


def test_pure_python_and_numpy_dot_products_agree(root, monkeypatch):
    import sys
    from silica_core import embeddings
    root.build_index(embed=True)
    with_numpy = root.search("car")["hits"]
    monkeypatch.setitem(sys.modules, "numpy", None)  # `import numpy` now raises ImportError
    monkeypatch.setattr(embeddings, "_CACHE", None)
    without = root.search("car")["hits"]
    assert [(h["path"], h["section"], h["dense"]) for h in with_numpy] == [(h["path"], h["section"], h["dense"]) for h in without]


def test_cli_also_adds_a_query_group(root, tmp_path, capsys):
    import json
    from silica_core.cli import main
    assert main(["--vault", str(tmp_path), "search", "memtable", "--also", "hound", "-k", "5"]) == 0
    r = json.loads(capsys.readouterr().out)
    assert r["queries"] == ["hound"] and {h["path"] for h in r["hits"]} == {"b.md", "c.md"}


def test_prefixes_reach_the_embedder_on_both_sides(root, monkeypatch):
    """nomic-embed-text wants `search_document: ` on what is indexed and
    `search_query: ` on the question (its card says the prefix must be
    there); potion and qwen3 want neither, so both are empty by default and
    named per model. A changed document prefix means the stored vectors
    describe other text: they are rebuilt."""
    from silica_core.config import CONFIG
    from silica_core import embeddings

    seen: list[str] = []

    def spy(texts):
        seen.extend(texts)
        return fake_embed(texts)

    monkeypatch.setattr(embeddings, "embed_texts", spy)
    monkeypatch.setattr(CONFIG, "embedding_doc_prefix", "search_document: ")
    monkeypatch.setattr(CONFIG, "embedding_query_prefix", "search_query: ")
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 4
    assert seen and all(t.startswith("search_document: ") for t in seen)
    assert sorted(t.split(" › ")[0] for t in seen) == ["search_document: a", "search_document: a", "search_document: b", "search_document: c"]
    seen.clear()
    assert root.search("car")["hits"][0]["path"] == "a.md"
    assert seen == ["search_query: car"]
    # the same files under another document prefix are embedded again
    monkeypatch.setattr(CONFIG, "embedding_doc_prefix", "")
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 4
    # and until then, a store built under another model or prefix is not served
    monkeypatch.setattr(CONFIG, "embedding_doc_prefix", "passage: ")
    assert root.search("car")["dense"] == {"state": "no_vectors", "hint": "run `silica-core index --embed`"}
    monkeypatch.setattr(CONFIG, "embedding_doc_prefix", "")
    monkeypatch.setattr(CONFIG, "embedding_model", "other")
    assert root.search("car")["dense"]["state"] == "no_vectors"


def test_an_unchanged_build_rewrites_nothing(root, tmp_path):
    root.build_index(embed=True)
    from silica_core import embeddings
    files = [embeddings._rows_path(), embeddings._meta_path()]
    before = [f.stat().st_mtime_ns for f in files]
    assert root.build_index(embed=True)["embeddings"] == {"docs": 3, "sections": 4, "embedded": 0, "model": "fake"}
    assert [f.stat().st_mtime_ns for f in files] == before


def test_rows_are_int8_and_a_float32_store_converts_without_re_embedding(root, tmp_path, monkeypatch):
    """The rows are one float32 scale and dim int8 codes each. A store written
    before 2026-10-27 (float32 rows in embed.f32) still serves, and the next
    build writes them as int8 from the stored rows, not from the embedder."""
    from array import array
    import orjson
    from silica_core import embeddings
    root.build_index(embed=True)
    idx = tmp_path / ".idx"
    made = embeddings._meta_path(), embeddings._rows_path()
    meta = orjson.loads(made[0].read_bytes())
    n, dim = meta["rows"], meta["dim"]
    assert made[1].stat().st_size == n * (4 + dim)
    hits = [(h["path"], h["section"], h["dense"]) for h in root.search("car")["hits"]]
    _meta, rows = embeddings.load()
    legacy = array("f", [rows.scales[i] * c for i in range(n) for c in rows.codes[i * dim:(i + 1) * dim]])
    (idx / "embed.f32").write_bytes(legacy.tobytes())
    for file in made:
        file.unlink()
    meta.pop("codes")
    (idx / "embed.json").write_bytes(orjson.dumps(meta))
    monkeypatch.setattr(embeddings, "_CACHE", None)
    assert [(h["path"], h["section"], h["dense"]) for h in root.search("car")["hits"]] == hits
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: pytest.fail(f"re-embedded {len(texts)} sections"))
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 0
    assert all(file.exists() for file in made) and (idx / "embed.f32").read_bytes() == legacy.tobytes()


def test_numpy_and_pure_python_quantize_to_the_same_bytes(monkeypatch):
    import random
    import sys
    from silica_core import embeddings
    rng = random.Random(0)
    vecs = [[rng.gauss(0, 1) for _ in range(64)] for _ in range(50)] + [[0.0] * 64, [0.5] * 64]
    with_numpy = embeddings._quantize(vecs)
    monkeypatch.setitem(sys.modules, "numpy", None)
    assert embeddings._quantize(vecs) == with_numpy


@pytest.mark.parametrize("save_s, saved_before_failure", [(0.0, 1), (3600.0, 0)])
def test_a_build_the_embedder_stops_keeps_what_it_embedded_and_the_next_does_the_rest(
        root, tmp_path, monkeypatch, save_s, saved_before_failure):
    """A library's first build is hours: one that saved only at its end lost
    them all to a closed app or one refused request (2026-11-08). Saved on
    the way (save_s 0), and on the failure itself when no save came due."""
    import orjson
    from silica_core import embeddings
    monkeypatch.setattr(embeddings, "_BATCH", 1)  # one request per document
    monkeypatch.setattr(embeddings, "_SAVE_S", save_s)
    meta = embeddings._meta_path()
    calls: list[int] = []
    on_disk_at_failure: list[int] = []

    def flaky(texts):
        calls.append(len(texts))
        if len(calls) == 2:
            on_disk_at_failure.append(len(orjson.loads(meta.read_bytes())["docs"]) if meta.exists() else 0)
            raise RuntimeError("Context size has been exceeded")
        return fake_embed(texts)

    monkeypatch.setattr(embeddings, "embed_texts", flaky)
    assert root.build_index(embed=True)["error"]["code"] == "bad_argument"
    assert on_disk_at_failure == [saved_before_failure]
    assert len(orjson.loads(meta.read_bytes())["docs"]) == 1, "the failure itself saved the document before it"
    first = calls[0]
    calls.clear()
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: calls.append(len(texts)) or fake_embed(texts))
    assert root.build_index(embed=True)["embeddings"] == {"docs": 3, "sections": 4, "embedded": 4 - first, "model": "fake"}
    assert sum(calls) == 4 - first
    assert root.search("car")["hits"][0]["path"] == "a.md"


def test_a_refresh_reads_only_the_documents_it_embeds(root, tmp_path, monkeypatch):
    """Reading every section to learn nothing changed cost 68 s and 957 MB on
    131 books at each start (2026-11-08)."""
    root.build_index(embed=True)
    read: list[str] = []
    real = root._sections_of
    monkeypatch.setattr(root, "_sections_of", lambda rel: read.append(rel) or real(rel))
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 0 and read == []
    b = tmp_path / "b.md"
    b.write_text("# Dogs\n\n## Breeds\n\nA hound barks at dawn.\n", encoding="utf-8")
    os.utime(b, (b.stat().st_atime, b.stat().st_mtime + 10))
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 1 and read == ["b.md"]


def test_a_build_reports_its_progress_reading_then_embedding(root):
    seen: list[tuple[str, int, int]] = []
    root.build_index(embed=True, progress=lambda *a: seen.append(a))
    index = [s for s in seen if s[0] == "index"]
    vectors = [s for s in seen if s[0] == "vectors"]
    assert index[0] == ("index", 0, 3) and index[-1] == ("index", 3, 3)
    assert vectors == [("vectors", 0, 3), ("vectors", 1, 3), ("vectors", 2, 3), ("vectors", 3, 3)]
    assert seen.index(index[-1]) < seen.index(vectors[0])


def test_a_build_stays_on_its_root_when_the_app_switches_vault_under_it(root, tmp_path, tmp_path_factory, monkeypatch):
    """An app that switches vaults in its own process moves CONFIG under a
    build of hours; every save of it read CONFIG again (2026-11-08)."""
    from pathlib import Path
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths
    other = tmp_path_factory.mktemp("other-vault")
    (other / "z.md").write_text("# Z\n\n## Zed\n\nnothing about cars here at all\n", encoding="utf-8")
    monkeypatch.setattr(paths, "index_dir_for", lambda vault: tmp_path.parent / f"idx-{Path(vault).name}")

    def switch(stage, done, total):
        if (stage, done) == ("vectors", 1):
            CONFIG.vault_path = str(other)

    built = root.build_index(embed=True, progress=switch)

    assert built["embeddings"]["docs"] == 3
    assert list((tmp_path.parent / f"idx-{tmp_path.name}").glob("embed-*.json"))
    assert not (tmp_path.parent / f"idx-{other.name}").exists(), "nothing of the old vault in the new one's folder"
    assert root.search("car")["dense"]["state"] == "no_vectors", "the new vault is served as its own"


def _as_0_14_1_left_it(core, *, with_pdf: bool):
    """The index and the vectors as that version wrote them: an older
    tokenizer in one, nothing about the pages of a PDF in the other."""
    import json

    from silica_core import embeddings
    meta = core._load_meta()
    meta["tokenizer"] -= 1
    core._paths.atomic_write_bytes(core._meta_path(), json.dumps(meta).encode())
    vectors = json.loads(embeddings._meta_path().read_text())
    del vectors["pdf_pages"]
    if with_pdf:  # a.md's rows, under the name of a PDF
        vectors["docs"]["book.pdf"] = vectors["docs"].pop("a.md")
    embeddings._meta_path().write_text(json.dumps(vectors))


def test_an_index_built_again_for_its_words_keeps_the_vectors(root, monkeypatch):
    """`index --embed` after an update embedded everything again: 67 minutes of
    GPU for 100,000 passages whose text had not changed (2026-12-13)."""
    from silica_core import embeddings
    root.build_index(embed=True)
    _as_0_14_1_left_it(root, with_pdf=False)
    asked = []
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: asked.extend(texts) or fake_embed(texts))
    built = root.build_index(embed=True)
    assert built["changed"] == 3 and built["embeddings"]["embedded"] == 0 and asked == []
    assert root.search("car")["hits"][0]["path"] == "a.md"
    assert root.build_index(rebuild=True, embed=True)["embeddings"]["embedded"] == 4, "asked for, it embeds again"


def test_vectors_of_pdf_pages_cut_in_the_wrong_place_are_not_served_and_are_made_again(root, monkeypatch):
    from silica_core import embeddings
    root.build_index(embed=True)
    _as_0_14_1_left_it(root, with_pdf=True)
    root.build_index()
    meta, _rows = embeddings.load()
    assert set(meta["docs"]) == {"b.md", "c.md"}
    leg = root.search("hound")["dense"]
    assert leg["state"] == "ready" and leg["docs"] == 2 and "1 PDF" in leg["hint"] and "index --embed" in leg["hint"]

    secs = [(0, "book › p. 1\nAn automobile has an engine.")]
    units = [(rel, d["mtime"], lambda: pytest.fail("a note embedded again")) for rel, d in meta["docs"].items()]
    assert embeddings.build([*units, ("book.pdf", 1.0, secs)])["embedded"] == 1
    meta, _rows = embeddings.load()
    assert "book.pdf" in meta["docs"] and not meta.get("stale_pdfs")
    assert embeddings.build([*units, ("book.pdf", 1.0, secs)])["embedded"] == 0


def test_two_programs_that_read_a_pdf_differently_share_its_vectors(root, tmp_path, monkeypatch):
    """The vectors were named by where a page starts in the text, and silica-agent reads a PDF's text with a reader of its
    own: of the 18,167 pages of a vault it had embedded, the plugin found 390 by meaning (2026-12-13)."""
    from tests.doc_factory import pdf_bytes

    class Wordier:
        name = "wordier/1"

        def __call__(self, full):
            return ["compaction merges memtable runs, and says so at greater length", "An automobile has an engine and wheels."]

    (tmp_path / "a.md").unlink()
    (tmp_path / "book.pdf").write_bytes(pdf_bytes(["compaction merges memtable runs", "An automobile has an engine and wheels."]))
    monkeypatch.setattr(root, "_PDF_READER", None)
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 4
    first = root.search("car")["hits"][0]
    assert (first["path"], first["section"]) == ("book.pdf", "p. 2") and first["dense"] > 0.5

    monkeypatch.setattr(root, "_PDF_READER", Wordier())
    root._section_cache.clear()
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 0
    other = root.search("car")["hits"][0]
    assert (other["path"], other["section"], other.get("dense")) == ("book.pdf", "p. 2", first["dense"])


@pytest.mark.parametrize("vector", ["[0.5, NaN]", "[0.5, Infinity]", "[0.5, null]", "[null, null]"])
def test_a_vector_that_is_not_numbers_is_no_vector(vector):
    """EmbeddingGemma 2 served by PyTorch in float16 answered NaN for 1,274 of 24,989 sections. They went into the store,
    and the cosines they gave put every search out of order: MRR 0.71 instead of 0.87, and not a word about it
    (2026-12-13). llama-server's JSON has no NaN and writes `null`."""
    import httpx

    from silica_core import embeddings
    reply = '{"data": [{"index": 0, "embedding": [0.5, 0.5]}, {"index": 1, "embedding": %s}]}' % vector
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, text=reply))) as client:
        assert embeddings._post(client, "http://localhost:9/v1", ["a", "b"]) == [[0.5, 0.5], None]


def _none_for(word):
    """An embedder with no vector for the texts that hold `word`."""
    return lambda texts: [None if word in text else vec for text, vec in zip(texts, fake_embed(texts))]


def test_a_text_without_a_vector_takes_nobody_with_it_and_is_counted(root, monkeypatch):
    """One ended the build, and every build after it, at the same batch: what came later never had a vector."""
    from silica_core import embeddings

    monkeypatch.setattr(embeddings, "_BATCH", 1)
    monkeypatch.setattr(embeddings, "embed_texts", _none_for("automobile"))
    built = root.build_index(embed=True)["embeddings"]
    assert (built["docs"], built["sections"], built["no_vector"]) == (3, 3, 1)
    leg = root.search("hound")["dense"]
    assert leg["state"] == "ready" and leg["docs"] == 3
    assert "1 section" in leg["hint"] and "not numbers" in leg["hint"] and "float16" in leg["hint"]
    assert root.search("automobile")["hits"][0]["section"] == "Engines", "its words still find it"

    from silica_core.config import CONFIG
    from silica_core.onboarding.checks import check_embeddings
    said = check_embeddings(CONFIG)
    assert said.status == "warn" and "1 section" in said.detail and "index --embed --rebuild" in said.hint

    # asked once a version of the file, not at every build
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: pytest.fail(f"asked again: {texts}"))
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 0
    monkeypatch.setattr(embeddings, "embed_texts", fake_embed)
    assert "no_vector" not in root.build_index(rebuild=True, embed=True)["embeddings"]
    assert "hint" not in root.search("hound")["dense"]


def test_a_document_with_no_vector_at_all_is_not_asked_again_either(root, monkeypatch):
    from silica_core import embeddings

    monkeypatch.setattr(embeddings, "_BATCH", 1)
    monkeypatch.setattr(embeddings, "embed_texts", _none_for("a › "))  # the first to be asked: the build ended there
    built = root.build_index(embed=True)["embeddings"]
    assert (built["embedded"], built["no_vector"]) == (2, 2)
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: pytest.fail(f"asked again: {texts}"))
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 0


def test_an_embedder_that_gives_no_vector_at_all_fails_the_build_with_the_cause(root, monkeypatch):
    from silica_core import embeddings

    asked = []
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: asked.extend(texts) or [None for _ in texts])
    monkeypatch.setattr(embeddings, "_SAVE_S", 0.0)
    assert "not numbers" in root.build_index(embed=True)["error"]["hint"]
    assert embeddings.load() is None and len(asked) == 4
    monkeypatch.setattr(embeddings, "_BATCH", 1)
    monkeypatch.setattr(embeddings, "_NONE_AT_ALL", 2)
    asked.clear()
    assert "not numbers" in root.build_index(embed=True)["error"]["hint"] and len(asked) == 2, "not a whole library for nothing"


def test_a_question_without_a_vector_is_searched_by_words_with_the_cause(root, monkeypatch):
    from silica_core import embeddings

    root.build_index(embed=True)
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: [None])
    reply = root.search("compaction")
    assert reply["dense"]["state"] == "failed" and "not numbers" in reply["dense"]["hint"]
    assert reply["hits"][0]["path"] == "c.md"


def test_a_build_that_failed_leaves_the_vectors_it_had_searching(root, monkeypatch):
    """The state of the last build turned the leg off for every search, with the vectors on disk and the server up."""
    from silica_core import embeddings

    root.build_index(embed=True)
    monkeypatch.setitem(embeddings._MODE, "state", "failed")
    monkeypatch.setitem(embeddings._MODE, "hint", "a server refused a text")
    leg = root.search("hound")["dense"]
    assert leg["state"] == "ready" and "a server refused a text" in leg["hint"]


def test_a_warm_up_that_keeps_failing_is_tried_less_and_less_often(root, monkeypatch):
    from silica_core import embeddings, models

    clock = [1000.0]
    monkeypatch.setattr(embeddings.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(models, "is_ours", lambda url: True)
    monkeypatch.setattr(models, "wait_first_answer", lambda url: None)
    monkeypatch.setattr(root, "build_index", lambda **kw: {"error": {"hint": "down"}} if kw.get("embed") else {})
    # the clock above is the whole process's: a gathering under it would date the last call a day ahead,
    # and on a machine up for minutes every later gathering would wait for that day (the CI of 2026-12-23)
    monkeypatch.setattr(root, "gather_properties_apart", lambda: None)
    embeddings.warm_up().join()
    tried = []
    real = embeddings.warm_up
    monkeypatch.setattr(embeddings, "warm_up", lambda: tried.append(clock[0]) or real().join())
    for _ in range(3600):  # an hour of searches, one a second
        clock[0] += 1
        embeddings.retry_warm_up()
    assert tried[0] == 1060 and len(tried) <= 7
    tried.clear()
    for _ in range(24 * 60):  # a day of them: a server that came back is found within 64 minutes
        clock[0] += 60
        embeddings.retry_warm_up()
    assert len(tried) >= 20 and max(b - a for a, b in zip(tried, tried[1:])) <= 64 * 60 + 60


def test_a_process_that_died_between_the_two_saves_gives_no_note_anothers_vectors(root, tmp_path, monkeypatch):
    """With as many sections as before, the old map passed on the new rows: b.md kept a.md's vector, at a cosine of 0.02
    with its own words instead of 1, and every build after copied it along (2026-12-14; there since the store has two files)."""
    from silica_core import embeddings

    class Died(BaseException):
        pass

    root.build_index(embed=True)
    best = [(hit["path"], hit["dense"]) for hit in root.search("hound")["hits"] if "dense" in hit][:1]
    assert best[0][0] == "b.md"
    (tmp_path / "a.md").write_text("# Cars\n\n## Engines\n\nMemtable compaction now.\n\n## Wheels\n\nA memtable and its runs.\n", encoding="utf-8")
    real = embeddings._paths.atomic_write_bytes

    def dies(path, data):
        if path.name.startswith("embed") and path.suffix == ".json":
            raise Died
        real(path, data)

    with monkeypatch.context() as killed:
        killed.setattr(embeddings._paths, "atomic_write_bytes", dies)
        with pytest.raises(Died):
            root.build_index(embed=True)
    embeddings._CACHE = None
    root.build_index(embed=True)
    embeddings._CACHE = None
    assert [(hit["path"], hit["dense"]) for hit in root.search("hound")["hits"] if "dense" in hit][:1] == best


def _as_0_15_0_left_it(core, idx) -> None:
    """The vectors as that version wrote them: in `embed.json`, a PDF's page named by where it starts in one reader's text."""
    import json

    from silica_core import embeddings
    made = embeddings._meta_path()
    meta = json.loads(made.read_text())
    meta["pdf_pages"] = 1
    del meta["rows_crc32"]
    meta["docs"]["book.pdf"] = meta["docs"].pop("c.md")
    rows = made.with_suffix(".q8").read_bytes()
    for file in (made, made.with_suffix(".q8")):
        file.unlink()
    (idx / "embed.json").write_text(json.dumps(meta))
    (idx / "embed.q8").write_bytes(rows)
    embeddings._CACHE = None


def test_the_vectors_of_an_older_version_are_taken_over_and_its_files_left_alone(root, tmp_path, monkeypatch):
    """Both wrote `embed.json`, each refusing the other's pages: 0.15.0 in the app and this in the plugin, with one model,
    embedded every PDF again at each turn, 18,247 pages on a vault of silica-agent's (review of 2026-12-13)."""
    from silica_core import embeddings

    idx = tmp_path / ".idx"
    root.build_index(embed=True)
    _as_0_15_0_left_it(root, idx)
    theirs = {name: ((idx / name).read_bytes(), (idx / name).stat().st_mtime_ns) for name in ("embed.json", "embed.q8")}
    assert root.search("car")["dense"]["state"] == "ready", "before any build of ours, its notes are searched"
    asked = []
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: asked.extend(texts) or fake_embed(texts))
    built = root.build_index(embed=True)["embeddings"]
    assert built["embedded"] == 1 and "compaction" in asked[0], "its notes are taken over, the rest is made"
    assert embeddings._meta_path().name.startswith("embed-fake-") and embeddings.other_models() == []
    embeddings.forget({"a.md"}, lambda rel: [999])
    (tmp_path / "a.md").write_text("# Cars\n\n## Engines\n\nAn automobile has another engine now.\n", encoding="utf-8")
    root.build_index(embed=True)
    root.build_index(rebuild=True, embed=True)
    assert {name: ((idx / name).read_bytes(), (idx / name).stat().st_mtime_ns) for name in theirs} == theirs


@pytest.mark.parametrize("broken", ["half a map", "half the rows", "no rows"])
def test_an_older_version_s_vectors_that_cannot_be_read_are_made_from_nothing(root, tmp_path, broken):
    idx = tmp_path / ".idx"
    root.build_index(embed=True)
    _as_0_15_0_left_it(root, idx)
    file = idx / ("embed.json" if broken == "half a map" else "embed.q8")
    data = file.read_bytes()[:40]
    file.unlink()
    if broken != "no rows":
        file.write_bytes(data)
    assert root.build_index(embed=True)["embeddings"] == {"docs": 3, "sections": 4, "embedded": 4, "model": "fake"}
    assert not file.exists() or file.read_bytes() == data


def test_a_row_that_is_not_numbers_is_not_taken_over(root, tmp_path, monkeypatch):
    """0.15.0 stored what the model answered, NaN included."""
    from array import array

    from silica_core import embeddings
    idx = tmp_path / ".idx"
    root.build_index(embed=True)
    row = embeddings.load()[0]["docs"]["b.md"]["row"]
    _as_0_15_0_left_it(root, idx)
    raw = bytearray((idx / "embed.q8").read_bytes())
    raw[4 * row:4 * row + 4] = array("f", [float("nan")]).tobytes()
    (idx / "embed.q8").unlink()
    (idx / "embed.q8").write_bytes(bytes(raw))
    asked = []
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: asked.extend(texts) or fake_embed(texts))
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 2
    assert any("hound" in text for text in asked) and not any("automobile" in text for text in asked)
    assert (idx / "embed.q8").read_bytes() == bytes(raw)


def test_a_note_an_older_version_cut_elsewhere_is_not_taken_over(root, tmp_path, monkeypatch):
    """What `forget` drops from the older version's vectors stays dropped, though its file is not ours to change."""
    from silica_core import embeddings
    from silica_core.config import CONFIG

    idx = tmp_path / ".idx"
    root.build_index(embed=True)
    _as_0_15_0_left_it(root, idx)
    before = (idx / "embed.json").read_bytes(), (idx / "embed.q8").read_bytes()
    monkeypatch.setattr(CONFIG, "embedding_model", "another")  # the index is brought up to date while another model is in use
    embeddings.forget({"a.md"}, lambda rel: [999])
    monkeypatch.setattr(CONFIG, "embedding_model", "fake")
    assert set(embeddings.load()[0]["docs"]) == {"b.md"}
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 3
    assert ((idx / "embed.json").read_bytes(), (idx / "embed.q8").read_bytes()) == before


def test_an_address_without_v1_is_named_as_the_cause(root, monkeypatch):
    """llama-server answers `/embeddings` with a bare list and `/v1/embeddings`
    with the shape asked for; the error said `list indices must be integers`."""
    import httpx

    from silica_core import embeddings
    monkeypatch.undo()
    from silica_core.config import CONFIG
    monkeypatch.setattr(CONFIG, "embedding_base_url", "http://127.0.0.1:9")
    monkeypatch.setattr(CONFIG, "embedding_model", "fake")
    monkeypatch.setattr(httpx.Client, "post", lambda self, url, **kw: httpx.Response(
        200, json=[{"index": 0, "embedding": [[0.1, 0.2]]}], request=httpx.Request("POST", url)))
    with pytest.raises(ValueError, match="SILICA_EMBEDDING_BASE_URL.*/v1"):
        embeddings.embed_texts(["x"])


def test_a_text_too_long_for_the_server_goes_by_its_beginning_and_takes_nobody_with_it(root, monkeypatch):
    """llama-server answers 500 to the whole request for one text past its batch: 6,000 characters of hex are 5,301
    tokens, of Chinese taken at random 12,497 (2026-12-13)."""
    import httpx

    from silica_core import embeddings
    monkeypatch.undo()
    from silica_core.config import CONFIG
    monkeypatch.setattr(CONFIG, "embedding_base_url", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(CONFIG, "embedding_model", "fake")

    def post(self, url, json):
        request = httpx.Request("POST", url)
        if any(len(text) > 100 for text in json["input"]):
            return httpx.Response(500, request=request, json={"error": {"code": 500, "message": (
                "input (5301 tokens) is too large to process. increase the physical batch size (current batch size: 4096)")}})
        return httpx.Response(200, request=request, json={"data": [
            {"index": i, "embedding": [float(len(text))]} for i, text in enumerate(json["input"])]})

    monkeypatch.setattr(httpx.Client, "post", post)
    assert embeddings.embed_texts(["short", "x" * 300, "also short"]) == [[5.0], [75.0], [10.0]]


def test_each_model_keeps_its_own_vectors_beside_the_others(root, tmp_path, monkeypatch):
    """One file held whichever model came last: the plugin opened on a vault of silica-agent's wrote over the 32,451
    vectors of the app's, which then made them again (found 2026-12-13)."""
    from silica_core import embeddings
    from silica_core.config import CONFIG

    root.build_index(embed=True)
    store = embeddings._meta_path(), embeddings._rows_path()
    first = [file.read_bytes() for file in store]
    monkeypatch.setattr(CONFIG, "embedding_model", "vendor/another model")
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 4
    assert [file.read_bytes() for file in store] == first
    assert embeddings.load()[0]["model"] == "vendor/another model" and embeddings.other_models() == ["fake"]

    # back to the first: only what changed meanwhile is embedded
    (tmp_path / "a.md").write_text("# A\n\n## Alpha\n\nthe automobile drives on the road again\n", encoding="utf-8")
    monkeypatch.setattr(CONFIG, "embedding_model", "fake")
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 1
    assert embeddings.other_models() == ["vendor/another model"]


def test_the_apps_own_embeddings_are_not_taken_for_a_models_vectors(root, tmp_path):
    """silica-agent keeps its notes' vectors in `embeddings.json` of the same folder."""
    from silica_core import embeddings

    root.build_index(embed=True)
    theirs = tmp_path / ".idx" / "embeddings.json"
    theirs.write_text('{"model": "theirs", "docs": {"a.md": {"offsets": [99]}}}', encoding="utf-8")
    before = theirs.read_bytes()
    assert embeddings.other_models() == []
    embeddings.forget({"a.md"}, lambda rel: [0])
    assert theirs.read_bytes() == before


def test_another_document_prefix_is_another_store(root, monkeypatch):
    from silica_core import embeddings
    from silica_core.config import CONFIG
    root.build_index(embed=True)
    monkeypatch.setattr(CONFIG, "embedding_doc_prefix", "title: none | text: ")
    root.build_index(embed=True)
    monkeypatch.setattr(CONFIG, "embedding_doc_prefix", "")
    assert embeddings.load() is not None and root.build_index(embed=True)["embeddings"]["embedded"] == 0


def test_a_note_cut_elsewhere_is_forgotten_by_every_models_vectors(root, monkeypatch):
    from silica_core import embeddings
    from silica_core.config import CONFIG
    root.build_index(embed=True)
    monkeypatch.setattr(CONFIG, "embedding_model", "another")
    root.build_index(embed=True)
    embeddings.forget({"a.md"}, lambda rel: [999])
    for model in ("another", "fake"):
        monkeypatch.setattr(CONFIG, "embedding_model", model)
        assert "a.md" not in embeddings.load()[0]["docs"], model


def test_the_engines_stamp_follows_the_vectors_in_use(root, tmp_path, monkeypatch):
    from silica_core import embeddings
    from silica_core.config import CONFIG
    root.build_index(embed=True)
    monkeypatch.setattr(CONFIG, "embedding_model", "another")
    assert embeddings.stamp() == 0
    root.build_index(embed=True)
    assert embeddings.stamp() == embeddings._meta_path().stat().st_mtime_ns and embeddings._meta_path().name != "embed.json"


class _StaticModel:
    """Answers numpy rows, as model2vec does; `asked` holds how many texts each call had."""
    def __init__(self):
        self.asked: list[int] = []

    def encode(self, texts):
        np = pytest.importorskip("numpy")
        self.asked.append(len(texts))
        return np.asarray(fake_embed(texts), dtype=np.float32) / np.float32(3)  # thirds: no component is a short float


@pytest.fixture
def static_model(root, tmp_path, monkeypatch):
    from silica_core import embeddings
    from silica_core.config import CONFIG
    monkeypatch.setattr(embeddings, "embed_texts", _real_embed_texts)
    monkeypatch.setattr(CONFIG, "embedding_base_url", "")
    monkeypatch.setattr(CONFIG, "embedding_model", "model2vec/test/static")
    model = _StaticModel()
    monkeypatch.setattr(embeddings, "_static_model", lambda: model)
    for i in range(40):
        (tmp_path / f"n{i}.md").write_text(f"# Note {i}\n\nThe car number {i} has an engine and wheels.\n", encoding="utf-8")
    return model


def test_a_model_in_this_process_is_asked_for_many_sections_at_once(static_model, root):
    """16 at a time is an endpoint's request. In this process it was 1,094 calls
    for the 35,503 functions of laravel-framework, 4.8 s where 1,024 at a time
    takes 2.9 s for the same vectors (2026-12-22)."""
    built = root.build_index(embed=True)
    assert built["embeddings"]["embedded"] == 44 and static_model.asked == [44]


def test_an_endpoint_is_still_asked_for_a_few_sections_at_once(static_model, root, monkeypatch):
    from silica_core import embeddings
    from silica_core.config import CONFIG
    monkeypatch.setattr(CONFIG, "embedding_base_url", "http://localhost:9/v1")
    monkeypatch.setattr(CONFIG, "embedding_model", "fake")
    asked: list[int] = []
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: asked.append(len(texts)) or fake_embed(texts))
    assert root.build_index(embed=True)["embeddings"]["embedded"] == 44
    assert max(asked) <= embeddings._BATCH + 1, "a document's sections are not divided"  # a.md has two


def test_a_static_models_vectors_are_kept_as_it_answers_them_and_stored_the_same(static_model, root, tmp_path):
    """A list of Python floats for each vector was 1.7 s of laravel-framework's first index."""
    from silica_core import embeddings
    answered = embeddings.embed_texts(["car engine", "hound"])
    assert all(type(row).__module__ == "numpy" for row in answered)
    lists = [[float(x) for x in row] for row in answered]
    assert embeddings._quantize(answered) == embeddings._quantize(lists)
    assert [embeddings._unit(row) for row in answered] == [embeddings._unit(row) for row in lists], "a question's cosines do not move"
    root.build_index(embed=True)
    assert root.search("automobile")["hits"][0]["dense"] > 0.5
