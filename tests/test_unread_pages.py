# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia
"""A scan bound into a typed PDF: the index cannot rank it, and says so."""
from __future__ import annotations

import pytest

from tests.doc_factory import pdf_bytes


@pytest.fixture
def root(tmp_path, monkeypatch):
    from silica_core import core
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    # a typed act, its notice of service scanned on pages 2 and 3, a blank verso, a typed end
    (tmp_path / "act.pdf").write_bytes(pdf_bytes(["The claimant asks for damages.", None, None, "", "Signed in Rome."]))
    (tmp_path / "typed.pdf").write_bytes(pdf_bytes(["A typed page.", "", "Another."]))
    core.build_index()
    return core


def test_the_listing_names_the_pages_the_index_could_not_read(root):
    listed = root.files()
    rows = {f["path"]: f for f in listed["files"]}
    assert rows["act.pdf"]["status"] == "indexed" and rows["act.pdf"]["unread_pages"] == "2-3"
    assert "unread_pages" not in rows["typed.pdf"], "a blank page is not a page nobody read"
    assert listed["unread_pages"] == {"files": 1, "pages": 2}
    # whatever the filter, as `counts` is
    assert root.files(status="unconverted")["unread_pages"] == {"files": 1, "pages": 2}
    assert "unread_pages" not in root._run_files(within=["typed.pdf"])


def test_reading_a_scanned_page_is_an_error_and_not_an_empty_page(root):
    said = root.read("act.pdf", section="p. 2")["error"]
    assert said["code"] == "unconverted" and "p. 2 of act.pdf" in said["hint"] and "mineru" in said["hint"]
    blank = root.read("act.pdf", section="p. 4")
    assert "error" not in blank and not blank["text"].strip()
    assert root.read("act.pdf", section="p. 1")["unread_pages"] == "2-3"
    assert "unread_pages" not in root.read("typed.pdf")


def test_a_replaced_pdf_is_looked_at_again_and_an_unchanged_one_is_not(root, tmp_path, monkeypatch):
    import os

    root.files()
    looked = []
    real = root._holds_something
    monkeypatch.setattr(root, "_holds_something", lambda full, pages: looked.append(full.name) or real(full, pages))
    root.files()
    assert looked == []
    (tmp_path / "act.pdf").write_bytes(pdf_bytes(["The claimant asks for damages.", "Typed now.", "Typed now.", "", None]))
    later = (tmp_path / "act.pdf").stat().st_mtime + 60
    os.utime(tmp_path / "act.pdf", (later, later))
    # the extraction is stamped with the clock, which a test's later file outruns
    monkeypatch.setattr(root._paths, "atomic_write_bytes", lambda p, b, _w=root._paths.atomic_write_bytes: (_w(p, b), os.utime(p, (later + 1, later + 1))))
    root.build_index()
    assert {f["path"]: f.get("unread_pages") for f in root.files()["files"]}["act.pdf"] == "5"
