# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""`silica-core mcp --retrieval local-hybrid`: a model on this machine (here a static
one, in-process), the index and its vectors built in the background at start,
lexical search meanwhile. The GPU's models are tests/test_models_install.py's."""
import threading
import time

import pytest

NOTE = "# Compaction\n\nLeveled compaction merges sorted runs level by level.\n"


def fake_embed(texts):
    return [[1.0, 0.0] if "compaction" in t.lower() else [0.0, 1.0] for t in texts]


@pytest.fixture
def root(tmp_path, monkeypatch):
    from silica_core import embeddings
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    (tmp_path / "notes.md").write_text(NOTE, encoding="utf-8")
    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(CONFIG, "embedding_model", "model2vec/fake")
    monkeypatch.setattr(embeddings, "embed_texts", fake_embed)
    monkeypatch.setattr(embeddings, "_static_model", lambda: object())  # the warm-up loads it; no Hub here
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    import silica_core.core as core
    core._section_cache.clear()
    return core


@pytest.mark.parametrize("code", [True, False])
def test_local_hybrid_drops_the_endpoint_and_binds_potion_on_code_alone(monkeypatch, code):
    from silica_core import embeddings
    from silica_core.config import CONFIG
    monkeypatch.setattr(CONFIG, "index_code", code)
    monkeypatch.setenv("SILICA_INDEX_CODE", str(int(code)))
    monkeypatch.setattr(CONFIG, "embedding_base_url", "http://localhost:11434/v1")
    monkeypatch.setattr(CONFIG, "embedding_model", "nomic-embed-text")
    monkeypatch.setattr(CONFIG, "embedding_api_key", "the key of that endpoint")
    embeddings.set_retrieval("local-hybrid")
    assert CONFIG.embedding_model == (embeddings.POTION if code else "") and CONFIG.embedding_base_url == ""
    assert embeddings.enabled() is code and embeddings.remote_host() is None and CONFIG.embedding_api_key == ""
    assert embeddings.warmup_state() == {"retrieval": "local-hybrid", "state": "off"}


def test_local_hybrid_drops_the_prefixes_of_the_endpoint_it_replaces(monkeypatch):
    """`~/.silica/.env` named another model and its prefixes, and potion got
    "Query: " in front of every question (found 2026-12-12)."""
    from silica_core import embeddings
    from silica_core.config import CONFIG

    for name, value in (("embedding_base_url", "http://127.0.0.1:1234/v1"), ("embedding_model", "jina-v5"),
                        ("embedding_doc_prefix", "Document: "), ("embedding_query_prefix", "Query: ")):
        monkeypatch.setattr(CONFIG, name, value)
    embeddings.set_retrieval("local-hybrid")
    assert (CONFIG.embedding_doc_prefix, CONFIG.embedding_query_prefix) == ("", "")
    monkeypatch.setattr(CONFIG, "embedding_model", "model2vec/another")
    monkeypatch.setattr(CONFIG, "embedding_query_prefix", "q: ")
    embeddings.set_retrieval("local-hybrid")
    assert CONFIG.embedding_query_prefix == "q: ", "a static model the user named keeps its own"


def test_local_hybrid_keeps_a_users_static_model(monkeypatch):
    from silica_core import embeddings
    from silica_core.config import CONFIG
    monkeypatch.setattr(CONFIG, "embedding_model", "model2vec/minishlab/potion-base-8M")
    embeddings.set_retrieval("local-hybrid")
    assert CONFIG.embedding_model == "model2vec/minishlab/potion-base-8M"


def test_search_is_lexical_and_says_warming_while_the_vectors_build(root, monkeypatch):
    from silica_core import embeddings
    embeddings.set_retrieval("local-hybrid")
    gate, real = threading.Event(), root.build_index

    def gated(**kw):
        if kw.get("embed"):
            gate.wait(5)
        return real(**kw)

    monkeypatch.setattr(root, "build_index", gated)
    t = embeddings.warm_up()
    r = root.silica_search("leveled compaction")
    assert r["dense"]["state"] == "warming" and r["hits"][0]["path"] == "notes.md"
    gate.set()
    t.join(10)
    r = root.silica_search("leveled compaction")
    assert r["dense"]["state"] == "ready" and r["dense"]["docs"] == 1


@pytest.fixture
def restarted(root, monkeypatch):
    """A server started again on a folder whose vectors are on disk, its
    warm-up held until `gate` opens; a search is timed."""
    from silica_core import embeddings

    embeddings.set_retrieval("local-hybrid")
    embeddings.warm_up().join(10)
    embeddings.set_retrieval("local-hybrid")  # as a new process starts: warm-up off, nothing waited yet
    gate, real = threading.Event(), root.build_index

    def gated(**kw):
        if kw.get("embed"):
            gate.wait(5)
        return real(**kw)

    monkeypatch.setattr(root, "build_index", gated)

    def search():
        started = time.monotonic()
        state = root.silica_search("leveled compaction")["dense"]["state"]
        return state, time.monotonic() - started

    yield embeddings, gate, search
    gate.set()
    for thread in threading.enumerate():  # one still building would write into the next test's root
        if thread.name == "silica-warm-up":
            thread.join(10)


def test_a_first_search_waits_for_vectors_already_on_disk(restarted):
    """An agent with nobody in front of it asks within a second of the start:
    its first search was lexical with the vectors built (2026-12-12)."""
    embeddings, gate, search = restarted
    warming = embeddings.warm_up()
    threading.Timer(0.5, gate.set).start()
    state, seconds = search()
    assert state == "ready" and 0.2 < seconds < 2
    warming.join(10)


def test_the_wait_is_spent_once_and_then_searches_are_lexical(restarted, monkeypatch):
    embeddings, gate, search = restarted
    monkeypatch.setattr(embeddings, "VECTORS_WAIT_S", 0.4)
    embeddings.warm_up()
    state, seconds = search()
    assert state == "warming" and 0.3 < seconds < 1
    state, seconds = search()
    assert state == "warming" and seconds < 0.3, "a large folder must not pay it at every search"


def test_vectors_still_to_build_or_of_another_model_are_not_waited_for(restarted, root, monkeypatch):
    from silica_core.config import CONFIG

    embeddings, gate, search = restarted
    monkeypatch.setattr(CONFIG, "embedding_model", "model2vec/another")
    embeddings.warm_up()
    state, seconds = search()
    assert state == "warming" and seconds < 0.3


def test_a_warm_up_that_fails_ends_the_wait(restarted, monkeypatch):
    embeddings, gate, search = restarted

    def missing():
        raise RuntimeError("no model here")

    monkeypatch.setattr(embeddings, "_static_model", missing)
    embeddings.warm_up()
    state, seconds = search()
    assert state == "failed" and seconds < 1


def test_a_failed_warm_up_is_reported_and_the_search_stays_lexical(root, monkeypatch):
    from silica_core import embeddings
    embeddings.set_retrieval("local-hybrid")

    def refused(texts):
        raise RuntimeError("no model on this machine")

    monkeypatch.setattr(embeddings, "embed_texts", refused)
    embeddings.warm_up().join(10)
    r = root.silica_search("leveled compaction")
    assert r["dense"]["state"] == "failed" and "no model on this machine" in r["dense"]["hint"]
    assert r["hits"][0]["path"] == "notes.md"


def test_configure_retrieval_starts_the_warm_up_for_the_plugin(root):
    from silica_core import embeddings
    from silica_core.ui.mcp import configure_retrieval
    assert configure_retrieval("lexical") is None and embeddings.warmup_state()["retrieval"] == "lexical"
    t = configure_retrieval("local-hybrid")
    t.join(10)
    assert embeddings.warmup_state() == {"retrieval": "local-hybrid", "state": "ready"}


def test_the_cli_takes_the_retrieval_flag():
    from silica_core.cli import _parser
    assert _parser().parse_args(["mcp"]).retrieval == "lexical"
    assert _parser().parse_args(["mcp", "--retrieval", "local-hybrid"]).retrieval == "local-hybrid"


def test_search_serves_the_committed_index_while_another_process_embeds(root):
    from silica_core import embeddings
    root.build_index()  # the lexical index another server committed
    embeddings.set_retrieval("local-hybrid")
    with root._paths.index_lock(root._paths.index_dir() / "build"):  # that server, mid-embedding
        t = embeddings.warm_up()
        out: dict = {}
        s = threading.Thread(target=lambda: out.update(root.silica_search("leveled compaction")), daemon=True)
        s.start()
        s.join(3)
        assert not s.is_alive(), "the search waited on the other process's build"
        assert out["dense"]["state"] == "warming" and out["hits"][0]["path"] == "notes.md"
    t.join(10)
    assert embeddings.warmup_state()["state"] == "ready"


def test_ready_means_the_query_model_is_loaded(root, monkeypatch):
    from silica_core import embeddings
    embeddings.set_retrieval("local-hybrid")
    embeddings.warm_up().join(10)  # the vectors are on disk now
    assert embeddings.warmup_state()["state"] == "ready"
    loads: list[int] = []
    monkeypatch.setattr(embeddings, "_static_model", lambda: loads.append(1))
    embeddings.set_retrieval("local-hybrid")
    embeddings.warm_up().join(10)  # nothing to embed: the model is loaded before `ready` all the same
    assert embeddings.warmup_state()["state"] == "ready" and loads == [1]


def test_a_missing_model_fails_the_warm_up_not_the_first_search(root, monkeypatch):
    from silica_core import embeddings
    embeddings.set_retrieval("local-hybrid")
    embeddings.warm_up().join(10)

    def missing():
        raise RuntimeError("model2vec models need the [dense] extra")

    monkeypatch.setattr(embeddings, "_static_model", missing)
    embeddings.set_retrieval("local-hybrid")
    embeddings.warm_up().join(10)
    assert embeddings.warmup_state() == {"retrieval": "local-hybrid", "state": "failed",
                                         "hint": "model2vec models need the [dense] extra"}


def test_a_static_model_on_disk_is_not_asked_of_the_hub_again(monkeypatch):
    """With packets dropped the first search took 139 s, the model in the cache."""
    from silica_core import embeddings
    from silica_core.config import CONFIG
    model2vec = pytest.importorskip("model2vec")
    asked: list[bool] = []

    class Model:
        @classmethod
        def from_pretrained(cls, _name, force_download=True):
            asked.append(force_download)
            if broken and not force_download:
                raise FileNotFoundError("model.safetensors")  # a download that was cut short
            return "model"

    monkeypatch.setattr(model2vec, "StaticModel", Model)
    monkeypatch.setattr(CONFIG, "embedding_model", embeddings.POTION)
    for broken, calls in ((False, [False]), (True, [False, True])):
        asked.clear()
        monkeypatch.setattr(embeddings, "_M2V", None)
        assert embeddings._static_model() == "model" and asked == calls
