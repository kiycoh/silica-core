"""A PDF reader installed in place of PDFium, and the document-text read: the
reader's name tags the extraction cache, so text one reader extracted is
never served as another's, and the read answers outside an allow-list as
for a file that is not there (spec goals 4 and 5)."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import orjson
import pytest

import silica_core.core as core
from silica_core.config import CONFIG
from tests.doc_factory import pdf_bytes


class FakeReader:
    name = "fake/1"

    def __init__(self, pages=("page one", "page two"), raises: Exception | None = None):
        self.pages, self.raises, self.calls = list(pages), raises, 0

    def __call__(self, full: Path) -> list[str]:
        self.calls += 1
        if self.raises is not None:
            raise self.raises
        return self.pages


@pytest.fixture
def pdf_root(tmp_path, monkeypatch) -> Path:
    # monkeypatch puts the module's reader back at teardown even after a test
    # assigns it directly, so no installed reader leaks into another test
    monkeypatch.setattr(core, "_PDF_READER", None)
    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    (tmp_path / "doc.pdf").write_bytes(pdf_bytes(["pdfium page one", "pdfium page two"]))
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "a.md").write_text("# A\n\nnote text\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def fake_reader() -> FakeReader:
    return FakeReader()


def test_an_installed_reader_reads_and_tags_the_cache(pdf_root, fake_reader):
    core._PDF_READER = fake_reader
    text, pages, reason = core._pdf_text("doc.pdf", pdf_root / "doc.pdf")
    assert text.startswith("page one") and len(pages) == 2 and reason == ""
    cache = core._extract_cache("doc.pdf")
    assert orjson.loads(cache.with_suffix(".json").read_bytes()) == {
        "reader": "fake/1", "pages": pages, "sha256": hashlib.sha256(cache.read_bytes()).hexdigest()}


def test_a_cache_from_another_reader_is_read_again(pdf_root, fake_reader):
    core._PDF_READER = None
    assert core._pdf_text("doc.pdf", pdf_root / "doc.pdf")[0].startswith("pdfium page one")
    core._PDF_READER = fake_reader
    assert core._pdf_text("doc.pdf", pdf_root / "doc.pdf")[0].startswith("page one")
    assert fake_reader.calls == 1
    assert core._pdf_text("doc.pdf", pdf_root / "doc.pdf")[0].startswith("page one")
    assert fake_reader.calls == 1  # its own cache is served


def test_the_builtin_reader_writes_the_bare_page_list_older_versions_read(pdf_root):
    # silica-core 0.13 and 0.14 run beside this one on the same root and
    # SILICA_HOME (the plugin next to a host): they read the map as the page
    # list itself, and a tagged map failed their read of the PDF until it changed
    core._pdf_text("doc.pdf", pdf_root / "doc.pdf")
    saved = orjson.loads(core._extract_cache("doc.pdf").with_suffix(".json").read_bytes())
    assert saved == [{"page": 1, "line": 1, "offset": 0}, {"page": 2, "line": 3, "offset": 17}]


def test_a_page_opens_at_the_same_place_from_the_cache(pdf_root):
    # PDFium ends a line with CRLF. Up to 0.14.1 the cache was read in text
    # mode, which made it one character while the offsets counted two, so every
    # page opened one character late for each line before it: on a 90-page
    # paper the last page was 4,618 characters off and 22 pages opened on
    # another page's text (2026-12-12). The first read was right, so only a
    # second one shows it.
    (pdf_root / "doc.pdf").write_bytes(pdf_bytes(["one\ntwo\nthree\nfour", "second page"]))
    first = core._pdf_text("doc.pdf", pdf_root / "doc.pdf")
    assert "\r\n" in first[0]
    text, pages, _reason = core._pdf_text("doc.pdf", pdf_root / "doc.pdf")
    assert (text, pages) == first[:2]
    assert text[pages[1]["offset"]:].startswith("second page")


def test_a_legacy_bare_list_is_the_builtin_readers(pdf_root, monkeypatch):
    cache = core._extract_cache("doc.pdf")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text("cached by 0.14\n\n", encoding="utf-8")
    cache.with_suffix(".json").write_bytes(orjson.dumps([{"page": 1, "line": 1, "offset": 0}]))
    old = cache.stat().st_mtime - 60
    os.utime(pdf_root / "doc.pdf", (old, old))

    def no_pdfium(*_a, **_k):
        raise AssertionError("PDFium was called for a cache it wrote")
    import pypdfium2
    monkeypatch.setattr(pypdfium2, "PdfDocument", no_pdfium)
    assert core._pdf_text("doc.pdf", pdf_root / "doc.pdf") == (
        "cached by 0.14\n\n", [{"page": 1, "line": 1, "offset": 0}], "")

    core._PDF_READER = reader = FakeReader()
    assert core._pdf_text("doc.pdf", pdf_root / "doc.pdf")[0].startswith("page one")
    assert reader.calls == 1  # a bare list is PDFium's, never another reader's


def test_a_reader_error_is_shown_other_exceptions_only_by_type(pdf_root):
    core._PDF_READER = FakeReader(raises=core.PdfReaderError("encrypted"))
    assert core._pdf_text("doc.pdf", pdf_root / "doc.pdf") == ("", [], "unreadable: encrypted")
    core._PDF_READER = FakeReader(raises=OSError("/home/x/doc.pdf"))
    assert core._pdf_text("doc.pdf", pdf_root / "doc.pdf") == ("", [], "unreadable: OSError")


def test_the_builtin_readers_error_keeps_pdfiums_words(pdf_root):
    (pdf_root / "scan.pdf").write_bytes(b"%PDF-1.4\0binary")
    assert core._pdf_text("scan.pdf", pdf_root / "scan.pdf") == (
        "", [], "unreadable: Failed to load document (PDFium: Data format error).")


def test_document_text_serves_a_pdf_and_a_note(pdf_root, fake_reader):
    core._PDF_READER = fake_reader
    doc = core._document_text("doc.pdf", within=["doc.pdf"])
    assert isinstance(doc, core.DocumentText)
    assert doc.text.startswith("page one") and len(doc.pages) == 2 and doc.reason == ""
    assert core._document_text("notes/a.md") == ("# A\n\nnote text\n", [], "")


def test_document_text_outside_the_list_is_not_found(pdf_root):
    with pytest.raises(FileNotFoundError) as outside:
        core._document_text("doc.pdf", within=["other"])
    with pytest.raises(FileNotFoundError) as missing:
        core._document_text("gone.pdf")
    assert str(outside.value) == f"doc.pdf is not a file under {pdf_root}"
    assert str(missing.value) == f"gone.pdf is not a file under {pdf_root}"


def test_document_text_through_a_link_out_of_the_list_is_not_found(pdf_root, tmp_path_factory):
    (pdf_root / "notes" / "to_doc.pdf").symlink_to(pdf_root / "doc.pdf")
    with pytest.raises(FileNotFoundError):
        core._document_text("notes/to_doc.pdf", within=["notes"])
    away = tmp_path_factory.mktemp("away") / "x.md"
    away.write_text("outside the root", encoding="utf-8")
    (pdf_root / "notes" / "away.md").symlink_to(away)
    with pytest.raises(FileNotFoundError, match="notes/away.md is not a file under"):
        core._document_text("notes/away.md", within=["notes"])


def test_document_text_of_a_name_ending_in_digits_is_not_found(pdf_root):
    (pdf_root / "notes" / "a.md#3").write_text("a file named like a code unit", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        core._document_text("notes/a.md#3", within=["notes/a.md"])


def _fresh_cache_with(pdf_root, *, text: bytes | None = None, saved: object = None) -> None:
    """Rewrite one file of doc.pdf's extraction, keeping it newer than the PDF."""
    cache = core._extract_cache("doc.pdf")
    if text is not None:
        cache.write_bytes(text)
    if saved is not None:
        cache.with_suffix(".json").write_bytes(orjson.dumps(saved))
    old = cache.stat().st_mtime - 60
    os.utime(pdf_root / "doc.pdf", (old, old))


