"""What a note's frontmatter says, read fresh on every call (spec of 2026-12-13, section 1)."""
from __future__ import annotations

import datetime
import os
from pathlib import Path

import pytest

from silica_core import properties
from silica_core.properties import holds, parse_criterion, read_map


def walk_of(root: Path):
    return [(p.relative_to(root).as_posix(), p, p.stat()) for p in sorted(root.rglob("*")) if p.is_file()]


def note(path: Path, block: str, *, at: int = 1_700_000_000) -> Path:
    """A note with its time set well in the past, as one nobody is writing."""
    path.write_text(f"---\n{block}\n---\n# {path.stem}\n", encoding="utf-8")
    os.utime(path, (at, at))
    return path


def test_criterion_splits_at_the_first_colon_and_drops_quotes():
    assert parse_criterion('Company: "[[Vivai Torrescura]]"') == ("company", "[[vivai torrescura]]")
    assert parse_criterion("url: https://a.example/x") == ("url", "https://a.example/x")
    for bad in ("status", "status:", ": open", "", 'status: ""'):
        with pytest.raises(ValueError, match="key: value"):
            parse_criterion(bad)


def test_holds_compares_as_text_and_any_element_of_a_list():
    assert holds({"Status": "Open"}, "status", "open") is True
    assert holds({"tags": ["a", "B"]}, "tags", "b") is True
    assert holds({"status": 3}, "status", "3") is True
    assert holds({"done": True}, "done", "true") is True
    assert holds({"due": datetime.date(2026, 1, 5)}, "due", "2026-01-05") is True
    assert holds({"meta": {"a": 1}}, "meta", "a") is False
    assert holds({"status": "shut"}, "status", "open") is False
    assert holds({"other": 1}, "status", "open") is None
    for empty in ("", " ", None, [], [None, ""]):  # an empty value is no value
        assert holds({"status": empty}, "status", "open") is None


def test_map_is_fresh_and_names_what_it_could_not_read(tmp_path):
    note(tmp_path / "a.md", "status: open")
    note(tmp_path / "b.md", "- a list")
    note(tmp_path / "c.md", "status: [open")
    (tmp_path / "d.md").write_text("no properties\n")
    note(tmp_path / "e.txt", "status: open")
    m = read_map(walk_of(tmp_path))
    assert m["props"] == {"a.md": {"status": "open"}, "d.md": {}}
    assert sorted(m["unreadable"]) == ["b.md", "c.md"] and m["notes"] == 4
    note(tmp_path / "a.md", "status: closed")  # the same time, another size
    assert read_map(walk_of(tmp_path))["props"]["a.md"] == {"status": "closed"}
    note(tmp_path / "a.md", "status: paused", at=1_700_000_001)  # the same size, another time
    assert read_map(walk_of(tmp_path))["props"]["a.md"] == {"status": "paused"}
    (tmp_path / "d.md").unlink()
    assert "d.md" not in read_map(walk_of(tmp_path))["props"]


def test_an_unchanged_note_is_not_read_again(tmp_path, monkeypatch):
    note(tmp_path / "a.md", "status: open")
    note(tmp_path / "b.md", "status: [open")
    first = read_map(walk_of(tmp_path))
    monkeypatch.setattr(properties, "_read_block", lambda full: pytest.fail(f"read again: {full}"))
    assert read_map(walk_of(tmp_path)) == first


def test_a_note_written_moments_ago_is_read_again(tmp_path):
    """Two writes inside one tick of the disk's clock leave the same time and, here, the same size."""
    path = tmp_path / "a.md"
    path.write_text("---\nstatus: open\n---\n")
    now = path.stat()
    assert read_map(walk_of(tmp_path))["props"]["a.md"] == {"status": "open"}
    path.write_text("---\nstatus: shut\n---\n")
    os.utime(path, ns=(now.st_atime_ns, now.st_mtime_ns))
    assert read_map(walk_of(tmp_path))["props"]["a.md"] == {"status": "shut"}


def test_a_caller_that_changes_what_it_was_given_changes_nothing_here(tmp_path):
    note(tmp_path / "a.md", "status: open")
    read_map(walk_of(tmp_path))["props"]["a.md"].clear()
    assert read_map(walk_of(tmp_path))["props"]["a.md"] == {"status": "open"}


def test_a_block_longer_than_the_head_is_read_whole(tmp_path):
    note(tmp_path / "a.md", "ids: [" + ", ".join(f"m{i}" for i in range(30_000)) + "]\nstatus: open")
    assert read_map(walk_of(tmp_path))["props"]["a.md"]["status"] == "open"


def test_a_note_that_cannot_be_opened_is_named(tmp_path):
    walked = walk_of(note(tmp_path / "a.md", "status: open").parent)
    (tmp_path / "a.md").unlink()
    assert read_map(walked) == {"props": {}, "unreadable": ["a.md"], "notes": 1}
