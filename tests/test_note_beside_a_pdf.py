# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""A `.md` of the same name beside a PDF is its conversion only when it says so
(`source_sha256`) or holds its text. A note written about the PDF hid it: 424
PDFs of one vault, none of whose words a search could find (2026-12-23)."""
from __future__ import annotations

import hashlib
import os
from types import SimpleNamespace

import orjson
import pytest
from tests.doc_factory import pdf_bytes

PAGES = ["The turbine of the northern dam was replaced in March after a crack in its shaft.",
         "The council met twice in April and voted the money for a second sluice gate."]
ABOUT = "# Dam\n\nLesson card. Watch the video, then read the [PDF](dam.pdf).\n"
TEXT = "# Dam\n\n" + "\n\n".join(PAGES) + "\n"


def write(path, text, at=None):
    path.write_text(text, encoding="utf-8")
    if at is not None:
        os.utime(path, (at, at))


@pytest.fixture
def root(tmp_path, monkeypatch):
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    folder = tmp_path / "root"
    folder.mkdir()
    monkeypatch.setattr(CONFIG, "vault_path", str(folder))
    monkeypatch.setattr(CONFIG, "pdf_provider", "pdfium")
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / "idx": _d)
    import silica_core.core as core
    core._section_cache.clear()
    (folder / "dam.pdf").write_bytes(pdf_bytes(PAGES))

    def rows(**kw):
        return {f["path"]: {k: v for k, v in f.items() if k not in ("path", "bytes")} for f in core._run_files(**kw)["files"]}
    return SimpleNamespace(core=core, folder=folder, index=tmp_path / "idx", rows=rows, counts=lambda: core.silica_files()["counts"],
                           found=lambda q, **kw: [h["path"] for h in core._run_search(q, **kw)["hits"]])


def test_a_pdf_with_a_note_about_it_is_found_by_the_words_only_it_holds(root):
    write(root.folder / "dam.md", ABOUT)
    assert root.found("turbine shaft crack") == ["dam.pdf"]
    assert root.found("lesson card video") == ["dam.md"]


def test_the_listing_has_both_files_indexed_and_calls_neither_converted(root):
    write(root.folder / "dam.md", ABOUT)
    assert root.rows() == {"dam.md": {"status": "changed"}, "dam.pdf": {"status": "changed"}}, "nothing has read them yet"
    root.core.build_index()
    assert root.rows() == {"dam.md": {"status": "indexed"}, "dam.pdf": {"status": "indexed"}}
    assert root.counts() == {"indexed": 2, "changed": 0, "excluded": 0, "failed": 0, "unconverted": 0}
    assert root.core.index_state()["state"] == "ready"


def test_a_read_of_it_serves_the_pdfs_own_text(root):
    write(root.folder / "dam.md", ABOUT)
    for _ in range(2):  # before any index, then after it
        reply = root.core.silica_read("dam.pdf", section="p. 2")
        assert reply["path"] == "dam.pdf" and "sluice gate" in reply["text"] and reply["pages"] == 2
        root.core.build_index()


def test_a_pdf_of_a_few_words_is_not_taken_for_converted(root):
    # every word of a title page is in any note that quotes the title
    (root.folder / "dam.pdf").write_bytes(pdf_bytes(["The northern dam project"]))
    write(root.folder / "dam.md", "# The northern dam project\n\nLesson card.\n")
    root.core.build_index()
    assert root.rows()["dam.pdf"]["status"] == "indexed"


def test_an_old_conversion_with_no_hash_is_still_indexed_once(root):
    write(root.folder / "dam.md", TEXT)
    assert root.found("turbine shaft crack") == ["dam.md"]
    assert root.rows() == {"dam.md": {"status": "indexed"}, "dam.pdf": {
        "status": "excluded", "reason": "converted: dam.md", "source_state": "unverifiable"}}
    assert root.core.silica_read("dam.pdf")["path"] == "dam.md"
    assert root.core.index_state() | {"built_at": 0} == {"state": "ready", "docs": 1, "built_at": 0, "pending": 0}


def test_a_conversion_with_its_hash_stands_and_the_pdf_is_never_opened(root, monkeypatch):
    digest = hashlib.sha256((root.folder / "dam.pdf").read_bytes()).hexdigest()
    write(root.folder / "dam.md", f'---\nsource_file: "dam.pdf"\nsource_sha256: "{digest}"\n---\n# Read by another tool\n')
    monkeypatch.setattr(root.core, "_pdf_text", lambda *a: pytest.fail("the PDF was opened"))
    converted = {"status": "excluded", "reason": "converted: dam.md", "source_state": "current"}
    assert root.rows()["dam.pdf"] == converted, "before any index too"
    assert root.core.silica_read("dam.pdf")["path"] == "dam.md"
    assert root.found("another tool") == ["dam.md"]
    assert root.rows()["dam.pdf"] == converted and root.core.index_state()["state"] == "ready"


def test_the_verdict_is_kept_and_no_search_opens_the_pdf_again(root, monkeypatch):
    write(root.folder / "dam.md", TEXT)
    root.core.build_index()
    monkeypatch.setattr(root.core, "_KEPT_STAMPS", None)  # another process
    monkeypatch.setattr(root.core, "_pdf_text", lambda *a: pytest.fail("the PDF was opened"))
    assert root.found("turbine shaft crack") == ["dam.md"] and root.rows()["dam.pdf"]["status"] == "excluded"


def test_a_note_that_changes_is_judged_again_both_ways(root):
    write(root.folder / "dam.md", ABOUT, at=1_700_000_000)
    assert root.found("turbine shaft crack") == ["dam.pdf"]
    write(root.folder / "dam.md", TEXT, at=1_700_000_100)
    assert root.found("turbine shaft crack") == ["dam.md"], "a conversion pasted over the card"
    assert root.rows()["dam.pdf"]["status"] == "excluded"
    write(root.folder / "dam.md", ABOUT, at=1_700_000_200)
    assert root.found("turbine shaft crack") == ["dam.pdf"]
    (root.folder / "dam.md").unlink()
    assert root.found("turbine shaft crack") == ["dam.pdf"]


def test_an_index_from_before_finds_every_hidden_pdf_at_the_next_search(root, monkeypatch):
    names = [f"dam{n}" for n in range(root.core.STALE_BUDGET + 5)]
    for name in names:
        write(root.folder / f"{name}.md", ABOUT)
    root.core.build_index()  # what an older version left: the notes alone, and nothing said of the PDFs
    meta = orjson.loads((root.index / "stamps.json").read_bytes())
    meta.pop("beside", None)
    (root.index / "stamps.json").write_bytes(orjson.dumps(meta))
    for n, name in enumerate(names):
        (root.folder / f"{name}.pdf").write_bytes(pdf_bytes([*PAGES, f"The marker of this one is quagga{n}, said on its own page."]))
    monkeypatch.setattr(root.core, "_KEPT_STAMPS", None)
    assert root.found("quagga54") == ["dam54.pdf"]
    assert root.core.index_state()["pending"] == 0


def test_an_older_version_on_the_same_index_is_put_right_at_the_next_search(root, monkeypatch):
    names = [f"dam{n}" for n in range(root.core.STALE_BUDGET + 5)]
    for name in names:
        write(root.folder / f"{name}.md", ABOUT)
        (root.folder / f"{name}.pdf").write_bytes(pdf_bytes(PAGES))
    root.core.build_index()
    # it takes out what its own walk leaves out, and keeps the keys it does not know
    monkeypatch.setattr(root.core, "_KEPT_STAMPS", None)
    root.core.build_index(live={r: mt for r, mt in root.core._notes().items() if r.endswith(".md") or r == "dam.pdf"})
    assert "dam54.pdf" not in orjson.loads((root.index / "stamps.json").read_bytes())["stamps"]
    monkeypatch.setattr(root.core, "_KEPT_STAMPS", None)
    from silica_core import embeddings
    asked, build = [], root.core.build_index
    monkeypatch.setattr(embeddings, "lazy_embed", lambda: True)  # a server with its vectors ready
    monkeypatch.setattr(root.core, "build_index", lambda **kw: asked.append(kw["embed"]) or build(**{**kw, "embed": False}))
    root.found("turbine shaft crack")
    assert root.rows()["dam54.pdf"]["status"] == "indexed"
    assert asked == [False], "the words before the answer; the vectors of so many PDFs would be minutes"


def test_a_note_outside_the_list_changes_nothing_of_the_pdf(root):
    write(root.folder / "dam.md", ABOUT)
    root.core.build_index()
    within = ["dam.pdf"]
    assert root.rows(within=within) == {"dam.pdf": {"status": "indexed"}}
    reply = root.core._run_search("turbine shaft crack", within=within)
    assert [h["path"] for h in reply["hits"]] == ["dam.pdf"] and reply["scope"].get("unconverted", 0) == 0
    assert root.core._run_read("dam.pdf", within=within)["path"] == "dam.pdf"
    assert root.core.unreadable(within=within)["files"] == []


def test_the_note_still_stands_for_a_file_with_no_text_of_its_own(root):
    # a scan and a film have no word a search could miss: what is beside them is all there is to serve
    (root.folder / "dam.pdf").write_bytes(pdf_bytes(["", ""]))
    (root.folder / "film.mp4").write_bytes(b"\0film")
    for name in ("dam", "film"):
        write(root.folder / f"{name}.md", ABOUT)
    root.core.build_index()
    for path in ("dam.pdf", "film.mp4"):
        assert root.rows()[path]["status"] == "excluded" and root.core.silica_read(path)["path"].endswith(".md")
    assert root.core.index_state()["state"] == "ready"


def listed(source_file: object, flag: str = "document: true\n") -> str:
    """The note silica-agent leaves beside a long PDF it cut on a laptop: no hash and none of the text."""
    return f'---\n{flag}source_file: "{source_file}"\n---\nThe 2 parts of dam.pdf, in order.\n\n- [[dam-1-part]] (pages 1 to 1)\n- [[dam-2-part]] (pages 2 to 2)\n'


def cut(root, note: str) -> None:
    (root.folder / "dam").mkdir()
    for n, page in enumerate(PAGES, 1):
        write(root.folder / "dam" / f"dam-{n}-part.md", f'---\nsource_file: "{root.folder / "dam.pdf"}"\n---\n{page}\n')
    write(root.folder / "dam.md", note)


@pytest.mark.parametrize("named", ["absolute", "relative", "of another machine"])
def test_a_long_pdf_cut_into_parts_with_no_hash_is_indexed_by_its_parts_alone(root, named):
    cut(root, listed({"absolute": root.folder / "dam.pdf", "relative": "dam.pdf", "of another machine": "/srv/old/dam.pdf"}[named]))
    assert root.rows()["dam.pdf"]["reason"] == "converted: dam.md", "before any index too"
    assert root.found("turbine shaft crack") == ["dam/dam-1-part.md"]
    assert root.rows()["dam.pdf"] == {"status": "excluded", "reason": "converted: dam.md", "source_state": "unverifiable"}
    assert root.counts()["indexed"] == 3 and root.core.silica_read("dam.pdf")["path"] == "dam.md"


@pytest.mark.parametrize("named", ["other.pdf", "sub/dam.pdf", "gone.pdf"])
def test_a_list_that_names_another_pdf_does_not_stand_for_this_one(root, named):
    (root.folder / "sub").mkdir()
    for other in ("other.pdf", "sub/dam.pdf"):
        (root.folder / other).write_bytes(pdf_bytes(["Another text altogether."]))
    write(root.folder / "dam.md", listed(named))
    assert root.found("turbine shaft crack") == ["dam.pdf"] and root.rows()["dam.pdf"] == {"status": "indexed"}


def test_a_list_that_names_a_pdf_outside_the_list_of_paths_does_not_stand(root):
    (root.folder / "sub").mkdir()
    (root.folder / "sub/dam.pdf").write_bytes(pdf_bytes(["Another text altogether."]))
    write(root.folder / "dam.md", listed("sub/dam.pdf"))
    within = ["dam.md", "dam.pdf"]
    for _ in range(2):  # before any index, then after it
        assert root.core._run_read("dam.pdf", within=within)["path"] == "dam.pdf"
        root.core.build_index()
    assert root.rows(within=within)["dam.pdf"] == {"status": "indexed"}


def test_a_note_that_names_the_pdf_and_is_no_list_is_judged_by_its_text(root):
    write(root.folder / "dam.md", listed("dam.pdf", flag=""), at=1_700_000_000)
    assert root.found("turbine shaft crack") == ["dam.pdf"]
    write(root.folder / "dam.md", listed("dam.pdf", flag="") + TEXT, at=1_700_000_100)
    assert root.found("turbine shaft crack") == ["dam.md"]
