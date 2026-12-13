# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""A server on this machine is asked directly, whatever HTTP_PROXY says: httpx
sends 127.0.0.1 to the proxy too unless NO_PROXY names it. Behind a company's
proxy the installed models never answered `/health`, and a proxy on this machine
read every section and every question (review of 2026-12-13)."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from silica_core import embeddings, models, rerank
from silica_core.config import CONFIG


class _Answers(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def _say(self, body: dict) -> None:
        self.server.paths.append(self.path)
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self._say({"data": [{"id": "served.gguf"}]})

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self._say({"data": [{"index": 0, "embedding": [1.0, 0.0]}], "results": [{"index": 0, "relevance_score": 0.5}]})


def _serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Answers)
    server.paths = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def server(monkeypatch):
    """The model's server, and a proxy named for everything that would answer in its place."""
    ours, proxy = _serve(), _serve()
    for name in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    for name in ("HTTP_PROXY", "http_proxy"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.server_port}")
    ours.proxy = proxy
    yield ours
    for one in (ours, proxy):
        one.shutdown()
        one.server_close()


def test_the_health_of_an_installed_server(server):
    assert models._status(server.server_port) == 200
    assert server.paths == ["/health"] and server.proxy.paths == []


@pytest.mark.parametrize("kind", ["embed", "rerank"])
def test_the_first_requests_to_an_installed_server(server, kind):
    models._first_answer(kind, {"port": server.server_port, "model": "/models/served.gguf"})
    assert len(server.paths) > 1 and server.proxy.paths == []


def test_the_texts_for_an_embedder_on_this_machine(server, monkeypatch):
    monkeypatch.setattr(CONFIG, "embedding_base_url", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setattr(CONFIG, "embedding_model", "fake")
    assert embeddings.embed_texts(["a"]) == [[1.0, 0.0]]
    assert server.paths == ["/v1/embeddings"] and server.proxy.paths == []


def test_the_texts_for_an_embedder_elsewhere_still_go_through_the_proxy(server, monkeypatch):
    monkeypatch.setattr(CONFIG, "embedding_base_url", "http://embedder.example/v1")
    monkeypatch.setattr(CONFIG, "embedding_model", "fake")
    assert embeddings.embed_texts(["a"]) == [[1.0, 0.0]]
    assert server.paths == [] and server.proxy.paths == ["http://embedder.example/v1/embeddings"]


def test_the_passages_for_the_reranker(server, monkeypatch):
    monkeypatch.setattr(CONFIG, "rerank_base_url", f"http://127.0.0.1:{server.server_port}/v1")
    assert rerank.scores("q", ["a"]) == [0.5]
    assert server.paths == ["/v1/rerank"] and server.proxy.paths == []
