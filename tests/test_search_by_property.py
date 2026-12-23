"""`prop=` on a listing and on a search (spec of 2026-12-13, section 2): what
ranks is narrowed to the notes that carry a value, under one ranking rule; what
the caller may see is still `within`'s to say, and nothing else's."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

import silica_core.core as core
from silica_core import Engine, embeddings, properties
from tests.test_engine import _restore_engine_state  # noqa: F401  (an autouse fixture)

PAST = 1_700_000_000
NOTES = {
    "a.md": ("status: open\ntags: [law, Vat]", "The invoice of January, and another invoice."),
    "b.md": ("Status: OPEN", "An invoice for the nursery."),
    "c.md": ("status: open\nhidden_key: x", "Invoice, invoice, invoice: the strongest of all."),
    "x/d.md": ("status: closed", "A closed invoice."),
    "e.md": ("", "An invoice with no property."),
    "f.md": ("status: [open", "An invoice whose properties are broken."),
}


def write(root: Path, rel: str, block: str, body: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text((f"---\n{block}\n---\n" if block else "") + f"# {path.stem}\n\n{body}\n", encoding="utf-8")
    os.utime(path, (PAST, PAST))


@pytest.fixture
def root(tmp_path) -> Path:
    for rel, (block, body) in NOTES.items():
        write(tmp_path / "root", rel, block, body)
    (tmp_path / "root" / "table.csv").write_text("status: open\ninvoice\n")
    return tmp_path / "root"


@pytest.fixture
def engine(root) -> Engine:
    return Engine(root)


def _with_vectors(monkeypatch, engine: Engine, cosines: dict) -> None:
    """The vectors' leg on, holding `cosines` by note."""
    engine.search("invoice")  # the words' index first, with no embedder
    monkeypatch.setattr(embeddings, "enabled", lambda: True)
    monkeypatch.setattr(embeddings, "load", lambda: ({}, None))
    monkeypatch.setattr(embeddings, "consent_needed", lambda: None)
    monkeypatch.setattr(embeddings, "section_cosines", lambda query, live: dict(cosines))
    monkeypatch.setattr(core, "_vector_name", lambda rel, off, title: 0)


def paths(reply: dict) -> list[str]:
    return [row["path"] for row in reply.get("hits", reply.get("files"))]


# --- the list says what may be seen, the filter only narrows it -------------

@pytest.mark.parametrize("linked", [False, True])
def test_the_filter_is_added_to_the_list_and_never_replaces_it(engine, root, tmp_path, linked):
    """`c.md` carries the value and is outside the list; so does, through a link
    inside the list, a file outside the root, which a search without a list serves."""
    if linked:
        write(tmp_path, "outside.md", "status: open\nhidden_key: x", "Invoice, invoice, invoice, from outside.")
        (root / "x" / "link.md").symlink_to(tmp_path / "outside.md")
        assert "x/link.md" in paths(engine.search("invoice", prop=["status: open"], k=9))
    within = ["a.md", "b.md", "x/"]
    found = engine.search("invoice", prop=["status: open"], within=within, k=9)
    assert sorted(paths(found)) == ["a.md", "b.md"]
    assert {row["path"] for row in found["documents"]} == {"a.md", "b.md"}
    assert found["scope"]["prop_docs"] == 2 and found["scope"]["within"] == 3
    assert paths(engine.files(prop=["status: open"], within=within)) == ["a.md", "b.md"]


def test_the_list_holds_even_if_the_set_named_a_note_outside_it(engine, monkeypatch):
    """The set is taken from the walk the list admitted, so the two checks cover
    for each other and the test above passes with either one gone. This is the second alone."""
    monkeypatch.setattr(properties, "matching", lambda walked, asked: properties.Matched(frozenset(NOTES), [], 0))
    _with_vectors(monkeypatch, engine, {("c.md", 0): 0.99, ("a.md", 0): 0.6})
    for query in ("invoice", "bill"):
        found = engine.search(query, prop=["status: open"], within=["a.md", "b.md"], k=9)
        assert {row["path"] for row in [*found["hits"], *found["documents"]]} <= {"a.md", "b.md"}
        assert found["hits"] and found["scope"]["docs"] == 2 and found["dense"]["docs"] == 1


