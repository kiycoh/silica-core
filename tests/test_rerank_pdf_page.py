# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""How much of a PDF page the reranker reads: whole up to 1,600 characters,
and of a longer one the two windows of 800 densest in the question's words,
scored apart, the better score counting: a page of a report holds three or
four times the window of any other section. A pair too long for the server goes again with the window
of the others, so a dense page never costs a search its reranker."""
from __future__ import annotations

import httpx
import pytest
from tests.doc_factory import pdf_bytes

FILL = "Plain words of filling that say nothing about the matter, set down line after line here."
FIRST, SECOND = "The turbine was ordered in January.", "The turbine was replaced in March."
WINDOW, PAGE = 800, 1600


def page(*lines: str) -> str:
    return "\n".join(lines)


@pytest.fixture
def sent(tmp_path, monkeypatch):
    """The bodies the reranker's server is asked, and `sent.refuse` for what it answers to a pair it finds too long."""
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(CONFIG, "pdf_provider", "pdfium")
    monkeypatch.setattr(CONFIG, "rerank_base_url", "http://127.0.0.1:1241/v1")
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    import silica_core.core as core
    core._section_cache.clear()

    class Server(list):
        longest = 10**9
        score = staticmethod(lambda document: 0.5)

        def post(self, url, json, **_kw):
            self.append(json["documents"])
            if max(map(len, json["documents"])) > self.longest:
                return httpx.Response(500, request=httpx.Request("POST", url), json={"error": {"code": 500, "message":
                                      "input (1431 tokens) is too large to process. increase the physical batch size (current batch size: 1024)"}})
            return httpx.Response(200, request=httpx.Request("POST", url), json={"results": [
                {"index": i, "relevance_score": self.score(d)} for i, d in enumerate(json["documents"])]})
    server = Server()
    monkeypatch.setattr(httpx, "post", server.post)

    def search(files: dict[str, bytes], query: str = "turbine"):
        for name, body in files.items():
            (tmp_path / name).write_bytes(body)
        core.build_index()
        return core.silica_search(query, k=5)
    server.search = search
    return server


def text_of(document: str) -> str:
    return document.split("\n", 1)[1]  # after `<stem> › p. N`


def test_a_long_page_sends_two_windows_and_takes_the_better_score(sent):
    sent.score = lambda document: 0.9 if SECOND in document else 0.6 if document.startswith("other") else 0.1
    reply = sent.search({"report.pdf": pdf_bytes([page(FIRST, *[FILL] * 24, SECOND, *[FILL] * 12)]),
                         "other.pdf": pdf_bytes(["The turbine of another hall."])})
    [documents] = sent
    windows = [text_of(d) for d in documents if d.startswith("report › p. 1")]
    assert [len(w) for w in windows] == [WINDOW, WINDOW] and FIRST in windows[0] and SECOND in windows[1]
    assert [(h["path"], h["rerank_score"]) for h in reply["hits"]] == [("report.pdf", 0.9), ("other.pdf", 0.6)]
    assert reply["rerank"]["ran"] is True and reply["rerank"]["pool"] == 2  # sections, not windows


def test_a_window_without_the_questions_words_is_not_sent(sent):
    sent.search({"report.pdf": pdf_bytes([page(FIRST, *[FILL] * 35)])})
    assert [len(text_of(d)) for d in sent[0]] == [WINDOW]


def test_a_page_of_up_to_1600_characters_goes_whole_and_in_one_piece(sent):
    sent.search({"report.pdf": pdf_bytes([page(FIRST, *[FILL] * 12, SECOND)])})
    [[document]] = sent
    assert WINDOW < len(text_of(document)) < PAGE and FIRST in document and SECOND in document


def test_a_note_keeps_the_window_of_800(sent):
    sent.search({"note.md": f"# Hall\n\n{FIRST}\n{(FILL + chr(10)) * 30}".encode()})
    assert [len(text_of(d)) for d in sent[0]] == [WINDOW]


def test_a_pair_too_long_for_the_server_goes_again_with_800(sent):
    sent.longest = 1200
    digits = "4417 9023 5518 7730 2946 1183 6052 8841 3379 5906 7124 4805 9963 2071 6638 1547 8290"
    reply = sent.search({"report.pdf": pdf_bytes([page("turbine", *[digits] * 16)]), "note.md": b"# Hall\n\nThe turbine of the hall.\n"})
    assert reply["rerank"]["ran"] is True
    asked, again = sent
    assert WINDOW < max(len(text_of(d)) for d in asked) <= PAGE and max(len(text_of(d)) for d in again) == WINDOW
    assert len(asked) == len(again) == 2


def test_another_error_of_the_server_is_not_asked_again(sent, monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda url, **kw: sent.append(kw["json"]["documents"]) or httpx.Response(
        500, request=httpx.Request("POST", url), json={"error": {"message": "out of memory"}}))
    reply = sent.search({"report.pdf": pdf_bytes([page(FIRST, *[FILL] * 30)])})
    assert reply["rerank"]["ran"] is False and "fused order kept" in reply["rerank"]["why"] and len(sent) == 1
