# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""The rerank extension: a cross-encoder that reads the query and each of a
search's fused sections together and reorders them, from a Jina/Cohere-shaped
rerank endpoint (llama-server started with `--reranking` serves one).

Off until `SILICA_RERANK_BASE_URL` names an endpoint. The URL is a base the
path is appended to, as `SILICA_EMBEDDING_BASE_URL` is: the documented base
`http://127.0.0.1:1241/v1` posts to `/v1/rerank`, the path Jina and Cohere
use, which llama-server serves beside its bare `/rerank`, so one base works
for llama-server and any Jina-compatible server alike.

Loopback only, with no consent path like the embeddings' one: those send a
note once at index time, this would send the query and up to
`SILICA_RERANK_POOL` sections of the user's files, one window of each and up
to two windows of each PDF page, on every search. A non-loopback base is
refused before anything is sent, and the reply says so.

The windowing lives in kernel/recall/rerank.py; this module is only the
client, because the kernel makes no network call (pyproject's import-linter
contract).
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from silica_core.config import CONFIG
from silica_core.embeddings import _LOCAL_HOSTS

# A search waits on this call. A pool of 20 is 20 windows of 800 characters,
# about 5k tokens, or up to 40 when all are pages of PDFs; past 10 s the
# reranker is treated as down and the fused order is served, so a stuck server
# slows each search by 10 s at most. A processor alone is past it with 20
# already: 15.6 s, and 27.7 for 35 or 36 (i9-14900HX, 8 threads, 2026-12-22).
_TIMEOUT_S = 10.0
# Why the pass is off in this process: one that timed out is not asked again,
# or a machine too slow for it would pay the 10 s at every search.
_off = ""


class TooLong(ValueError):
    """The server refused the whole request: one question and passage hold more tokens than it takes in a pass."""


def enabled() -> bool:
    return bool(CONFIG.rerank_base_url.strip())


def refused_host() -> str | None:
    """What a non-loopback base names, or None for loopback. Fails closed: a
    base whose host does not parse is refused, not taken for this machine
    (embeddings.remote_host reads an empty host as local)."""
    base = CONFIG.rerank_base_url.strip()
    host = (urlsplit(base).hostname or "").lower()
    return None if host in _LOCAL_HOSTS else (host or base)


def _post(url: str, body: dict) -> Any:
    import httpx

    # trust_env: httpx would send even 127.0.0.1 to HTTP_PROXY, and only this machine may read the passages
    r = httpx.post(url, json=body, timeout=_TIMEOUT_S, trust_env=False)
    if r.is_error and "too large to process" in r.text:  # llama-server's words, as embeddings._post reads them
        raise TooLong(r.text[:200])
    r.raise_for_status()
    return r.json()


def scores(query: str, documents: list[str]) -> list[float]:
    """One relevance score per document, in the order given, never the
    answer's order. Raises on a refused, slow or malformed answer, one that
    skips a document included: the caller keeps the order it had."""
    global _off
    import httpx

    from silica_core import models

    base = CONFIG.rerank_base_url.strip().rstrip("/")
    if why := _off or models.waiting(base):
        raise RuntimeError(why)
    try:
        reply = _post(base + "/rerank",
                      {"model": CONFIG.rerank_model, "query": query, "documents": documents,
                       "top_n": len(documents)})
    except httpx.TimeoutException as e:
        slow = f"the reranker took more than {_TIMEOUT_S:.0f} s and is off until "
        if models.is_ours(base):
            models.restart_if_ours(base)  # asked again behind the searches, with the time a card being prepared needs
            raise RuntimeError(slow + "it answers again") from e
        _off = slow + "restart"
        raise RuntimeError(_off) from e
    except httpx.ConnectError:
        models.restart_if_ours(base)  # for the next search; this one is served in the order it had
        raise
    if not isinstance(reply, dict) or not isinstance(reply.get("results"), list):
        raise ValueError(f"the reranker answered no results list: {str(reply)[:200]}")
    out: dict[int, float] = {}
    for row in reply["results"]:
        i = row.get("index")
        if not isinstance(i, int) or not 0 <= i < len(documents):
            raise ValueError(f"the reranker answered index {i!r} for {len(documents)} documents")
        out[i] = float(row["relevance_score"])
    if len(out) != len(documents):
        raise ValueError(f"the reranker scored {len(out)} of {len(documents)} documents")
    return [out[i] for i in range(len(documents))]
