# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""The opt-in rerank pass of `silica_search`: off, the reply is the one
1b65eb5 gave byte for byte; on, a cross-encoder on loopback reorders the
fused sections and the reply says it ran, or why it did not, while the
lexical diagnostics of every hit stay as computed."""
from __future__ import annotations

import json

import httpx
import pytest

# Three short Italian notes: the lexical leg puts `a.md` first for "crisi
# dell'impresa" (both words, twice), while the passage a reader means by a
# debtor who cannot pay sits in `b.md`, which shares only "impresa".
_NOTES = {
    "a.md": "# Crisi\n\n## Art. 1 Ambito\n\nLa crisi dell'impresa riguarda la crisi e l'impresa commerciale.\n\n"
            "## Art. 2 Definizioni\n\nCrisi: lo stato di squilibrio economico-finanziario dell'impresa.\n",
    "b.md": "# Insolvenza\n\n## Art. 121 Presupposti\n\nL'imprenditore in stato di insolvenza, che non riesce a pagare "
            "i debiti, va in liquidazione giudiziale dell'impresa.\n",
    "c.md": "# Accordi\n\n## Art. 57 Accordi di ristrutturazione\n\nGli accordi di ristrutturazione dei debiti "
            "dell'impresa sono conclusi con i creditori.\n",
}
QUERY = "crisi dell'impresa"

# The reply of `search(QUERY, k=3)` on 1b65eb5, before the rerank pass
# existed, with `root` and `index.built_at` blanked: the two fields that
# differ between runs.
_OFF_REPLY = '{"root": "", "query": "crisi dell\'impresa", "hits": [{"path": "a.md", "section": "Crisi", "line": 1, "version": "01ff81ab40d7", "score": 1.58, "matched_terms": ["crisi"], "coverage": 0.79, "window": "# Crisi\\n\\n"}, {"path": "a.md", "section": "Art. 1 Ambito", "line": 3, "version": "01ff81ab40d7", "score": 1.51, "matched_terms": ["crisi", "dell", "impresa"], "coverage": 1.0, "window": "## Art. 1 Ambito\\n\\nLa crisi dell\'impresa riguarda la crisi e l\'impresa commerciale.\\n\\n"}, {"path": "c.md", "section": "Art. 57 Accordi di ristrutturazione", "line": 3, "version": "f0bec1fdd2ff", "score": 0.2, "matched_terms": ["dell", "impresa"], "coverage": 0.21, "window": "## Art. 57 Accordi di ristrutturazione\\n\\nGli accordi di ristrutturazione dei debiti dell\'impresa sono conclusi con i creditori.\\n"}], "documents": [{"path": "a.md", "score": 2.09, "matched_terms": ["crisi", "dell", "impresa"], "coverage": 1.0}, {"path": "c.md", "score": 0.29, "matched_terms": ["dell", "impresa"], "coverage": 0.21}, {"path": "b.md", "score": 0.27, "matched_terms": ["dell", "impresa"], "coverage": 0.21}], "candidates": 3, "unseen": 1, "terms_absent": [], "scope": {"folder": "", "docs": 3, "unconverted": 0, "failed": 0}, "dense": {"state": "off"}, "index": {"state": "ready", "docs": 3, "built_at": 0, "pending": 0}}'


@pytest.fixture
def root(tmp_path, monkeypatch):
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    for rel, text in _NOTES.items():
        (tmp_path / rel).write_text(text, encoding="utf-8")
    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    import silica_core.core as core
    core._section_cache.clear()
    return core


def _normalized(reply: dict) -> str:
    reply = json.loads(json.dumps(reply))
    reply["root"] = ""
    reply["index"]["built_at"] = 0
    return json.dumps(reply, ensure_ascii=False)


def _turn_on(monkeypatch, transport, base_url="http://127.0.0.1:1241/v1", pool=20):
    """The reranker named on loopback, with `transport(url, body) -> dict`
    standing in for the HTTP call."""
    from silica_core import rerank
    from silica_core.config import CONFIG

    monkeypatch.setattr(CONFIG, "rerank_base_url", base_url)
    monkeypatch.setattr(CONFIG, "rerank_model", "bge-reranker-v2-m3")
    monkeypatch.setattr(CONFIG, "rerank_pool", pool)
    monkeypatch.setattr(rerank, "_post", transport)


def _prefers_insolvency(calls: list | None = None):
    """A cross-encoder that has read the query and every document together
    and judges the insolvency passage the answer: 0.9 there, 0.1 elsewhere."""
    def transport(url, body):
        if calls is not None:
            calls.append((url, body))
        return {"results": [{"index": i, "relevance_score": 0.9 if "insolvenza" in d else 0.1}
                            for i, d in enumerate(body["documents"])]}
    return transport


def test_off_the_reply_is_byte_identical_to_before(root):
    assert _normalized(root.search(QUERY, k=3)) == _OFF_REPLY


def test_off_unless_the_base_url_is_named(monkeypatch):
    from silica_core.config import SilicaConfig

    for var in ("SILICA_RERANK_BASE_URL", "SILICA_RERANK_MODEL", "SILICA_RERANK_POOL"):
        monkeypatch.delenv(var, raising=False)
    cfg = SilicaConfig()
    assert cfg.rerank_base_url == "" and cfg.rerank_pool == 20
    monkeypatch.setenv("SILICA_RERANK_BASE_URL", "http://127.0.0.1:1241/v1")
    monkeypatch.setenv("SILICA_RERANK_MODEL", "m")
    monkeypatch.setenv("SILICA_RERANK_POOL", "7")
    cfg = SilicaConfig()
    assert (cfg.rerank_base_url, cfg.rerank_model, cfg.rerank_pool) == ("http://127.0.0.1:1241/v1", "m", 7)


def test_the_reranker_brings_the_meant_passage_to_the_top(root, monkeypatch):
    assert root.search(QUERY, k=1)["hits"][0]["path"] == "a.md", "lexically the crisis article wins"
    _turn_on(monkeypatch, _prefers_insolvency())
    r = root.search(QUERY, k=1)
    assert [h["path"] for h in r["hits"]] == ["b.md"]
    assert r["hits"][0]["rerank_score"] == 0.9
    # five sections hold a query word: a.md's heading, its two articles, b.md's and c.md's
    assert r["rerank"] == {"ran": True, "model": "bge-reranker-v2-m3", "pool": 5}


def test_the_request_is_the_jina_shape_with_located_texts(root, monkeypatch):
    calls: list = []
    _turn_on(monkeypatch, _prefers_insolvency(calls))
    root.search(QUERY, k=1)
    [(url, body)] = calls
    assert url == "http://127.0.0.1:1241/v1/rerank"
    assert set(body) == {"model", "query", "documents", "top_n"}
    assert body["model"] == "bge-reranker-v2-m3" and body["query"] == QUERY
    assert body["top_n"] == len(body["documents"]) == 5
    assert any(d.startswith("b › Art. 121 Presupposti\n") for d in body["documents"])


def test_a_long_section_is_sent_as_its_densest_window(root, monkeypatch, tmp_path):
    from silica_core.kernel.recall.rerank import _WINDOW_CHARS

    filler = "Lorem ipsum dolor sit amet. " * 200  # 5,600 characters with no query word
    (tmp_path / "d.md").write_text(f"# Lungo\n\n## Art. 9 Lungo\n\n{filler}La crisi dell'impresa qui.\n{filler}",
                                   encoding="utf-8")
    calls: list = []
    _turn_on(monkeypatch, _prefers_insolvency(calls))
    root.search(QUERY, k=1)
    [long_one] = [d for d in calls[0][1]["documents"] if d.startswith("d › Art. 9 Lungo\n")]
    assert len(long_one) == len("d › Art. 9 Lungo\n") + _WINDOW_CHARS and "crisi dell'impresa" in long_one


def test_the_pool_is_the_configured_size(root, monkeypatch):
    calls: list = []
    _turn_on(monkeypatch, _prefers_insolvency(calls), pool=2)
    r = root.search(QUERY, k=1)
    assert len(calls[0][1]["documents"]) == 2 and r["rerank"]["pool"] == 2


def test_the_lexical_diagnostics_stay_as_computed(root, monkeypatch):
    every = root.search(QUERY, k=10, per_doc=10)  # each section once, as the lexical order computed it
    by_section = {(h["path"], h["section"]): h for h in every["hits"]}
    off = root.search(QUERY, k=3)
    _turn_on(monkeypatch, _prefers_insolvency())
    on = root.search(QUERY, k=3)
    assert on["hits"][0]["path"] == "b.md" != off["hits"][0]["path"], "the order moved"
    for h in on["hits"]:
        before = by_section[(h["path"], h["section"])]
        for field in ("score", "matched_terms", "coverage", "window", "line"):
            assert h[field] == before[field], field
    assert on["terms_absent"] == off["terms_absent"]


def _raises(exc):
    def transport(url, body):
        raise exc
    return transport


_REQ = httpx.Request("POST", "http://127.0.0.1:1241/v1/rerank")


@pytest.mark.parametrize("transport", [
    _raises(httpx.ConnectError("connection refused", request=_REQ)),
    _raises(httpx.ReadTimeout("timed out", request=_REQ)),
    _raises(httpx.HTTPStatusError("500", request=_REQ, response=httpx.Response(500, request=_REQ))),
    lambda url, body: {"results": [{"index": 9, "relevance_score": 1.0}]},  # an index it was never sent
    lambda url, body: {"results": [{"index": 0, "relevance_score": 1.0}]},  # fewer scores than documents
    lambda url, body: {"error": "no results key"},
], ids=["refused", "timeout", "http-500", "index-out-of-range", "too-few", "malformed"])
def test_a_failing_reranker_keeps_the_order_and_says_why(root, monkeypatch, transport):
    off = root.search(QUERY, k=3)
    _turn_on(monkeypatch, transport)
    r = root.search(QUERY, k=3)
    assert r["hits"] == off["hits"]
    assert r["rerank"]["ran"] is False and r["rerank"]["why"]


@pytest.mark.parametrize("base_url", ["http://example.com:1241/v1", "http://10.0.0.5:1241", "http://"])
def test_a_non_loopback_reranker_is_never_called(root, monkeypatch, base_url):
    off = root.search(QUERY, k=3)
    _turn_on(monkeypatch, lambda url, body: pytest.fail(f"text sent to {url}"), base_url=base_url)
    r = root.search(QUERY, k=3)
    assert r["hits"] == off["hits"]
    assert r["rerank"]["ran"] is False and "loopback" in r["rerank"]["why"]


def test_per_doc_still_holds_after_the_reorder(root, monkeypatch):
    # every section of a.md scores above everything else: per_doc=1 still shows one
    def prefers_a(url, body):
        return {"results": [{"index": i, "relevance_score": 0.9 if d.startswith("a ›") else 0.1}
                            for i, d in enumerate(body["documents"])]}
    _turn_on(monkeypatch, prefers_a)
    r = root.search(QUERY, k=3, per_doc=1)
    assert [h["path"] for h in r["hits"]].count("a.md") == 1


def test_on_the_fused_path_a_dense_only_section_can_be_promoted(root, monkeypatch, tmp_path):
    # The measurement runs with the dense leg on: the reorder applies to the
    # RRF order too, and a section only the vectors found keeps its zeros.
    from silica_core import embeddings
    from silica_core.config import CONFIG
    from tests.test_embeddings_sections import fake_embed

    (tmp_path / "v.md").write_text("# Veicoli\n\n## Automobile\n\nAn automobile has an engine and wheels.\n",
                                   encoding="utf-8")
    monkeypatch.setattr(CONFIG, "embedding_base_url", "http://localhost:9/v1")
    monkeypatch.setattr(CONFIG, "embedding_model", "fake")
    monkeypatch.setattr(embeddings, "embed_texts", fake_embed)
    monkeypatch.setattr(embeddings, "_CACHE", None)
    root.build_index(embed=True)
    q = "crisi car"  # `car` is nowhere in the text: v.md is the dense leg's alone
    assert root.search(q, k=1)["hits"][0]["path"] != "v.md"

    def prefers_the_car(url, body):
        return {"results": [{"index": i, "relevance_score": 0.9 if d.startswith("v ›") else 0.1}
                            for i, d in enumerate(body["documents"])]}
    _turn_on(monkeypatch, prefers_the_car)
    r = root.search(q, k=1)
    assert r["dense"]["state"] == "ready" and r["rerank"]["ran"] is True
    [top] = r["hits"]
    assert top["path"] == "v.md" and top["matched_terms"] == [] and top["coverage"] == 0 and top["score"] == 0
    assert top["dense"] > 0 and top["rerank_score"] == 0.9


def test_the_mcp_tool_carries_the_rerank_fields(root, monkeypatch):
    from silica_core.ui.mcp import exposed_tools

    _turn_on(monkeypatch, _prefers_insolvency())
    r = json.loads(exposed_tools()["silica_search"].run(query=QUERY, k=1))
    assert r["rerank"]["ran"] is True and r["hits"][0]["rerank_score"] == 0.9