def test_the_counts_and_the_map_say_nothing_of_a_note_outside_the_list(engine):
    within = ["a.md", "b.md", "x/"]
    for reply in (engine.search("invoice", prop=["hidden_key: x"], within=within),
                  engine.files(prop=["hidden_key: x"], within=within)):
        assert reply["scope"]["prop_docs"] == 0 and reply["scope"]["prop_unknown"] == ["hidden_key"]
        assert "prop_unreadable" not in reply["scope"]  # f.md is broken, and outside
        assert paths(reply) == []
    told = engine.properties(within=within)
    assert told == {"props": {"a.md": {"status": "open", "tags": ["law", "Vat"]}, "b.md": {"Status": "OPEN"},
                              "x/d.md": {"status": "closed"}}, "unreadable": [], "notes": 3}


def test_a_link_name_or_a_tag_outside_the_list_is_neither_matched_nor_counted(engine, root):
    write(root, "people/z.md", 'people: "[[People/Mario Rossi|Mario]]"\ntags: cucina/spezie', "An invoice for Mario.")
    within = ["a.md", "b.md", "x/"]
    for asked, unknown in (("people: Mario Rossi", ["people"]), ("people: [[People/Mario Rossi]]", ["people"]),
                           ("tags: cucina", [])):  # a.md, inside, carries `tags`
        for ask in (lambda **scope: engine.search("invoice", prop=[asked], **scope),
                    lambda **scope: engine.files(prop=[asked], **scope)):
            assert paths(ask()) == ["people/z.md"] and ask()["scope"]["prop_docs"] == 1
            told = ask(within=within)
            assert paths(told) == [] and told["scope"]["prop_docs"] == 0 and told["scope"]["prop_unknown"] == unknown


# --- one ranking rule --------------------------------------------------------

def test_a_filtered_search_ranks_as_a_root_of_only_those_notes(engine):
    ours, theirs = (engine.search("another invoice january", k=9, **scope) for scope in (
        {"prop": ["status: open"]}, {"within": ["a.md", "b.md", "c.md"]}))
    assert ours["hits"] == theirs["hits"] and len(ours["hits"]) == 3
    for key in ("documents", "candidates", "terms_absent"):
        assert ours[key] == theirs[key]
    assert ours["scope"]["docs"] == theirs["scope"]["docs"] == 3


def test_the_vectors_rank_only_the_notes_that_pass(engine, monkeypatch):
    _with_vectors(monkeypatch, engine, {("e.md", 0): 0.99, ("x/d.md", 0): 0.98, ("b.md", 0): 0.7, ("a.md", 0): 0.6})
    found = engine.search("bill", prop=["status: open"])
    assert found["dense"] == {"state": "ready", "docs": 2}
    assert list(dict.fromkeys(paths(found))) == ["b.md", "a.md"]
    assert {row["path"] for row in found["documents"]} == {"a.md", "b.md"}


def test_the_original_of_a_note_that_passes_stays_checkable(engine, root):
    (root / "act.pdf").write_bytes(b"%PDF-1.4\0act")
    sha = hashlib.sha256(b"%PDF-1.4\0act").hexdigest()
    write(root, "act.md", f"status: open\nsource_file: act.pdf\nsource_sha256: {sha}", "An invoice in an act.")
    hit = next(h for h in engine.search("act", prop=["status: open"])["hits"] if h["path"] == "act.md")
    assert hit["source"] == "act.pdf" and hit["source_state"] == "current"
    row = next(r for r in engine.files(prop=["status: open"])["files"] if r["path"] == "act.md")
    assert row["source_state"] == "current" and "act.pdf" not in paths(engine.files(prop=["status: open"]))