def test_text_overwritten_under_a_valid_map_is_read_again(pdf_root, fake_reader):
    # a crash between the two writes, or another reader writing its text
    # between this reader's text and map, leaves a map over text it never mapped.
    # A host reader's map: PDFium's is the bare list, which carries no hash
    core._PDF_READER = fake_reader
    core._pdf_text("doc.pdf", pdf_root / "doc.pdf")
    _fresh_cache_with(pdf_root, text=b"another reader's text\n\n")
    assert core._pdf_text("doc.pdf", pdf_root / "doc.pdf")[0].startswith("page one")
    assert fake_reader.calls == 2


def test_a_map_whose_pages_are_not_a_list_is_read_again(pdf_root, fake_reader):
    # a host reader's map, the only one with a `pages` key (PDFium's is the bare list)
    core._PDF_READER = fake_reader
    core._pdf_text("doc.pdf", pdf_root / "doc.pdf")
    saved = orjson.loads(core._extract_cache("doc.pdf").with_suffix(".json").read_bytes())
    _fresh_cache_with(pdf_root, saved={**saved, "pages": None})
    text, pages, _reason = core._pdf_text("doc.pdf", pdf_root / "doc.pdf")
    assert text.startswith("page one") and len(pages) == 2 and fake_reader.calls == 2


def test_a_tagged_map_without_a_hash_is_served_for_its_own_reader_only(pdf_root, fake_reader):
    # a host wrote {"reader", "pages"} before the hash existed; its caches must not be re-extracted
    cache = core._extract_cache("doc.pdf")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text("cached by the agent\n\n", encoding="utf-8")
    pages = [{"page": 1, "line": 1, "offset": 0}]
    _fresh_cache_with(pdf_root, saved={"reader": "fake/1", "pages": pages})
    core._PDF_READER = fake_reader
    assert core._pdf_text("doc.pdf", pdf_root / "doc.pdf") == ("cached by the agent\n\n", pages, "")
    assert fake_reader.calls == 0
    core._PDF_READER = None  # the same map is not PDFium's
    assert core._pdf_text("doc.pdf", pdf_root / "doc.pdf")[0].startswith("pdfium page one")


def test_a_map_carrying_a_wrong_hash_is_still_read_again(pdf_root, fake_reader):
    cache = core._extract_cache("doc.pdf")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text("cached\n\n", encoding="utf-8")
    _fresh_cache_with(pdf_root, saved={"reader": "fake/1", "pages": [], "sha256": "0" * 64})
    core._PDF_READER = fake_reader
    assert core._pdf_text("doc.pdf", pdf_root / "doc.pdf")[0].startswith("page one")
    assert fake_reader.calls == 1
