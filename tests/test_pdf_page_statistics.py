# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""How rare a word is, in a folder of PDFs, is counted over their pages and not
over their files: with a few long PDFs every word is in every file, and a word
on one page of a hundred weighed as little as a word on all of them. It decides
the order of the pages and the window the reranker reads; `coverage` keeps the
documents' count."""
from __future__ import annotations

import pytest
from tests.doc_factory import pdf_bytes

DAM = "The dam, the dam and the dam of the river, seen at visit {n}."
LONG = ["What follows is the report of the year."] + ["Plain words of filling between the two parts of this page, said again."] * 16 + ["The turbine was replaced in March."]


@pytest.fixture
def root(tmp_path, monkeypatch):
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(CONFIG, "pdf_provider", "pdfium")
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    import silica_core.core as core
    core._section_cache.clear()
    dams = [DAM.format(n=n) for n in range(6)]
    # both files hold both words: counted over the files, neither is rarer than the other
    (tmp_path / "north.pdf").write_bytes(pdf_bytes([*dams, "The turbine stands in the old hall beside the gate."]))
    (tmp_path / "south.pdf").write_bytes(pdf_bytes([*dams, "\n".join(LONG)]))
    core.build_index()
    return core


def test_a_word_on_few_pages_outweighs_one_on_every_page(root):
    first = root.silica_search("dam turbine", k=5)["hits"][0]
    assert (first["path"], first["section"]) == ("north.pdf", "p. 7")


def test_the_reranker_reads_the_part_of_the_page_with_the_rare_word(root, monkeypatch):
    from silica_core import rerank
    from silica_core.config import CONFIG

    sent: list[str] = []

    def post(url, body):
        sent.extend(body["documents"])
        return {"results": [{"index": i, "relevance_score": 0.5} for i in range(len(body["documents"]))]}
    monkeypatch.setattr(CONFIG, "rerank_base_url", "http://127.0.0.1:1241/v1")
    monkeypatch.setattr(rerank, "_post", post)
    root.silica_search("what of the turbine", k=5)
    page = next(d for d in sent if d.startswith("south › p. 7"))
    assert "turbine was replaced" in page


def test_coverage_still_counts_documents(root):
    # "dam" and "turbine" are in both files, so each is half of the question
    hit = root.silica_search("dam turbine", k=5)["hits"][0]
    assert hit["matched_terms"] == ["turbine"] and hit["coverage"] == 0.5


def test_a_pdf_outside_the_list_does_not_count(root, tmp_path):
    from silica_core import Engine
    [hit] = Engine(str(tmp_path)).search("turbine", k=5, within=["north.pdf"])["hits"]
    (tmp_path / "south.pdf").unlink()
    root.build_index()
    [alone] = root.silica_search("turbine", k=5)["hits"]
    assert hit["score"] == alone["score"] > 1.5  # on one page of seven: over the one file it was 0.29