def test_a_cut_book_is_listed_under_its_own_file_with_the_parts_that_pass(engine, root):
    (root / "book.pdf").write_bytes(b"%PDF-1.4\0book")
    for n, status in enumerate(("open", "open", "closed"), 1):
        write(root, f"book/part{n}.md", f"status: {status}\nsource_file: book.pdf\nsource_sha256: {'ab' * 32}", "Zymurgy is the chemistry of fermentation.")
    found = engine.search("zymurgy", prop=["status: open"], k=9)
    assert sorted(paths(found)) == ["book/part1.md", "book/part2.md"]
    assert [(row["path"], row["parts"]) for row in found["documents"]] == [("book.pdf", 2)]


def test_only_the_notes_are_opened_or_asked_their_time(engine, root, monkeypatch):
    """A vault holds more attachments than notes, and the map is read at every page of a workspace."""
    (root / "photo.png").write_bytes(b"\x89PNG")
    asked = []
    monkeypatch.setattr(core, "_stat", lambda full: asked.append(str(full)) or os.stat(full))
    engine.properties()
    assert asked and all(name.endswith(".md") for name in asked)


# --- what the reply says -----------------------------------------------------

def test_all_the_criteria_hold_and_the_reply_names_them(engine):
    asked = ["status: open", "tags: vat"]
    found = engine.search("invoice", prop=asked)
    assert paths(found) == ["a.md"]
    assert found["scope"]["prop"] == asked and found["scope"]["prop_docs"] == 1
    assert found["scope"]["prop_unknown"] == [] and found["scope"]["prop_unreadable"] == 1
    assert found["scope"]["folder"] == "" and found["scope"]["docs"] == 1
    assert engine.files(prop=asked)["scope"] == {"prop": asked, "prop_docs": 1, "prop_unknown": [],
                                                 "prop_unreadable": 1}


def test_a_key_no_note_carries_is_named_and_a_value_none_has_is_no_error(engine):
    assert engine.search("invoice", prop=["statos: open"])["scope"]["prop_unknown"] == ["statos"]
    none = engine.search("invoice", prop=["status: none"])
    assert none["hits"] == [] and none["scope"]["prop_docs"] == 0 and none["scope"]["prop_unknown"] == []


def test_a_note_with_broken_properties_answers_no_filter_and_is_counted(engine):
    found = engine.search("invoice", prop=["status: open"], k=9)
    assert "f.md" not in paths(found) and found["scope"]["prop_unreadable"] == 1
    assert "f.md" in paths(engine.search("invoice", k=9)) and engine.properties()["unreadable"] == ["f.md"]


def test_a_folder_narrows_the_filter_and_its_counts(engine):
    found = engine.search("invoice", prop=["status: open"], folder="x")
    assert found["hits"] == [] and found["scope"]["prop_docs"] == 0 and "prop_unreadable" not in found["scope"]
    listed = engine.files(prop=["status: open"], folder="x")
    assert listed["files"] == [] and listed["total"] == 0 and listed["scope"]["prop_docs"] == 0
    assert paths(engine.search("invoice", prop=["status: closed"], folder="x")) == ["x/d.md"]
    assert list(engine.properties(folder="x")["props"]) == ["x/d.md"]


def test_the_listing_holds_and_counts_only_the_notes_that_pass(engine, root):
    engine.search("invoice")
    (root / ".hidden").mkdir()
    listed = engine.files(prop=["status: open"])
    assert paths(listed) == ["a.md", "b.md", "c.md"] and listed["total"] == 3
    assert listed["counts"] == {"indexed": 3, "changed": 0, "excluded": 0, "failed": 0, "unconverted": 0}
    assert listed["excluded_dirs"] == 0
    late = engine.files(prop=["status: open"], since="2099-01-01")
    assert late["files"] == [] and late["scope"]["prop_docs"] == 3


