"""A search says a text once: a section holding the same text as a hit
already taken, white space aside, is named in that hit's `same_text` and its
place goes to the next hit. Only among what the call may see."""
from __future__ import annotations

import pytest

PAGE = "# Heap sort\n\nHeap sort builds a max heap, then swaps the root with the last leaf and sifts down.\n"
OTHER = "# Heaps\n\nA max heap keeps the largest key at the root; sort by popping it.\n"
FUNC = "def sift_down(heap, i):\n    \"\"\"Sift the heap's root down to its place.\"\"\"\n    return heap[i]\n"


@pytest.fixture
def root(tmp_path, monkeypatch):
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    import silica_core.core as core
    core._section_cache.clear()
    return core


@pytest.fixture
def write(tmp_path):
    def _write(rel: str, text: str) -> None:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return _write


def _paths(reply: dict) -> list[str]:
    return [h["path"] for h in reply["hits"]]


def test_two_files_with_one_page_are_one_hit_naming_the_other(root, write):
    write("new/heap.md", PAGE)
    write("old/heap.md", PAGE.replace("then swaps", "then  swaps\n"))  # white space aside
    write("other/heap.md", OTHER)
    r = root._run_search("heap sort root sifts", k=2, per_doc=1)
    assert len(r["hits"]) == 2 and "other/heap.md" in _paths(r)
    kept = next(h for h in r["hits"] if "same_text" in h)
    copy = ({"new/heap.md", "old/heap.md"} - {kept["path"]}).pop()
    assert kept["same_text"] == [{"path": copy, "section": "Heap sort"}] and "same_text_count" not in kept
    assert copy not in _paths(r) and r["unseen"] == 0


def test_a_sign_of_difference_is_two_hits(root, write):
    write("a.md", "# Exam\n\nCompute P(X > 2) for the binomial variable X.\n")
    write("b.md", "# Exam\n\nCompute P(X < 2) for the binomial variable X.\n")
    r = root._run_search("binomial variable exam", k=5)
    assert sorted(_paths(r)) == ["a.md", "b.md"] and not any("same_text" in h for h in r["hits"])


def test_the_same_function_in_two_files_is_two_hits(root, write, monkeypatch):
    from silica_core.config import CONFIG
    monkeypatch.setattr(CONFIG, "index_code", True)
    write("one/heap.py", FUNC)
    write("two/heap.py", FUNC)
    r = root._run_search("sift the heap root down", k=5)
    assert sorted(_paths(r)) == ["one/heap.py", "two/heap.py"] and not any("same_text" in h for h in r["hits"])


def test_at_most_five_copies_are_named_with_their_count(root, write):
    for i in range(8):
        write(f"copy{i}.md", PAGE)
    r = root._run_search("heap sort root sifts", k=5)
    assert len(r["hits"]) == 1
    hit = r["hits"][0]
    assert len(hit["same_text"]) == 5 and hit["same_text_count"] == 7
    assert r["unseen"] == 0


def test_a_reply_with_no_copy_has_no_new_key(root, write):
    write("a.md", PAGE)
    write("b.md", OTHER)
    r = root._run_search("heap sort root", k=5)
    assert len(r["hits"]) == 2
    assert not any({"same_text", "same_text_count"} & set(h) for h in r["hits"])


def test_exclude_of_a_hit_does_not_bring_its_copy_back(root, write):
    write("new/heap.md", PAGE)
    write("old/heap.md", PAGE)
    write("other/heap.md", OTHER)
    first = root._run_search("heap sort root sifts", k=1)
    assert len(first["hits"]) == 1 and first["hits"][0]["same_text"]
    second = root._run_search("heap sort root sifts", k=5, exclude=_paths(first))
    assert _paths(second) == ["other/heap.md"] and second["unseen"] == 0


def test_only_copies_left_leave_unseen_at_zero(root, write):
    write("new/heap.md", PAGE)
    write("old/heap.md", PAGE)
    first = root._run_search("heap sort root sifts", k=5)
    second = root._run_search("heap sort root sifts", k=5, exclude=_paths(first))
    assert second["hits"] == [] and second.get("unseen", 0) == 0


def test_a_copy_left_out_by_prop_or_folder_is_never_named(root, write):
    write("a/heap.md", "---\nstatus: open\n---\n" + PAGE)
    write("b/heap.md", "---\nstatus: closed\n---\n" + PAGE)
    assert root._run_search("heap sort root sifts")["hits"][0]["same_text"]  # else the test below proves nothing
    for r in (root._run_search("heap sort root sifts", prop=["status: open"]),
              root._run_search("heap sort root sifts", folder="a")):
        assert _paths(r) == ["a/heap.md"] and "same_text" not in r["hits"][0]


def test_a_copy_outside_within_is_never_named_and_the_reply_is_a_root_without_it(two_roots):
    two_roots.add("a/heap.md", PAGE)
    two_roots.add("b/heap.md", PAGE)
    assert two_roots.search_full("heap sort root sifts")["hits"][0]["same_text"]
    scoped = two_roots.search_full("heap sort root sifts", within=["a"])
    alone = two_roots.search_alone("heap sort root sifts")
    strip = lambda r: {k: v for k, v in r.items() if k not in ("root", "index", "scope")}  # noqa: E731
    assert strip(scoped) == strip(alone) and "same_text" not in scoped["hits"][0]


def test_a_section_per_doc_leaves_out_is_left_out_in_its_copies(root, write):
    # three pages each, so per_doc 2 leaves one out of each file
    book = "".join(f"# Heap sort {n}\n\nHeap sort step {n} swaps the root with leaf {n} and sifts it down.\n\n"
                   for n in ("one", "two", "three"))
    write("new/heap.md", book)
    write("old/heap.md", book)
    write("other/heap.md", OTHER)
    r = root._run_search("heap sort root sifts", k=3, per_doc=2)
    assert len(r["hits"]) == 3
    first, second, third = r["hits"]
    assert first["path"] == second["path"] and third["path"] == "other/heap.md"
    named = [c["section"] for h in r["hits"] for c in h.get("same_text", [])]
    assert sorted(named) == sorted([first["section"], second["section"]])  # the one left out is named nowhere
    assert r["unseen"] == 0
