"""A read, a listing, a walk or a version under `within` answers as a root
holding only the allowed files: a file outside the list reads as a file that
does not exist, and no count, row, cursor or `source` of a reply is computed
from one (spec decision 3, goal 5)."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

import pytest

MEMO = b"PK\0memo bytes"
SIDECAR = ('---\nsource_file: "d/memo.docx"\nsource_sha256: ' + hashlib.sha256(MEMO).hexdigest()
           + '\n---\n# Memo\n\nthe extracted memo text\n')
BOOK_LIST = ('---\nsource_file: "lib/annals.pdf"\nsource_sha256: ' + "ab" * 32
             + '\ndocument: true\n---\n# Annals\n\n- [[p1]]\n')
BOOK_PART = ('---\nsource_file: "lib/annals.pdf"\nsource_sha256: ' + "ab" * 32
             + '\n---\n# Part one\n\n<!-- p. 7 -->\nthe seventh page\n\n')


@pytest.fixture
def roots(two_roots):
    """`two_roots` plus what a reading reply can name: a hidden folder and an
    ignore rule on each side, a converted .docx whose sidecar sits beside it,
    and a book cut into parts."""
    for root in (two_roots.full, two_roots.alone):
        (root / ".silicaignore").write_text("a/ign.md\nb/ign.md\n", encoding="utf-8")
    for rel in ("a/ign.md", "b/ign.md", "a/.hid/n.md", "b/.hid/m.md"):
        two_roots.add(rel, "hidden or ignored")
    two_roots.add("d/memo.docx", MEMO)
    two_roots.add("d/memo.md", SIDECAR)
    two_roots.add("lib/annals.pdf", b"%PDF-1.4\0book")
    two_roots.add("lib/annals.md", BOOK_LIST)
    two_roots.add("lib/annals/p1.md", BOOK_PART)
    return two_roots


def only(roots, tmp_path: Path, keep) -> None:
    """Point `alone` at a root holding just the files of `full` that `keep`
    admits: the root an allow-list is supposed to be indistinguishable from."""
    alone = tmp_path / "solo"
    for src in roots.full.rglob("*"):
        rel = src.relative_to(roots.full).as_posix()
        if src.is_file() and (rel == ".silicaignore" or keep(rel)):
            (alone / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, alone / rel)
    roots.alone = alone
    roots.core._section_cache.clear()


def masked(reply: dict) -> dict:
    """Without what the machine or the build sets: the absolute root wherever
    a message quotes it, the extraction cache path under the per-test index
    dir, the build's time."""
    text = re.sub(r"[^\s\"']*/(?:full|alone|solo)(?=[\s\"'/]|$)", "<root>", json.dumps(reply))
    out = json.loads(text)
    if out.get("extract_path"):
        out["extract_path"] = "<cache>"
    if isinstance(out.get("index"), dict) and "built_at" in out["index"]:
        out["index"]["built_at"] = "<built_at>"
    return out


def listing(reply: dict) -> dict:
    """A listing without `index`, whose docs, build time and pending count are
    the whole root's and so are not in a scoped reply."""
    return {k: v for k, v in masked(reply).items() if k != "index"}


def test_reading_outside_the_list_reads_like_a_missing_file(two_roots):
    hidden = two_roots.read_full("b/three.md", within=["a"])
    missing = two_roots.read_full("b/nope.md", within=None)
    assert hidden["error"]["code"] == missing["error"]["code"] == "not_found"
    assert hidden["error"]["hint"] == missing["error"]["hint"].replace("nope", "three")
    assert set(hidden) == set(missing) == {"error"}


def test_version_of_outside_the_list_is_none(two_roots):
    assert two_roots.version_of_full("b/three.md", within=["a"]) is None
    assert two_roots.version_of_full("a/one.md", within=["a"]) == two_roots.version_of_alone("a/one.md")
    assert two_roots.version_of_full("a/one.md", within=["a"]) is not None


def test_files_walk_and_unreadable_never_name_a_file_outside(two_roots):
    listed = [f["path"] for f in two_roots.files_full(within=["a"])["files"]]
    assert listed and all(p.startswith("a/") for p in listed)
    assert all(rel.startswith("a/") for rel, _ in two_roots.walk_full(within=["a"]))
    assert two_roots.walk_full(within=["a"])
    assert all(r["path"].startswith("a/") for r in two_roots.unreadable_full(within=["a"])["files"])


