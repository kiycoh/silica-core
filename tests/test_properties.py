"""What a note's frontmatter says, read fresh on every call (spec of 2026-12-13, section 1)."""
from __future__ import annotations

import datetime
import os
import subprocess
import sys
from pathlib import Path

import pytest

from silica_core import properties
from silica_core.properties import holds, matching, parse_criteria, parse_criterion, read_map, read_notes


def walk_of(root: Path):
    return [(p.relative_to(root).as_posix(), p, p.stat()) for p in sorted(root.rglob("*")) if p.is_file()]


def note(path: Path, block: str, *, at: int = 1_700_000_000) -> Path:
    """A note with its time set well in the past, as one nobody is writing."""
    path.write_text(f"---\n{block}\n---\n# {path.stem}\n", encoding="utf-8")
    os.utime(path, (at, at))
    return path


def found(root: Path, *asked: str) -> list[str]:
    return sorted(matching(read_notes(walk_of(root)), parse_criteria(list(asked))).paths)


def test_criterion_splits_at_the_first_colon():
    assert parse_criterion("Company: [[Vivai Torrescura]]") == ("company", "[[vivai torrescura]]")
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


def test_a_link_is_found_by_its_name_and_by_its_path(tmp_path):
    note(tmp_path / "bare.md", 'people: "[[Mario Rossi]]"')
    note(tmp_path / "path.md", 'people: ["[[People/Mario Rossi#Work|Mario]]", Anna]')
    note(tmp_path / "said.md", 'people: "met [[Mario Rossi]] today"')  # a text with a link in it is a text
    note(tmp_path / "none.md", 'people: "[[#Work]]"')
    assert found(tmp_path, "people: Mario Rossi") == ["bare.md", "path.md"]
    assert found(tmp_path, "people: People/Mario Rossi") == ["path.md"]
    assert found(tmp_path, "people: Mario") == []
    assert holds({"people": "[[People/Mario Rossi|Mario]]"}, "people", "mario rossi") is True


def test_a_link_asked_for_as_a_link_is_one_by_its_path_when_it_has_one(tmp_path):
    note(tmp_path / "a.md", 'people: "[[A/Mario|M]]"')
    note(tmp_path / "b.md", 'people: "[[B/Mario]]"')
    note(tmp_path / "text.md", "people: Mario")
    assert found(tmp_path, "people: [[A/Mario]]") == ["a.md"]
    assert found(tmp_path, 'people: "[[A/Mario#Work|him]]"') == ["a.md"]
    assert found(tmp_path, "people: [[Mario]]") == found(tmp_path, "people: Mario") == ["a.md", "b.md", "text.md"]
    assert holds({"people": "[[A/Mario|M]]"}, "people", "[[a/mario]]") is True
    assert holds({"people": "[[B/Mario]]"}, "people", "[[a/mario]]") is False


def test_a_link_without_quotes_is_a_link(tmp_path):
    """YAML reads `[[x]]` as a list in a list, and one level deeper in a list of its own."""
    note(tmp_path / "inline.md", "people: [[People/Mario Rossi|Mario]]")
    note(tmp_path / "listed.md", "people:\n  - [[Mario Rossi]]\n  - [[Anna]]")
    note(tmp_path / "day.md", "people: [[2026-12-23]]")
    note(tmp_path / "table.md", "people: [[mario rossi, 2], [anna, 4]]")  # lists of values, no link
    assert found(tmp_path, "people: Mario Rossi") == ["listed.md"]  # inline.md has a folder: only its path
    assert found(tmp_path, "people: [[People/Mario Rossi]]") == ["inline.md"]
    assert found(tmp_path, "people: anna") == ["listed.md"]
    assert found(tmp_path, "people: 2026-12-23") == ["day.md"]
    assert found(tmp_path, "people: ['Anna']") == []
    assert found(tmp_path, "people: [['Anna']]") == ["listed.md"]  # the text it was compared as before


def test_a_nested_value_with_a_slash_is_found_whole_and_not_by_its_last_piece(tmp_path):
    """`- [1/2]` and `key: [[1/2]]` are one value to YAML: which of them is a link, nothing says."""
    note(tmp_path / "a.md", "ratio:\n  - [1/2]\nwhen:\n  - [23/12/2026]\nurl:\n  - [https://a.example/x]\n"
                            "tags: [[cucina/spezie]]")
    for asked in ("ratio: 2", "when: 2026", "url: x", "tags: spezie", "tags: cucina"):
        assert found(tmp_path, asked) == [], asked
    for asked in ("ratio: 1/2", "when: 23/12/2026", "url: https://a.example/x", "tags: cucina/spezie"):
        assert found(tmp_path, asked) == ["a.md"], asked


def test_a_list_that_holds_itself_is_no_link(tmp_path):
    note(tmp_path / "a.md", "people: &people [*people]")
    assert found(tmp_path, "people: ...") == []


