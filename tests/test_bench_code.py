# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""scripts/bench_code.py: the hybrid arm never records a search by words alone as its own."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _mod():
    spec = importlib.util.spec_from_file_location("bench_code", ROOT / "scripts" / "bench_code.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _reply(dense: dict) -> dict:
    return {"hits": [{"path": "a.py", "line": 3, "section": "f"}], "dense": dense,
            "index": {"state": "ready"}, "terms_absent": []}


def test_the_hybrid_arm_stops_when_the_vectors_did_not_run(tmp_path, monkeypatch):
    import silica_core.core as core
    from silica_core.config import CONFIG

    # The arm sets the engine's configuration for its run: put back, or the tests after this one search with it.
    for name in ("vault_path", "index_code", "embedding_base_url", "embedding_model"):
        monkeypatch.setattr(CONFIG, name, getattr(CONFIG, name))
    task = {"root": str(tmp_path), "question": "where is f"}
    monkeypatch.setattr(core, "search", lambda *a, **k: _reply({"state": "no_vectors", "hint": "run `silica-core index --embed`"}))
    with pytest.raises(SystemExit, match="words alone.*no_vectors"):
        _mod().silica_arm(task, "hybrid", 10, 2)
    # The lexical arm asks for no vectors, so their absence is its normal state.
    hits, _chars, _ms, said = _mod().silica_arm(task, "lexical", 10, 2)
    assert [h["file"] for h in hits] == ["a.py"] and said["dense"] == "no_vectors"
    monkeypatch.setattr(core, "search", lambda *a, **k: _reply({"state": "ready"}))
    assert _mod().silica_arm(task, "hybrid", 10, 2)[3]["dense"] == "ready"