@pytest.mark.parametrize("path, kw", [
    ("a/one.md", {}), ("a/long.md", {"section": "Compaction"}), ("a/long.md", {"start": 3, "end": 5}),
    ("a/conv.md", {}), ("a/scan.pdf", {}), ("a/memo.docx", {}), ("a/long.md", {"section": "no such heading"}),
    ("a/one.md", {"section": "p. 4"}), ("a/ign.md", {}), ("a/.hid/n.md", {})])
def test_a_read_inside_the_list_equals_a_read_of_a_root_of_only_those_files(roots, path, kw):
    assert masked(roots.read_full(path, within=["a"], **kw)) == masked(roots.read_alone(path, **kw))


def test_a_conversion_whose_original_is_outside_the_list_names_and_hashes_nothing(roots):
    r = roots.read_full("a/conv.md", within=["a"])
    assert r["source"] is None and r["source_state"] == "unverifiable"
    unscoped = roots.read_full("a/conv.md")
    assert unscoped["source"] == "b/orig.pdf" and unscoped["source_state"] == "stale", "the original is really there"
    row = next(f for f in roots.files_full(within=["a"])["files"] if f["path"] == "a/conv.md")
    assert row["source"] is None and row["source_state"] == "unverifiable"


def test_a_sidecar_outside_the_list_is_not_the_text_of_a_file_inside_it(roots, tmp_path):
    only(roots, tmp_path, lambda rel: rel == "d/memo.docx")
    scoped = roots.read_full("d/memo.docx", within=["d/memo.docx"])
    assert scoped["error"]["code"] == "unconverted" and "extracted memo text" not in json.dumps(scoped)
    assert masked(scoped) == masked(roots.read_alone("d/memo.docx"))
    assert roots.version_of_full("d/memo.docx", within=["d/memo.docx"]) is None
    assert roots.read_full("d/memo.md", within=["d/memo.docx"])["error"]["code"] == "not_found"
    both = roots.read_full("d/memo.docx", within=["d"])
    assert both["path"] == "d/memo.md" and both["source"] == "d/memo.docx" and both["source_state"] == "current"


def test_a_note_whose_original_is_inside_the_list_keeps_its_verdict(roots, tmp_path):
    only(roots, tmp_path, lambda rel: rel.startswith("d/"))
    scoped = roots.read_full("d/memo.md", within=["d"])
    assert (scoped["source"], scoped["source_state"]) == ("d/memo.docx", "current")
    assert masked(scoped) == masked(roots.read_alone("d/memo.md"))


def test_a_page_is_never_served_from_a_part_outside_the_list(roots, tmp_path):
    served = roots.read_full("lib/annals.pdf", section="p. 7")
    assert served["path"] == "lib/annals/p1.md", "the part serves it when it may"
    keep = lambda rel: rel in ("lib/annals.pdf", "lib/annals.md")
    only(roots, tmp_path, keep)
    scoped = roots.read_full("lib/annals.pdf", section="p. 7", within=["lib/annals.pdf", "lib/annals.md"])
    assert "seventh page" not in json.dumps(scoped) and "lib/annals/p1" not in json.dumps(scoped)
    assert masked(scoped) == masked(roots.read_alone("lib/annals.pdf", section="p. 7"))
    inside = roots.read_full("lib/annals.pdf", section="p. 7", within=["lib"])
    assert inside == served


@pytest.mark.parametrize("kw", [
    {}, {"status": "excluded"}, {"status": "indexed"}, {"limit": 3}, {"limit": 3, "cursor": "3"}, {"folder": "a"},
    {"status": "unconverted"}, {"since": "2001-01-01"}])
def test_a_scoped_listing_answers_as_a_root_of_only_those_files(roots, kw):
    for root in (roots.full, roots.alone):  # built, so `indexed` is a status some rows hold
        roots.at(root)
        roots.core.build_index()
    scoped = roots.files_full(within=["a"], **kw)
    alone = roots.files_alone(**kw)
    assert listing(scoped) == listing(alone)
    assert scoped["index"] == {"state": alone["index"]["state"]}
    if not kw.get("since"):
        assert scoped["total"] > 0