def test_a_tag_is_found_by_any_of_its_ancestors(tmp_path):
    note(tmp_path / "a.md", "tags: [cucina/spezie/rare, casa]")
    note(tmp_path / "b.md", "Tag: cucina/dolci")
    note(tmp_path / "c.md", "tags: cucinare")
    note(tmp_path / "path.md", "folder: cucina/spezie\nurl: https://a.example/x")
    assert found(tmp_path, "tags: cucina") == ["a.md"] and found(tmp_path, "tag: cucina") == ["b.md"]
    assert found(tmp_path, "tags: cucina/spezie") == found(tmp_path, "tags: Cucina/Spezie/Rare") == ["a.md"]
    assert found(tmp_path, "tags: spezie") == []  # an ancestor, not any part
    assert found(tmp_path, "tag: cucina/spezie") == []  # not its brother
    assert found(tmp_path, "folder: cucina") == found(tmp_path, "url: https:") == []  # a path, not a tag
    assert found(tmp_path, "folder: cucina/spezie") == ["path.md"]
    assert holds({"tags": ["cucina/spezie"]}, "tags", "cucina") is True
    assert holds({"tags": ["[[cucina/spezie]]"]}, "tags", "[[cucina") is False  # a link is not cut as a tag is


def test_a_tag_answers_to_sixteen_ancestors_and_to_itself(tmp_path):
    levels = [f"l{i}" for i in range(1, 19)]
    note(tmp_path / "a17.md", "tags: " + "/".join(levels[:17]))
    note(tmp_path / "a18.md", "tags: " + "/".join(levels))
    assert found(tmp_path, "tags: " + "/".join(levels[:16])) == ["a17.md", "a18.md"]
    assert found(tmp_path, "tags: " + "/".join(levels[:17])) == ["a17.md"]  # as itself, not as an ancestor
    assert found(tmp_path, "tags: " + "/".join(levels)) == ["a18.md"]


def test_a_tag_is_the_same_with_its_sign_and_without(tmp_path):
    note(tmp_path / "a.md", 'tags: ["#cucina/spezie"]')
    note(tmp_path / "b.md", "tags: cucina")
    note(tmp_path / "c.md", 'colour: "#cucina"')
    for asked in ("tags: #cucina", "tags: cucina"):
        assert found(tmp_path, asked) == ["a.md", "b.md"]
    assert found(tmp_path, "tags: #cucina/spezie") == found(tmp_path, "tags: cucina/spezie") == ["a.md"]
    assert found(tmp_path, "colour: cucina") == [] and found(tmp_path, "colour: #cucina") == ["c.md"]
    assert holds({"tags": "cucina"}, "tags", "#cucina") is True


def test_a_tag_of_thousands_of_levels_costs_no_more_than_a_long_one():
    """Every ancestor of `a/a/a/…` is as long as its depth: 2,000 levels are 4 MB of texts, and the cost is their square."""
    deep = "a/" * 2_000 + "a"
    texts = properties._texts("tags", deep)
    assert {"a", "a/a", deep} <= texts and sum(map(len, texts)) < 20 * len(deep)


# --- comparisons (design of 2026-12-23, stage 2) -------------------------------

def dues(root: Path, **values: str) -> Path:
    for name, value in values.items():
        note(root / f"{name}.md", f"due: {value}")
    return root


def test_a_day_asked_for_holds_the_whole_day(tmp_path):
    dues(tmp_path, before="2026-12-22", day="2026-12-23", evening="2026-12-23 18:00:00", after="2026-12-24",
         text='"2026-12-23 18:00"', some="[2026-12-01, 2027-01-01]")
    that_day = ["day.md", "evening.md", "text.md"]
    assert found(tmp_path, "due <= 2026-12-23") == sorted(["before.md", "some.md", *that_day])
    assert found(tmp_path, "due < 2026-12-23") == ["before.md", "some.md"]
    assert found(tmp_path, "Due >= '2026-12-23'") == sorted(["after.md", "some.md", *that_day])
    assert found(tmp_path, "due>2026-12-23") == ["after.md", "some.md"]
    assert found(tmp_path, "due >= 2026-12-22", "due < 2026-12-23", "due: 2026-12-22") == ["before.md"]


