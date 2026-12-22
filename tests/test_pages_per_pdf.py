# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""How many pages of one PDF a search shows when the caller does not say: half
of `k`, rounded up, so a report that answers over several pages is not cut at
two and still leaves room for a second document. Any other file: two."""
from __future__ import annotations

import collections

import pytest
from tests.doc_factory import pdf_bytes


@pytest.fixture
def root(tmp_path, monkeypatch):
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(CONFIG, "pdf_provider", "pdfium")
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    import silica_core.core as core
    core._section_cache.clear()
    (tmp_path / "report.pdf").write_bytes(pdf_bytes([f"The dam and the river, survey number {n} of the dam." for n in range(8)]))
    (tmp_path / "notes.md").write_text("".join(f"# Visit {n}\n\nThe dam on the river, visit {n}.\n\n" for n in range(8)), encoding="utf-8")
    (tmp_path / "other.md").write_text("# Mill\n\nThe mill by the dam has a long history of its own, told elsewhere.\n", encoding="utf-8")
    core.build_index()
    return core


def shown(reply: dict) -> dict[str, int]:
    return dict(collections.Counter(h["path"] for h in reply["hits"]))


@pytest.mark.parametrize("k, pages", [(5, 3), (10, 5), (2, 2)])
def test_a_pdf_takes_half_of_the_hits_and_a_note_two(root, k, pages):
    got = shown(root.silica_search("dam river", k=k))
    assert got.get("report.pdf", 0) <= pages and got.get("notes.md", 0) <= 2
    if k > 2:
        assert got == {"report.pdf": pages, "notes.md": 2, **({"other.md": 1} if k == 10 else {})}


def test_a_limit_the_caller_gives_holds_for_every_file(root):
    assert shown(root.silica_search("dam river", k=10, per_doc=2)) == {"report.pdf": 2, "notes.md": 2, "other.md": 1}


def test_the_library_and_the_shell_have_the_same_default(root, tmp_path, capsys):
    import json

    from silica_core import Engine, cli
    assert cli.main(["--vault", str(tmp_path), "search", "dam river", "-k", "10"]) in (0, None)
    assert shown(json.loads(capsys.readouterr().out))["report.pdf"] == 5
    assert shown(Engine(str(tmp_path)).search("dam river", k=10))["report.pdf"] == 5