def test_the_counts_of_a_listing_do_not_count_what_is_outside(roots):
    scoped = roots.files_full(within=["a"])
    whole = roots.files_full()
    assert scoped["total"] < whole["total"] and scoped["excluded_dirs"] < whole["excluded_dirs"]
    assert scoped["counts"]["excluded"] < whole["counts"]["excluded"]
    assert set(scoped["index"]) == {"state"}


def test_a_file_entry_lists_that_file_and_the_folders_above_it_exist(roots, tmp_path):
    only(roots, tmp_path, lambda rel: rel == "a/one.md")
    scoped = roots.files_full(within=["a/one.md"])
    assert [f["path"] for f in scoped["files"]] == ["a/one.md"] and scoped["total"] == 1
    assert listing(scoped) == listing(roots.files_alone())
    assert listing(roots.files_full(within=["a/one.md"], folder="a")) == listing(roots.files_alone(folder="a"))
    assert [rel for rel, _ in roots.walk_full(within=["a/one.md"])] == ["a/one.md"]


@pytest.mark.parametrize("folder", ["b", "b/.hid", "zz", "lib"])
def test_a_folder_outside_the_list_is_a_folder_that_is_not_there(roots, folder):
    missing = masked(roots.files_alone(folder="zz"))
    scoped = masked(roots.files_full(within=["a"], folder=folder))
    assert scoped["error"]["code"] == "not_found"
    assert scoped["error"]["hint"].replace(folder, "zz") == missing["error"]["hint"]
    assert roots.unreadable_full(within=["a"], folder=folder)["error"]["code"] == "not_found"
    assert roots.walk_full(within=["a"], folder=folder) == []


def test_walk_scoped_equals_the_walk_of_a_root_of_only_those_files(roots):
    scoped = roots.walk_full(within=["a"])
    assert [(rel, full is None) for rel, full in scoped] == [(rel, full is None) for rel, full in roots.walk_alone()]
    assert ("a/.hid/", True) in [(rel, full is None) for rel, full in scoped]
    assert ("a/ign.md", True) in [(rel, full is None) for rel, full in scoped]


def test_unreadable_names_only_failed_and_unconverted_files_inside_the_list(roots, monkeypatch):
    roots.add("b/bad.md", "x")
    roots.add("a/bad.md", "x")
    roots.at(roots.full)
    roots.core.build_index()
    monkeypatch.setattr(roots.core, "_failures", lambda: {"a/bad.md": "UnicodeError in a/bad.md", "b/bad.md": "secret b reason"})
    whole = roots.unreadable_full()
    assert {r["path"] for r in whole["files"]} >= {"a/bad.md", "b/bad.md", "a/memo.docx", "b/memo.docx", "a/scan.pdf"}
    scoped = roots.unreadable_full(within=["a"])
    assert scoped["files"] == [r for r in whole["files"] if r["path"].startswith("a/")]
    assert scoped["counts"] == {s: sum(1 for r in scoped["files"] if r["status"] == s) for s in ("failed", "unconverted")}
    assert scoped["counts"]["failed"] == 1 and scoped["counts"]["unconverted"] >= 2
    assert "secret" not in json.dumps(scoped) and "b/" not in json.dumps(scoped["files"])
    assert roots.unreadable_full(within=["b/bad.md"], folder="b")["files"] == [
        r for r in whole["files"] if r["path"] == "b/bad.md"]


def test_an_empty_list_reads_and_lists_nothing(roots):
    assert roots.read_full("a/one.md", within=[])["error"]["code"] == "not_found"
    assert roots.version_of_full("a/one.md", within=[]) is None
    assert roots.walk_full(within=[]) == []
    listed = roots.files_full(within=[])
    assert listed["files"] == [] and listed["total"] == 0 and sum(listed["counts"].values()) == 0
    assert listed["excluded_dirs"] == 0 and roots.unreadable_full(within=[])["files"] == []


@pytest.mark.parametrize("entry", ["", "/", ".", "/etc", "a/../b"])
def test_an_entry_meaning_the_whole_root_or_leaving_it_is_refused(roots, entry):
    for call in (lambda: roots.read_full("a/one.md", within=[entry]), lambda: roots.files_full(within=[entry]),
                 lambda: roots.walk_full(within=[entry]), lambda: roots.unreadable_full(within=[entry]),
                 lambda: roots.version_of_full("a/one.md", within=[entry])):
        with pytest.raises(ValueError):
            call()