def test_a_time_with_a_zone_is_compared_as_it_is_written(tmp_path):
    """The reading must not depend on the machine's own zone, and one key holds all of these in a real vault."""
    values = dict(zone="2026-12-23T09:00:00+13:00", utc="2026-12-23T11:00:00Z", plain="2026-12-23 10:00:00",
                  day="2026-12-23", first="0001-01-01T00:00:00+13:00", last="9999-12-31T23:59:59-11:00",
                  slashed="24/10/2025 14:12", commas='"2025, 03, 01 1:3:02"', about='"2026-12-23 circa"',
                  none='"2026-02-30"', digits="20261223")
    for name, value in values.items():
        note(tmp_path / f"{name}.md", f"last modified: {value}")
    assert found(tmp_path, "last modified >= 2026-12-23", "last modified <= 2026-12-23") == [
        "day.md", "plain.md", "utc.md", "zone.md"]
    assert found(tmp_path, "last modified > 2026-12-23T09:00", "last modified < 2026-12-24") == ["plain.md", "utc.md"]
    assert found(tmp_path, "last modified < 2026-12-23T11:00-08:00", "last modified > 2026-01-01") == [
        "day.md", "plain.md", "zone.md"]  # a day with no time is its midnight
    assert found(tmp_path, "last modified < 0001-01-02") == ["first.md"]
    assert found(tmp_path, "last modified > 9999-12-30") == ["last.md"]


def test_of_two_spellings_of_a_key_the_first_is_compared(tmp_path):
    note(tmp_path / "a.md", "Due: 2026-01-01\ndue: 2027-01-01\nN: 1\nn: 9\nWhen: soon\nwhen: 2026-01-01")
    assert found(tmp_path, "due < 2026-06-01", "n < 5") == ["a.md"]
    assert found(tmp_path, "due > 2026-06-01") == found(tmp_path, "n > 5") == found(tmp_path, "when > 2025-01-01") == []


def test_the_quotes_around_a_value_are_dropped_in_pairs_and_a_stray_one_is_read_both_ways(tmp_path):
    copied = "near_title candidate='NLP - Zipf's law' path='People/NLP - Zipf's law.md'"
    note(tmp_path / "copied.md", f'review: "{copied}"')
    note(tmp_path / "open.md", "review: open\ntags: [law/tort]\nwho: '[[A/Mario]]'")
    note(tmp_path / "inch.md", "review: 'open\"'")
    for asked in (copied, f'"{copied}"', f"'{copied}'"):
        assert found(tmp_path, f"review: {asked}") == ["copied.md"], asked
    for asked in ("open", "'open'", '"open"', " ' open ' ", "'open", '"open', "open'", "\"'open'\"", "'open\""):
        assert "open.md" in found(tmp_path, f"review: {asked}"), asked
    assert found(tmp_path, 'review: open"') == found(tmp_path, "review: 'open\"'") == ["inch.md", "open.md"]
    assert found(tmp_path, "review: open") == found(tmp_path, "review: 'open'") == ["open.md"]
    note(tmp_path / "two.md", "review: \"'Foo' and 'Bar'\"")
    note(tmp_path / "said.md", "review: '\"open\"'")
    assert found(tmp_path, "review: 'Foo' and 'Bar'") == found(tmp_path, "review: \"'Foo' and 'Bar'\"") == ["two.md"]
    assert found(tmp_path, 'review: "open"') == ["open.md", "said.md"] and found(tmp_path, "review: open") == ["open.md"]
    assert found(tmp_path, 'tags: "#law', 'who: [[A/Mario]]"') == ["open.md"]
    for only_quotes in ('"', "''", "'\"", "' '", "\"''\""):
        with pytest.raises(ValueError, match="key: value"):
            parse_criterion(f"review: {only_quotes}")
    told = matching(read_notes(walk_of(tmp_path)), parse_criteria(['review: "> soon']))
    assert told.hints and "read as a value" in told.hints[0]


def test_the_quotes_around_a_bound_are_dropped_however_they_are(tmp_path):
    dues(tmp_path, early="2026-01-01", late="2026-12-24")
    for bound in ("2026-12-23", "'2026-12-23'", '"2026-12-23"', "'2026-12-23", '2026-12-23"', "\"'2026-12-23'\""):
        assert found(tmp_path, f"due >= {bound}") == ["late.md"], bound
    for bound in ("''", '"'):
        with pytest.raises(ValueError):
            parse_criteria([f"due >= {bound}"])


def test_a_number_is_compared_as_one(tmp_path):
    values = dict(nine="9", ten="10", text='"10.5"', small="-1e3", yes="true", nan=".nan", inf=".inf", word="ten",
                  huge='"1e999"', digits='"' + "9" * 5000 + '"', nan_text='"nan"', other='"１１"', some="[1, 12, x]",
                  day="2026-12-23")
    dues(tmp_path, **values)
    assert found(tmp_path, "due >= 10") == ["some.md", "ten.md", "text.md"]
    assert found(tmp_path, "due < 9.5") == ["nine.md", "small.md", "some.md"]
    assert found(tmp_path, "due > -2000", "due < .5") == ["small.md"]
    note(tmp_path / "id.md", "id: 9007199254740993")
    assert found(tmp_path, "id <= 9007199254740993") == found(tmp_path, "id >= 9007199254740993") == ["id.md"]
    assert found(tmp_path, "id > 9007199254740992") == ["id.md"]


