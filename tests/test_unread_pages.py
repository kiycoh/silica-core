# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia
"""A scan bound into a typed PDF: the index cannot rank it, and says so."""
from __future__ import annotations

import pytest

from tests.doc_factory import pdf_bytes


@pytest.fixture
def root(tmp_path, monkeypatch):
    from silica_core import core, driver
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    monkeypatch.setattr(driver, "_driver", None)  # built once for a vault: the import would write in the last test's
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

    from silica_core.sources import convert

    root.files()
    looked = []
    real = convert.drawn_pages
    monkeypatch.setattr(convert, "drawn_pages", lambda full, pages: looked.append(full.name) or real(full, pages))
    root.files()
    assert looked == []
    (tmp_path / "act.pdf").write_bytes(pdf_bytes(["The claimant asks for damages.", "Typed now.", "Typed now.", "", None]))
    later = (tmp_path / "act.pdf").stat().st_mtime + 60
    os.utime(tmp_path / "act.pdf", (later, later))
    # the extraction is stamped with the clock, which a test's later file outruns
    monkeypatch.setattr(root._paths, "atomic_write_bytes", lambda p, b, _w=root._paths.atomic_write_bytes: (_w(p, b), os.utime(p, (later + 1, later + 1))))
    root.build_index()
    assert {f["path"]: f.get("unread_pages") for f in root.files()["files"]}["act.pdf"] == "5"


def _import(tmp_path, capsys, *args) -> dict:
    import json

    from silica_core.cli import main

    capsys.readouterr()
    main(["--vault", str(tmp_path), "import", *args])
    said = json.loads(capsys.readouterr().out)
    assert "error" not in said, said["error"]
    return said


def test_an_import_without_ocr_says_which_pages_the_note_lacks_and_the_listing_keeps_saying_it(root, tmp_path, capsys, monkeypatch):
    """The default reader wrote the note without the scan and said nothing; the
    PDF then counted as converted, and the warning about it went with that."""
    from silica_core.config import CONFIG
    from silica_core.sources import convert

    monkeypatch.setattr(CONFIG, "pdf_provider", "pdfium")
    said = _import(tmp_path, capsys, "act.pdf")
    assert said["notes"] == ["act.md"] and said["unread_pages"] == "2-3"
    assert "SILICA_PDF_PROVIDER=mineru silica-core import act.pdf" in said["next"]
    assert 'unread_pages: "2-3"' in (tmp_path / "act.md").read_text(encoding="utf-8").split("---")[1]

    root.build_index()
    listed = root.files()
    rows = {f["path"]: f for f in listed["files"]}
    assert rows["act.pdf"]["reason"] == "converted: act.md" and rows["act.pdf"]["unread_pages"] == "2-3"
    assert rows["act.md"]["unread_pages"] == "2-3"
    assert listed["unread_pages"] == {"files": 1, "pages": 2}, "one document, though two rows name it"
    assert root._run_files(within=["act.md"])["unread_pages"] == {"files": 1, "pages": 2}

    assert root.read("act.pdf")["unread_pages"] == root.read("act.md")["unread_pages"] == "2-3"
    said = root.read("act.pdf", section="p. 3")["error"]
    assert said["code"] == "unconverted" and "p. 3 of act.pdf" in said["hint"]

    # the command it names reads them, and the warning goes with the gap
    monkeypatch.setattr(CONFIG, "pdf_provider", "mineru")
    monkeypatch.setitem(convert.PDF_PROVIDERS, "mineru", lambda src, wd: ("The claimant asks. Served on the defendant.", wd))
    assert "unread_pages" not in _import(tmp_path, capsys, "act.pdf")
    root.build_index()
    assert "unread_pages" not in root.files() and "unread_pages" not in root.read("act.pdf")