def test_matching_is_exact_case_and_never_strips_md(roots):
    assert roots.read_full("a/one.md", within=["A"])["error"]["code"] == "not_found"
    assert roots.read_full("a/one.md", within=["a/one"])["error"]["code"] == "not_found"
    assert "error" not in roots.read_full("a/one.md", within=["a/one.md"])


# Unscoped replies captured from the code before `within` existed
# (3de994a, 2026-12-11) into GOLDEN: the anti-goal is any change to them, and
# comparing `_run_read` with `silica_read` only proves forwarding.
READ_CALLS = [("a/one.md", {}), ("a/long.md", {"section": "Compaction"}), ("a/long.md", {"start": 3, "end": 5}),
              ("a/conv.md", {}), ("b/three.md", {}), ("b/nope.md", {}), ("a/scan.pdf", {}), ("a/memo.docx", {}),
              ("d/memo.docx", {}), ("d/memo.md", {}), ("a/long.md", {"section": "nothing"}), ("../x.md", {}),
              ("lib/annals.pdf", {}), ("lib/annals.pdf", {"section": "p. 7"}), ("lib/annals.pdf", {"section": "p. 9"}),
              ("a/long.md", {"max_chars": 40}), ("a/long.md", {"expect_version": "nope"})]
FILES_CALLS = [{}, {"status": "excluded"}, {"status": "unconverted"}, {"limit": 4}, {"limit": 4, "cursor": "4"},
               {"folder": "b"}, {"folder": "zz"}, {"folder": "../x"}, {"cursor": "x"}, {"since": "2001-01-01"},
               {"since": "no"}]
GOLDEN = Path(__file__).parent / "golden" / "unscoped_read_files_replies.json"


def unscoped_replies(roots) -> list[dict]:
    from silica_core.core import silica_files, silica_read

    roots.at(roots.full)
    # modified times are the machine's: the rows keep their order, not the date
    def clean(r: dict) -> dict:
        r = masked(r)
        for row in r.get("files", []):
            row.pop("modified", None)
        r.pop("properties", None)  # the tool's own field since 2026-12-23: tests/test_property_vocabulary.py
        return r

    return [clean(r) for r in [silica_read(p, **kw) for p, kw in READ_CALLS] + [silica_files(**kw) for kw in FILES_CALLS]]


def test_without_within_the_replies_are_those_before_within_existed(roots):
    assert unscoped_replies(roots) == json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert roots.read_full("a/one.md", within=None) == roots.core.silica_read("a/one.md")
    assert roots.files_full(within=None)["total"] == roots.core.silica_files()["total"]


# Fix round 1: what shaped a reply of an admitted file from outside the list.

def test_a_sidecar_outside_the_list_changes_no_row_nor_count_of_the_file_beside_it(roots, tmp_path):
    only(roots, tmp_path, lambda rel: rel == "d/memo.docx")
    within = ["d/memo.docx"]
    assert masked(roots.unreadable_full(within=within)) == masked(roots.unreadable_alone())
    assert roots.unreadable_full(within=within)["counts"]["unconverted"] == 1
    assert listing(roots.files_full(within=within)) == listing(roots.files_alone())
    scoped = roots.search_full("memo", within=within)
    assert scoped["scope"]["unconverted"] == roots.search_alone("memo")["scope"]["unconverted"] == 1


def test_a_pdf_with_a_sidecar_outside_the_list_is_classified_by_its_own_text_layer(roots, tmp_path):
    (roots.full / "a/scan.md").write_text("# scan\n", encoding="utf-8")
    only(roots, tmp_path, lambda rel: rel == "a/scan.pdf")
    for root in (roots.full, roots.alone):
        roots.at(root)
        roots.core.build_index()
    within = ["a/scan.pdf"]
    assert listing(roots.files_full(within=within)) == listing(roots.files_alone())
    assert masked(roots.unreadable_full(within=within)) == masked(roots.unreadable_alone())
    assert roots.unreadable_full(within=within)["counts"]["unconverted"] == 1