def test_a_text_is_a_comparison_only_when_a_date_or_a_number_follows_its_first_operator(tmp_path):
    note(tmp_path / "text.md", "status: a > 5\nlink: https://a.example/?x>5")
    note(tmp_path / "keys.md", '"a>b": c\n"x<=1": y\n"due >= 2026-12-23": z')
    assert found(tmp_path, "status: a > 5") == found(tmp_path, "link: https://a.example/?x>5") == ["text.md"]
    for asked in ("a>b: c", "x<=1: y", "due >= 2026-12-23: z"):
        assert found(tmp_path, asked) == ["keys.md"], asked
    for bad in ("due >= soon", "due >= 2026-13-01", "due >= 2026-12", "due >=", ">= 5", "a < b > 5", "due != 5"):
        with pytest.raises(ValueError, match="key: value.*due >= 2026-12-23") as refused:
            parse_criteria([bad])
        assert repr(bad) in str(refused.value)


def test_a_number_too_long_to_write_makes_its_note_unreadable_and_stops_nothing(tmp_path):
    """Python writes no int of over 4,300 digits, and YAML reads one from hexadecimal."""
    note(tmp_path / "a.md", "id: 0x" + "f" * 5000 + "\nstatus: open")
    note(tmp_path / "b.md", "status: open")
    told = read_map(walk_of(tmp_path))
    assert told["unreadable"] == ["a.md"] and list(told["props"]) == ["b.md"] and told["notes"] == 2
    assert found(tmp_path, "status: open") == ["b.md"]


def test_a_character_written_as_two_halves_is_the_character(tmp_path):
    r"""`json.dumps` writes an emoji as `\ud83d\ude00`, which YAML reads as two halves no reply can encode."""
    note(tmp_path / "a.md", r'"\ud83d\ude00 key": "\ud83d\ude00 party"' "\n" r'list: ["\U0000d83d\U0000de00", {"in \ud83d\ude00": 1}, "half \ud83d"]'
         "\n" r'plain: "\\ud83d\\ude00 \u00e8"')
    note(tmp_path / "b.md", r'loop: &loop ["\ud83d\ude00", *loop]')
    props = read_map(walk_of(tmp_path))["props"]
    assert props["a.md"] == {"\U0001f600 key": "\U0001f600 party", "list": ["\U0001f600", {"in \U0001f600": 1}, "half \ufffd"],
                             "plain": r"\ud83d\ude00 è"}
    loop = props["b.md"]["loop"]
    assert loop[0] == "\U0001f600" and loop[1] is loop
    assert found(tmp_path, "\U0001f600 key: \U0001f600 PARTY") == ["a.md"]


NESTED = {"flow": "[" * 40_000 + "]" * 40_000, "left open": "[" * 40_000, "dashes": "\n " + "- " * 40_000 + "x",
          "mappings": "{a: " * 40_000 + "}" * 40_000, "indented": "\n" + "\n".join(" " * i + "a:" for i in range(1, 400))}


@pytest.mark.parametrize("how", NESTED)
def test_a_block_nested_too_deep_is_unreadable(tmp_path, how):
    """libyaml calls itself at every level: 40,000 stop the process, 10,000 raised out of the call. In another
    process, because the first would take the tests with it."""
    note(tmp_path / "deep.md", "a: " + NESTED[how])
    note(tmp_path / "b.md", "a: " + "[" * 50 + "]" * 50)
    code = ("import sys; from pathlib import Path; from tests.test_properties import read_map, walk_of; "
            "told = read_map(walk_of(Path(sys.argv[1]))); print(told['unreadable'], list(told['props']))")
    done = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "PYTHONPATH": str(Path(__file__).parent.parent)})
    assert (done.returncode, done.stdout.strip()) == (0, "['deep.md'] ['b.md']"), done.stderr[-300:]


def test_a_block_whose_aliases_multiply_is_unreadable(tmp_path):
    """Ten values, each ten times the one before: 200 characters that are ten thousand million once written out."""
    lines = ["a0: &a0 [x]"] + [f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 10)}]" for i in range(1, 11)]
    note(tmp_path / "a.md", "\n".join(lines))
    note(tmp_path / "b.md", "one: &one [x, y]\ntwo: [*one, *one]\nitself: &it [*it]")
    code = ("import sys, resource; resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30)); from pathlib import Path; "
            "from tests.test_properties import read_map, walk_of; told = read_map(walk_of(Path(sys.argv[1]))); print(told['unreadable'], list(told['props']))")
    done = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "PYTHONPATH": str(Path(__file__).parent.parent)})
    assert (done.returncode, done.stdout.strip()) == (0, "['a.md'] ['b.md']"), done.stderr[-300:]