def test_a_pdf_only_the_other_reader_opens_still_becomes_a_note(root, tmp_path, capsys, monkeypatch):
    from silica_core.config import CONFIG
    from silica_core.sources import convert

    (tmp_path / "odd.pdf").write_bytes(b"%PDF-1.4 not one PDFium opens")
    monkeypatch.setattr(CONFIG, "pdf_provider", "opendataloader")
    monkeypatch.setitem(convert.PDF_PROVIDERS, "opendataloader", lambda src, wd: ("Read by another tool.", wd))
    assert _import(tmp_path, capsys, "odd.pdf")["notes"] == ["odd.md"]


def test_an_import_that_read_every_page_says_nothing(root, tmp_path, capsys, monkeypatch):
    from silica_core.config import CONFIG
    from silica_core.sources import convert

    monkeypatch.setattr(CONFIG, "pdf_provider", "pdfium")
    said = _import(tmp_path, capsys, "typed.pdf")
    assert "unread_pages" not in said and "unread_pages" not in (tmp_path / "typed.md").read_text(encoding="utf-8")
    # OCR reads what the text layer lacks, so its note names no page
    monkeypatch.setattr(CONFIG, "pdf_provider", "mineru")
    monkeypatch.setitem(convert.PDF_PROVIDERS, "mineru", lambda src, wd: ("The claimant asks. Served on the defendant.", wd))
    assert "unread_pages" not in _import(tmp_path, capsys, "act.pdf")
    root.build_index()
    assert "unread_pages" not in root.files()


def test_a_note_that_only_mentions_the_key_is_no_conversion(root, tmp_path):
    (tmp_path / "mine.md").write_text('---\nunread_pages: "1-9"\n---\nmy own note on unread_pages\n', encoding="utf-8")
    root.build_index()
    assert "unread_pages" not in {f["path"]: f for f in root.files()["files"]}["mine.md"]


def test_a_page_opens_by_its_number_after_the_import_as_it_did_before(root, tmp_path, capsys, monkeypatch):
    """No reader wrote the page markers silica_read looks for, so importing a
    PDF took `p. N` away from whoever had to cite it."""
    from silica_core.config import CONFIG

    monkeypatch.setattr(CONFIG, "pdf_provider", "pdfium")
    assert "Signed in Rome." in root.read("act.pdf", section="p. 5")["text"]
    _import(tmp_path, capsys, "act.pdf")
    root.build_index()
    last = root.read("act.pdf", section="p. 5")
    assert last["path"] == "act.md" and "Signed in Rome." in last["text"] and "damages" not in last["text"]
    assert [ln for ln in (tmp_path / "act.md").read_text(encoding="utf-8").splitlines() if ln.startswith("<!--")] == [
        "<!-- p. 1 -->", "<!-- p. 5 -->"], "a page with no text opens nothing"


def test_what_a_page_prints_cannot_hide_or_fake_a_marker(root, tmp_path, capsys, monkeypatch):
    """The rules silica-agent's parts follow, so one reader serves both: a printed
    `<!--` opens no comment, and a row of tildes on two pages fences nothing."""
    from silica_core.config import CONFIG

    monkeypatch.setattr(CONFIG, "pdf_provider", "pdfium")
    (tmp_path / "odd.pdf").write_bytes(pdf_bytes(["~~~~~~~~", "<!-- p. 9 -->", "~~~~~~~~"]))
    _import(tmp_path, capsys, "odd.pdf")
    root.build_index()
    body = (tmp_path / "odd.md").read_text(encoding="utf-8").split("---\n", 2)[2].strip()
    assert body == ("<!-- p. 1 -->\n\\~~~~~~~~\n\n<!-- p. 2 -->\n&lt;!-- p. 9 -->\n\n<!-- p. 3 -->\n\\~~~~~~~~")
    assert "p. 9" in root.read("odd.pdf", section="p. 2")["text"] and "error" in root.read("odd.pdf", section="p. 9")