@pytest.fixture
def escapes(roots, tmp_path):
    """A link out of the root in b/, which the list does not admit, and a
    folder link out of it; `elsewhere` is not under the root at all."""
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "x.md").write_text("outside the root", encoding="utf-8")
    (roots.full / "b/escape.md").symlink_to(tmp_path / "elsewhere" / "x.md")
    (roots.full / "b/escape_dir").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    return roots


def test_a_link_leaving_the_root_outside_the_list_reads_as_a_missing_file(escapes):
    missing = masked(escapes.read_full("b/nope.md", within=["a"]))["error"]
    for path in ("b/escape.md", "b/escape_dir/x.md"):
        got = masked(escapes.read_full(path, within=["a"]))["error"]
        assert got["code"] == "not_found" and got["hint"] == missing["hint"].replace("b/nope.md", path)
    assert escapes.read_full("b/escape.md")["error"]["code"] == "out_of_root", "unscoped replies are unchanged"
    assert escapes.version_of_full("b/escape.md", within=["a"]) is None


def test_a_folder_link_leaving_the_root_outside_the_list_is_a_folder_that_is_not_there(escapes):
    missing = masked(escapes.files_full(within=["a"], folder="b/zz"))["error"]
    for call in (escapes.files_full, escapes.unreadable_full):
        got = masked(call(within=["a"], folder="b/escape_dir"))["error"]
        assert got["code"] == "not_found" and got["hint"] == missing["hint"].replace("b/zz", "b/escape_dir")
    assert escapes.walk_full(within=["a"], folder="b/escape_dir") == []


def test_a_file_named_like_a_code_unit_of_an_admitted_file_is_not_admitted(roots):
    roots.add("b/secret.md", "ok")
    roots.add("b/secret.md#3", "secret text")
    got = roots.read_full("b/secret.md#3", within=["b/secret.md"])
    assert got["error"]["code"] == "not_found" and "secret text" not in json.dumps(got)
    assert [rel for rel, _ in roots.walk_full(within=["b/secret.md"])] == ["b/secret.md"]
    assert [f["path"] for f in roots.files_full(within=["b/secret.md"])["files"]] == ["b/secret.md"]
    assert roots.version_of_full("b/secret.md#3", within=["b/secret.md"]) is None
    assert "error" not in roots.read_full("b/secret.md#3", within=["b/secret.md#3"])


def test_the_units_of_an_admitted_code_file_are_still_searched(roots, tmp_path, monkeypatch):
    monkeypatch.setattr(roots.core.CONFIG, "index_code", True)
    code = "def tiered_compaction_planner(levels):\n    return levels\n"
    roots.add("a/planner.py", code)
    only(roots, tmp_path, lambda rel: rel == "a/planner.py")
    scoped = roots.search_full("tiered_compaction_planner", within=["a/planner.py"])
    alone = roots.search_alone("tiered_compaction_planner")
    assert [h["path"] for h in alone["hits"]] == ["a/planner.py"]
    assert [h["path"] for h in scoped["hits"]] == ["a/planner.py"] and scoped["hits"] == alone["hits"]


@pytest.fixture
def links(roots):
    """a/link.md points at a note outside a/, a/dirlink at b/, and a/kin.md at
    a note inside a/ (which the list admits whole)."""
    (roots.full / "a/link.md").symlink_to(roots.full / "b/three.md")
    (roots.full / "a/dirlink").symlink_to(roots.full / "b", target_is_directory=True)
    (roots.full / "a/kin.md").symlink_to(roots.full / "a/one.md")
    return roots


def test_a_link_inside_the_list_to_a_file_outside_it_is_not_served_listed_or_counted(links):
    for path in ("a/link.md", "a/dirlink/three.md"):
        got = links.read_full(path, within=["a"])
        assert got["error"]["code"] == "not_found" and "rossi" not in json.dumps(got), path
        assert links.version_of_full(path, within=["a"]) is None
    names = [rel for rel, _ in links.walk_full(within=["a"])]
    assert "a/link.md" not in names and "a/kin.md" in names
    scoped = links.files_full(within=["a"])
    assert "a/link.md" not in [f["path"] for f in scoped["files"]]
    assert scoped["total"] == links.files_alone()["total"] + 1, "a/kin.md, a link to an admitted note, is the one extra row"
    assert "error" not in links.read_full("a/kin.md", within=["a"])


