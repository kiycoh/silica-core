"""A search under `within` answers as a root holding only the allowed files:
the same hits, scores, coverage, word lists and counts. If a scoped reply
equals a standalone one, nothing outside the list reached it (spec decision 3)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

QUERIES = ["memtable compaction", "rossi compaction", "tiered flush", "rosi"]


def _strip(r: dict) -> dict:
    return {k: v for k, v in r.items() if k not in ("root", "index", "scope")}


@pytest.mark.parametrize("q", QUERIES)
def test_a_scoped_search_answers_as_a_root_of_only_those_files(two_roots, q):
    scoped = two_roots.search_full(q, within=["a"])
    alone = two_roots.search_alone(q)
    assert _strip(scoped) == _strip(alone)
    for count in ("docs", "unconverted", "failed"):
        assert scoped["scope"][count] == alone["scope"][count]
    assert scoped["scope"]["within"] == 1 and set(scoped["scope"]) == {"within", "docs", "unconverted", "failed"}
    assert scoped["index"] == {"state": alone["index"]["state"]}


def test_a_source_outside_the_list_is_never_named(two_roots):
    r = two_roots.search_full("compaction", within=["a"])
    rows = [*r["hits"], *r["documents"]]
    assert {h["path"] for h in r["hits"]} >= {"a/conv.md"}
    assert not any(row["path"].startswith("b/") or (row.get("source") or "").startswith("b/") for row in rows)
    conv = next(h for h in r["hits"] if h["path"] == "a/conv.md")
    assert conv.get("source") is None and conv["source_state"] == "unverifiable"


def test_a_word_found_only_outside_the_list_reads_absent_and_is_never_offered(two_roots):
    r = two_roots.search_full("rossi", within=["a"])
    assert "rossi" in r["terms_absent"] and "terms_near" not in r and "terms_absent_in_scope" not in r


def test_folder_narrows_inside_within_with_within_statistics(two_roots):
    r = two_roots.search_full("compaction", within=["a", "b"], folder="b")
    assert {h["path"].split("/")[0] for h in r["hits"]} == {"b"}
    assert r["scope"]["within"] == 2 and "terms_absent_in_scope" not in r


def test_an_empty_list_returns_no_hits(two_roots):
    r = two_roots.search_full("memtable", within=[])
    assert r["hits"] == [] and r["documents"] == [] and r["candidates"] == 0
    assert r["scope"] == {"within": 0, "docs": 0, "unconverted": 0, "failed": 0}
    assert set(r["index"]) == {"state"} and "terms_near" not in r and r["terms_absent"] == ["memtable"]


def test_an_entry_meaning_the_whole_root_is_refused(two_roots):
    with pytest.raises(ValueError):
        two_roots.search_full("memtable", within=[""])


# Unscoped calls whose replies were captured from the code before `within`
# existed (733bebe, 2026-12-11) into GOLDEN: the anti-goal is any change to
# them, and comparing `_run_search` with `silica_search` only proves forwarding.
UNSCOPED_CALLS = [("memtable compaction", {}), ("compaction", {"folder": "b"}), ("rossi compaction", {"folder": "a"}),
                  ("tiered flush", {"queries": ["memtable sizing", "rossi"]}),
                  ("compaction", {"exclude": ["a/one.md", "a/conv.md"]}), ("rosi", {}),
                  ("compaction", {"k": 2, "per_doc": 1, "width": 80})]
GOLDEN = Path(__file__).parent / "golden" / "unscoped_search_replies.json"


def _masked(r: dict) -> dict:
    """The reply without what a build or a machine sets: the absolute root and
    the wall-clock time of the index build."""
    return {**r, "root": "<root>", "index": {**r["index"], "built_at": "<built_at>"}}


def unscoped_replies(two_roots) -> list[dict]:
    from silica_core.core import silica_search

    two_roots.at(two_roots.full)
    return [json.loads(json.dumps(_masked(silica_search(q, **kw)))) for q, kw in UNSCOPED_CALLS]


def test_without_within_the_replies_are_those_before_within_existed(two_roots):
    assert unscoped_replies(two_roots) == json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert two_roots.search_full("compaction", within=None) == two_roots.core.silica_search("compaction")


def test_the_dense_leg_ranks_and_counts_only_allowed_documents(two_roots, monkeypatch):
    from silica_core import embeddings

    core = two_roots.core
    cosines = {("b/three.md", 0): 0.99, ("b/long.md", 0): 0.98, ("a/two.md", 0): 0.7, ("a/one.md", 0): 0.6}

    def rank(query, live):
        # what the vectors of the current root hold: a standalone root has no b/
        secs = {key: c for key, c in cosines.items() if (core._root() / key[0]).is_file()}
        best = sorted({rel: c for (rel, _o), c in secs.items()}.items(), key=lambda kv: (-kv[1], kv[0]))
        return best, secs

    monkeypatch.setattr(embeddings, "enabled", lambda: True)
    monkeypatch.setattr(embeddings, "load", lambda: ({}, None))
    monkeypatch.setattr(embeddings, "consent_needed", lambda: None)
    monkeypatch.setattr(embeddings, "rank", rank)
    scoped = two_roots.search_full("flush", within=["a"])
    alone = two_roots.search_alone("flush")
    assert scoped["dense"] == {"state": "ready", "docs": 2}
    assert not any(row["path"].startswith("b/") for row in [*scoped["hits"], *scoped["documents"]])
    assert _strip(scoped) == _strip(alone)