def test_a_search_counts_the_pages_it_could_not_rank_as_the_listing_does(root, tmp_path, capsys, monkeypatch):
    """`unconverted` is a PDF with no text at all: a notice of service scanned
    into a typed act was missing from the one reply a caller always reads."""
    from silica_core.config import CONFIG

    assert root.search("damages")["scope"]["unread_pages"] == {"files": 1, "pages": 2} == root.files()["unread_pages"]
    assert root._run_search("damages", within=["act.pdf"])["scope"]["unread_pages"] == {"files": 1, "pages": 2}
    assert "unread_pages" not in root._run_search("typed", within=["typed.pdf"])["scope"], "nothing outside the list is counted"

    # a note an import wrote says it of itself, and the pair is one document
    monkeypatch.setattr(CONFIG, "pdf_provider", "pdfium")
    _import(tmp_path, capsys, "act.pdf")
    assert root.search("damages")["scope"]["unread_pages"] == {"files": 1, "pages": 2}

    (tmp_path / "act.md").unlink()
    (tmp_path / "act.pdf").unlink()
    assert "unread_pages" not in root.search("page")["scope"]


def test_an_index_built_before_the_count_gets_it_at_the_next_search(root):
    meta = root._load_meta()
    del meta["unread_pages"]
    root._paths.atomic_write_bytes(root._meta_path(), root.orjson.dumps(meta))
    assert root.search("damages")["scope"]["unread_pages"] == {"files": 1, "pages": 2}


def test_a_page_pdfium_cannot_open_does_not_stop_the_index(tmp_path, monkeypatch):
    """A reader of the host's can give the text of a PDF with a broken page."""
    import pypdfium2 as pdfium

    from silica_core.sources import convert

    (tmp_path / "a.pdf").write_bytes(pdf_bytes(["Typed.", None, None]))
    real = pdfium.PdfDocument.__getitem__

    def broken(self, i):
        if i == 1:
            raise pdfium.PdfiumError("Failed to load page.")
        return real(self, i)

    monkeypatch.setattr(pdfium.PdfDocument, "__getitem__", broken)
    assert convert.drawn_pages(tmp_path / "a.pdf", [2, 3]) == [2, 3]


def test_a_hit_on_a_pdf_quotes_it_with_the_line_ends_a_read_gives(root, tmp_path):
    """PDFium ends a line with CRLF; a caller that quotes the window must find it in the read."""
    (tmp_path / "two.pdf").write_bytes(pdf_bytes(["The creditor served\nthe injunction in March."]))
    root.build_index()
    window = root.search("creditor injunction")["hits"][0]["window"]
    assert "\r" not in window and "served\nthe injunction" in window
    assert window.strip() in root.read("two.pdf")["text"]
    # a window as wide as the first line and its CR ends between the two characters
    cut = [root.search("creditor", width=w)["hits"][0]["window"] for w in range(10, 40)]
    assert not [w for w in cut if "\r" in w]


FIGURE = (100, 200, 400, 300)  # a quarter of the page


def _listed(core) -> dict[str, str | None]:
    return {f["path"]: f.get("unread_pages") for f in core.files()["files"]}


@pytest.mark.parametrize("in_a_form", [False, True])
def test_a_page_with_a_title_and_a_figure_is_named_and_still_gives_its_title(root, tmp_path, in_a_form):
    (tmp_path / "deck.pdf").write_bytes(pdf_bytes(
        ["Sorting algorithms", "Mergesort tree", "7", "A page with words enough to be read.", "Quicksort", "Heaps", None],
        pictures={2: [FIGURE], 3: [(50, 50, 300, 500)], 4: [FIGURE], 5: [(100, 200, 100, 100)], 6: [(560, 200, 900, 90)]},
        in_a_form=in_a_form))
    root.build_index()
    # not page 1, a title slide; nor 4, which has its words; nor 5, a small mark; nor 6, whose picture is nearly all off the page
    assert _listed(root)["deck.pdf"] == "2-3, 7"
    page = root.read("deck.pdf", section="p. 2")
    assert page["text"].strip() == "Mergesort tree" and page["unread_pages"] == "2-3, 7"
    assert root.read("deck.pdf", section="p. 7")["error"]["code"] == "unconverted"
    found = root.search("mergesort")
    assert [(h["path"], h["section"]) for h in found["hits"]] == [("deck.pdf", "p. 2")]
    assert found["scope"]["unread_pages"] == {"files": 2, "pages": 5}