def test_a_link_inside_the_list_to_a_file_outside_it_is_not_searched(links):
    scoped = links.search_full("rossi", within=["a"])
    alone = links.search_alone("rossi")
    assert scoped["hits"] == alone["hits"] == [] and "rossi" in scoped["terms_absent"]
    assert scoped["scope"]["docs"] == alone["scope"]["docs"] + 1  # a/kin.md, a link to an admitted note


def test_a_sidecar_that_appears_outside_the_list_after_the_build_lists_the_pdf_once(roots, tmp_path):
    only(roots, tmp_path, lambda rel: rel == "a/scan.pdf")
    for root in (roots.full, roots.alone):
        roots.at(root)
        roots.core.build_index()  # the index names a/scan.pdf as holding no text
    (roots.full / "a/scan.md").write_text("# scan\n", encoding="utf-8")
    scoped = roots.unreadable_full(within=["a/scan.pdf"])
    assert masked(scoped) == masked(roots.unreadable_alone())
    assert [r["path"] for r in scoped["files"]] == ["a/scan.pdf"] and scoped["counts"]["unconverted"] == 1
    assert roots.search_full("scan", within=["a/scan.pdf"])["scope"]["unconverted"] == 1


def test_a_search_folder_that_is_a_link_out_of_the_root_reads_as_a_missing_folder(escapes):
    link = masked(escapes.search_full("compaction", within=["a"], folder="b/escape_dir"))
    missing = masked(escapes.search_full("compaction", within=["a"], folder="b/zz"))
    assert "error" not in link
    assert json.loads(json.dumps(link).replace("b/escape_dir", "b/zz")) == missing
    assert escapes.search_full("compaction", folder="b/escape_dir")["error"]["code"] == "out_of_root"


def test_a_name_ending_in_a_non_ascii_digit_is_a_plain_file_name(roots, tmp_path, monkeypatch):
    # str.isdigit accepts "²", int() refuses it: read as a code-unit offset, it
    # raised ValueError, the contract's signal for a bad `within` entry
    monkeypatch.setattr(roots.core.CONFIG, "index_code", True)
    roots.add("a/odd#²", "zygomorph text")
    only(roots, tmp_path, lambda rel: rel.startswith("a/"))
    assert [rel for rel, _ in roots.walk_full(within=["a"])] == [rel for rel, _ in roots.walk_alone()]
    assert "a/odd#²" in [f["path"] for f in roots.files_full(within=["a"])["files"]]
    assert "error" not in roots.unreadable_full(within=["a"])
    assert roots.search_full("zygomorph", within=["a"])["hits"] == roots.search_alone("zygomorph")["hits"]
    assert roots.read_full("a/odd#²", within=["a/odd"])["error"]["code"] == "not_found"


def test_a_hash_in_a_name_never_cuts_it_back_to_an_admitted_entry(roots, monkeypatch):
    monkeypatch.setattr(roots.core.CONFIG, "index_code", True)
    roots.add("a#b.md", "zygomorph outside")
    roots.add("a#1/x.md", "zygomorph outside")
    for path in ("a#b.md", "a#1/x.md"):
        assert roots.read_full(path, within=["a"])["error"]["code"] == "not_found", path
    assert not [rel for rel, _ in roots.walk_full(within=["a"]) if "#" in rel]
    assert roots.search_full("zygomorph", within=["a"])["hits"] == []


def test_a_path_through_a_link_out_of_the_list_is_named_as_asked(roots):
    # a/linkdir/../x.md resolves to b/x.md: the hint names the path as asked,
    # normalised without the link, as a link leaving the root is named
    (roots.full / "b/deep").mkdir()
    (roots.full / "a/linkdir").symlink_to(roots.full / "b/deep", target_is_directory=True)
    roots.add("b/x.md", "outside the list")
    got = masked(roots.read_full("a/linkdir/../x.md", within=["a"]))["error"]
    missing = masked(roots.read_full("a/x.md", within=["a"]))["error"]
    assert got == missing and "b/" not in got["hint"]
    roots.at(roots.full)
    with pytest.raises(FileNotFoundError) as raised:
        roots.core._document_text("a/linkdir/../x.md", within=["a"])
    assert str(raised.value) == f"a/x.md is not a file under {roots.full}"