@pytest.mark.parametrize("none", [None, []])
def test_no_criterion_is_no_filter(engine, none):
    """Models send an empty list for an argument they do not use; `within=[]` still admits nothing."""
    assert engine.search("invoice", prop=none) == engine.search("invoice")
    assert engine.files(prop=none) == engine.files() and "scope" not in engine.files(prop=none)


def test_a_changed_property_is_seen_by_the_next_call(engine, root):
    assert paths(engine.files(prop=["status: open"])) == ["a.md", "b.md", "c.md"]
    write(root, "a.md", "status: closed", "The invoice of January.")
    assert paths(engine.files(prop=["status: open"])) == ["b.md", "c.md"]
    assert sorted(paths(engine.search("invoice", prop=["status: open"]))) == ["b.md", "c.md"]


# --- the two ways in ---------------------------------------------------------

def test_a_criterion_with_a_half_missing_is_refused_before_any_work(engine, monkeypatch):
    monkeypatch.setattr(core, "_walk_strings", lambda *a: pytest.fail("walked"))
    for call in (lambda: engine.search("invoice", prop=["status"]), lambda: engine.files(prop=["status"])):
        with pytest.raises(ValueError, match="key: value"):
            call()
    for reply in (core.silica_search("invoice", prop=["status"]), core.silica_files(prop=["status"])):
        assert reply["error"]["code"] == "bad_argument" and "'status'" in reply["error"]["hint"]


def test_the_two_tools_take_the_filter_and_never_show_the_list(engine):
    assert sorted(paths(core.silica_search("invoice", prop=["status: open"]))) == ["a.md", "b.md", "c.md"]
    assert paths(core.silica_files(prop=["status: open"])) == ["a.md", "b.md", "c.md"]
    from silica_core.tools import TOOLS
    for name in ("silica_search", "silica_files"):
        params = TOOLS[name].json_schema()["function"]["parameters"]
        assert params["properties"]["prop"]["type"] == "array" and "within" not in params["properties"]
        assert "prop" not in params.get("required", [])


# --- comparisons and order (design of 2026-12-23, stage 2) ---------------------

@pytest.fixture
def dated(root) -> Path:
    """Measure 4's: 50 notes with a date, 5 with a text in its place, 5 without the key; and one with it empty."""
    for i in range(50):
        write(root, f"dated/{i:02}.md", f"due: 2026-{1 + i * 7 % 12:02}-{1 + i % 28:02}", "An invoice.")
    for i in range(5):
        write(root, f"dated/text{i}.md", "due: TBD", "An invoice.")
        write(root, f"dated/bare{i}.md", "status: open", "An invoice.")
    write(root, "dated/empty.md", "due:", "An invoice.")
    return root


def test_what_carries_the_key_and_cannot_be_compared_is_counted(engine, dated):
    late = [f"dated/{i:02}.md" for i in range(50) if 1 + i * 7 % 12 >= 7]
    for reply in (engine.files(prop=["due >= 2026-07-01"]), engine.search("invoice", prop=["due >= 2026-07-01"], k=99),
                  core.silica_files(prop=["due >= 2026-07-01"])):
        assert sorted(paths(reply)) == late and reply["scope"]["prop_docs"] == len(late)
        assert reply["scope"]["prop_uncomparable"] == 5 and reply["scope"]["prop_unknown"] == []
    both = engine.files(prop=["due > 3", "due >= 2026-07-01"])["scope"]
    assert both["prop_docs"] == 0 and both["prop_uncomparable"] == 55  # a note is counted once
    assert "prop_uncomparable" not in engine.files(prop=["due: TBD"])["scope"]
    assert engine.files(prop=["duo > 3"])["scope"]["prop_unknown"] == ["duo"]
    scoped = engine.files(prop=["due >= 2026-07-01"], within=["dated/01.md", "dated/text1.md", "dated/bare1.md"])
    assert scoped["scope"]["prop_uncomparable"] == 1 and scoped["scope"]["prop_docs"] == 1 == scoped["total"]