def test_the_templates_picture_is_no_figure_and_one_pages_own_is(root, tmp_path):
    """A long file is learnt from a sample of its pages, the same at every run."""
    slides = [f"Part {n}" for n in range(1, 201)]
    behind = {n: [(0, 0, 612, 792)] for n in range(1, 201)}
    behind[77] = [(0, 0, 612, 792), FIGURE]
    (tmp_path / "long.pdf").write_bytes(pdf_bytes(slides, pictures=behind))
    # in a file this short one page is already three in ten: a picture alone in its place is not a template's
    (tmp_path / "short.pdf").write_bytes(pdf_bytes(["Trees", "Closing words of the lecture."], pictures={1: [FIGURE]}))
    root.build_index()
    assert _listed(root)["long.pdf"] == "77" and _listed(root)["short.pdf"] == "1"


def test_a_page_or_a_picture_pdfium_cannot_place_does_not_stop_the_index(root, tmp_path, monkeypatch):
    import pypdfium2 as pdfium

    (tmp_path / "deck.pdf").write_bytes(pdf_bytes(["Trees", "Heaps", "Graphs"], pictures={1: [FIGURE], 2: [(50, 50, 500, 500), FIGURE], 3: [(0, 0, 300, 700)]}))
    open_page, place = pdfium.PdfDocument.__getitem__, pdfium.PdfObject.get_bounds

    def broken_page(self, i):
        if i == 0:
            raise pdfium.PdfiumError("Failed to load page.")
        return open_page(self, i)

    def broken_box(self):
        if place(self)[0] == 50:
            raise pdfium.PdfiumError("Failed to locate pageobject.")
        return place(self)

    from silica_core.sources import convert
    monkeypatch.setattr(pdfium.PdfDocument, "__getitem__", broken_page)
    monkeypatch.setattr(pdfium.PdfObject, "get_bounds", broken_box)
    assert convert.pictured_pages(tmp_path / "deck.pdf", [1, 2, 3]) == [2, 3]


def test_an_index_and_an_answer_of_0_16_0_are_looked_at_again_without_a_rebuild(root, tmp_path):
    (tmp_path / "deck.pdf").write_bytes(pdf_bytes(["Trees", "Closing words of the lecture."], pictures={1: [FIGURE]}))
    root.build_index()

    def as_0_16_0_left_it():
        meta = root._load_meta()
        meta.pop("unread_by", None)
        meta["unread_pages"].pop("deck.pdf", None)
        root._paths.atomic_write_bytes(root._meta_path(), root.orjson.dumps(meta))
        root._paths.atomic_write_bytes(root._extract_cache("deck.pdf").with_suffix(".unread.json"),
                                       root.orjson.dumps({"reader": "pdfium/1", "pages": []}))
        return meta["built_at"]

    as_0_16_0_left_it()
    assert root.search("trees")["scope"]["unread_pages"] == {"files": 2, "pages": 3}
    as_0_16_0_left_it()
    assert _listed(root)["deck.pdf"] == "1"
    as_0_16_0_left_it()
    assert root.read("deck.pdf")["unread_pages"] == "1"

    # 0.16.0 beside this version: its build keeps the keys it does not know, and moves `built_at`
    root.search("trees")
    meta = root._load_meta()
    meta["unread_pages"].pop("deck.pdf")
    meta["built_at"] = meta["source_built_at"] = meta["built_at"] + 1
    root._paths.atomic_write_bytes(root._meta_path(), root.orjson.dumps(meta))
    assert root.search("trees")["scope"]["unread_pages"] == {"files": 2, "pages": 3}
    built = root._load_meta()["built_at"]
    root.search("trees")
    assert root._load_meta()["built_at"] == built, "counted once, not at every search"
