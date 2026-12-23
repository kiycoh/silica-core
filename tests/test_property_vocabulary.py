"""Which keys, kinds and values the notes of a folder carry (design of 2026-12-23, stage 3)."""
from __future__ import annotations

import json
import os

import pytest

import silica_core.core as core
from silica_core import Engine, properties
from tests.test_engine import _restore_engine_state  # noqa: F401  (an autouse fixture)
from tests.test_search_by_property import write


@pytest.fixture(autouse=True)
def nothing_gathered(monkeypatch):
    monkeypatch.setattr(core, "_TALLY", None)


@pytest.fixture
def vault(tmp_path):
    """Notes given as {path: frontmatter}, and an Engine on them."""
    def make(notes: dict[str, str]) -> Engine:
        for rel, block in notes.items():
            write(tmp_path / "root", rel, block, "An invoice.")
        return Engine(tmp_path / "root")
    return make


def key(told: dict, name: str) -> dict:
    return next(k for k in told["keys"] if k["key"] == name)


def test_each_key_says_its_kind_how_many_notes_and_its_values_or_range(vault):
    told = vault({
        "a.md": "Type: Task\ndue: 2026-03-01\nn: 10\ntags: [law, law, LAW]", "b.md": "type: task\ndue: 2026-01-10 08:00:00\nn: 9.5",
        "c.md": "type: Person\nn: '11'", "d.md": "type:\nstatus: ''", "e.md": "", "f.md": "a: [open", "x/g.md": "type: Task"}).vocabulary()
    assert told == {"notes": 7, "with_properties": 4, "unreadable": 1, "keys": [
        {"key": "type", "kind": "text", "notes": 4, "values": [["Task", 3], ["Person", 1]], "more": 0},
        {"key": "n", "kind": "number", "notes": 3, "min": 9.5, "max": "11"},
        {"key": "due", "kind": "date", "notes": 2, "min": "2026-01-10T08:00:00", "max": "2026-03-01"},
        {"key": "tags", "kind": "text", "notes": 1, "values": [["law", 1]], "more": 0}], "more_keys": 0}


def test_a_key_of_several_kinds_is_mixed_and_gives_the_count_of_each(vault):
    told = vault({"a.md": "due: 2026-01-01\nmeta: {a: 1}\nm: {b: 2}", "b.md": "due: [2026-01-02, TBD, 7]\nmeta: word\ndone: true",
                  "c.md": "due: {on: 2026-01-01}\ndone: [false, '']"}).vocabulary()
    assert key(told, "due") == {"key": "due", "kind": "mixed", "kinds": {"date": 2, "mapping": 1, "number": 1, "text": 1}, "notes": 3,
                                "values": [["2026-01-01", 1], ["2026-01-02", 1], ["7", 1], ["TBD", 1]], "more": 0}
    assert key(told, "meta") == {"key": "meta", "kind": "text", "kinds": {"mapping": 1, "text": 1}, "notes": 2,
                                 "values": [["word", 1]], "more": 0}  # a mapping is counted and is no value
    assert key(told, "m") == {"key": "m", "kind": "text", "kinds": {"mapping": 1}, "notes": 1, "values": [], "more": 0}
    assert key(told, "done") == {"key": "done", "kind": "text", "notes": 2, "values": [["False", 1], ["True", 1]], "more": 0}


def test_a_link_is_said_by_the_name_a_criterion_finds_it_by(vault):
    told = vault({"a.md": 'people: ["[[People/Mario Rossi|Mario]]", "[[Anna#Work]]"]', "b.md": 'people: "[[Mario Rossi]]"',
                  "c.md": "people: [[Staff/Mario Rossi]]", "d.md": "people:\n  - [[Mario Rossi]]\n  - [[Anna]]",
                  "e.md": 'met: "[[Anna]]"', "f.md": "met: Anna, by chance"}).vocabulary()
    people = key(told, "people")
    assert people["kind"] == "link" and people["notes"] == 4 and "kinds" not in people
    assert people["values"] == [["Mario Rossi", 3], ["Anna", 2], ["Staff/Mario Rossi", 1]] and people["more"] == 0
    assert key(told, "met")["kind"] == "mixed" and key(told, "met")["kinds"] == {"link": 1, "text": 1}


def test_a_key_of_links_says_the_types_its_names_reach(vault):
    notes = {"a.md": 'people: ["[[Mario Rossi]]", "[[Anna]]", "[[Nobody]]", "[[bare]]"]', "b.md": 'people: "[[x/mario rossi]]"',
             "c.md": "people: [[p/Luca]]\nfirm: Acme", "p/Mario Rossi.md": "type: Person", "q/Mario Rossi.md": "type: [person, Client]",
             "p/Anna.md": 'type: "[[Person]]"', "p/Luca.md": "type: Person", "bare.md": ""}
    engine = vault(notes)
    told = engine.vocabulary()
    # by name: Mario Rossi (two notes, two types), Anna and p/Luca; Nobody is no note and bare has no type
    assert key(told, "people")["to"] == {"Person": 3, "": 2, "Client": 1}
    assert all("to" not in k for k in told["keys"] if k["key"] != "people")
    assert key(engine.vocabulary(folder="p"), "type")["values"] == [["Person", 3]]
    write(engine.root, "p/d.md", 'people: "[[Anna]]"', "A note.")
    assert "to" not in key(engine.vocabulary(folder="p"), "people")


def test_a_key_of_many_values_says_how_many_and_forty_keys_are_listed(vault):
    many = {f"n{i:02}.md": f"title: Title {i:02}\nstate: s{i % 20:02}\nstatus: open" for i in range(21)}
    told = vault(many | {"z.md": "\n".join(f"k{i:02}: v" for i in range(45))}).vocabulary()
    assert key(told, "title") == {"key": "title", "kind": "text", "notes": 21, "distinct": 21}
    assert key(told, "state")["values"][:2] == [["s00", 2], ["s01", 1]] and len(key(told, "state")["values"]) == 20
    assert [k["key"] for k in told["keys"]] == ["state", "status", "title"] + [f"k{i:02}" for i in range(37)]
    assert told["more_keys"] == 8


def written_out(told: dict) -> str:
    return json.dumps(told, ensure_ascii=False)  # as the tools write a reply


def worst(kind: str, at: int) -> str:
    """The 20 values of 200 characters of one key, of one kind."""
    text = f"{at:02}" + "è" * 197
    return {"text": text, "link": f'"[[{text}]]"', "date": f"2026-01-{1 + at:02}T10:00:00", "number": f"{'9' * 198}{at:02}",
            "mixed": f'"[[{text}]]"' if at % 2 else text}[kind]


def test_the_whole_is_held_to_its_size_and_each_cut_is_counted(vault):
    kinds = ["text", "link", "date", "number", "mixed"]
    notes = {f"{at:02}.md": "\n".join(f"key{i:02}: {worst(kinds[i % 5], at)}" for i in range(60)) for at in range(20)}
    told = vault(notes | {f"t{at:02}.md": f"type: {worst('text', at)}" for at in range(20)}).vocabulary()
    assert len(written_out(told)) <= 4096
    assert len(told["keys"]) + told["more_keys"] == 61 and len(told["keys"]) >= 20
    assert {k["kind"] for k in told["keys"]} == set(kinds)
    for k in told["keys"]:
        if k["kind"] in ("text", "link", "mixed"):
            assert k["distinct"] == 20 if "distinct" in k else len(k["values"]) + k["more"] == 20


def test_long_values_are_cut_before_any_is_left_out(vault):
    engine = vault({f"{at:02}.md": f"title: {worst('text', at)}\nstatus: open\ntype: Short {at % 3}" for at in range(20)})
    told = engine.vocabulary()
    title = key(told, "title")
    assert len(title["values"]) == 20 and title["more"] == 0 and told["cut"] == 20
    assert all(len(text) == 40 and text.endswith("…") for text, _ in title["values"])
    assert key(told, "status")["values"] == [["open", 20]] and len(written_out(told)) <= 4096
    small = vault({"small/a.md": f"title: {worst('text', 1)}"}).vocabulary(folder="small")
    assert "cut" not in small and small["keys"][0]["values"] == [[worst("text", 1), 1]]  # it fits, so it is whole


def test_no_key_nor_type_nor_number_takes_the_room_of_the_others(vault):
    notes = {f"{at:02}.md": f"{'k' * 900}{at % 3}: v\nn: {'9' * 4000}\nstatus: open\npeople: \"[[{at:02}]]\"\ntype: {worst('text', at)}"
             for at in range(30)}
    told = vault(notes).vocabulary()
    assert len(written_out(told)) <= 4096 and {"n", "status", "people", "type"} <= {k["key"] for k in told["keys"]}
    assert key(told, "n")["max"] == "9" * 39 + "…" and told["cut"] > 0
    people = key(told, "people")
    assert sum(people["to"].values()) + people["to_more"] == 30


def test_a_cut_no_longer_shown_is_no_longer_counted(vault):
    """40 keys, and the long texts are under the last: leaving that key out leaves nothing cut."""
    block = "\n".join(f"{'k' * 30}{i:02}: [{', '.join(f'v{n}' for n in range(20))}, 1, 2026-01-01]" for i in range(39))
    told = vault({"a.md": block, "b.md": block, "c.md": f"last: {worst('text', 1)}"}).vocabulary()
    assert told["more_keys"] > 0 and "last" not in {k["key"] for k in told["keys"]} and "cut" not in told


def test_every_value_shown_finds_as_many_notes_as_it_says(vault):
    engine = vault({
        "a.md": 'v: [Open, open, 3, "3", true, 2026-01-01, "[[P/Anna|A]]", "x: y"]\nwhen: 2026-01-01 10:00:00',
        "b.md": "v: [OPEN, 3.0, [Anna], [P/Anna], [1, 2]]\nwhen: soon", "c.md": "v: [[Q/Anna]]\nwhen: 2026-01-01T10:00:00Z"})
    told = engine.vocabulary()
    pairs = [(k["key"], text, count) for k in told["keys"] for text, count in k["values"]]
    assert len(pairs) == 13 and ("v", "OPEN", 2) in pairs and ("v", "Anna", 2) in pairs
    for name, text, count in pairs:
        found = engine.files(prop=[f"{name}: {text}"])["total"]
        assert found == count or (text == "P/Anna" and found == 2), (name, text)  # a.md too: its link has that path


def test_a_vault_that_did_not_change_is_told_again_without_reading_its_values(vault, monkeypatch):
    engine = vault({"a.md": "type: Task", "x/b.md": 'type: Person\nmet: "[[a]]"'})
    engine.vocabulary()["keys"].clear()  # a caller's own copy, the first time and the next
    first = engine.vocabulary()
    engine.vocabulary()["keys"].clear()
    assert len(first["keys"]) == 2
    said = properties._said
    monkeypatch.setattr(properties, "_said", lambda *a: pytest.fail("gathered again"))
    assert engine.vocabulary() == first
    monkeypatch.setattr(properties, "_said", said)
    assert engine.vocabulary(within=["x"])["notes"] == 1
    assert [k["key"] for k in engine.vocabulary(folder="x")["keys"]] == ["met", "type"] and "to" not in engine.vocabulary(folder="x")["keys"][0]
    write(engine.root, "a.md", "type: Finished", "An invoice.")
    assert key(engine.vocabulary(), "type")["values"] == [["Finished", 1], ["Person", 1]]


# --- in a listing --------------------------------------------------------------

def test_the_first_page_of_a_listing_says_which_properties_there_are(vault, monkeypatch):
    engine = vault({"a.md": "type: Task", "b.md": "type: Person", "x/c.md": "due: 2026-01-01", "bare/d.md": ""})
    core.gather_properties()  # as a server does when it starts
    told, plain = core.silica_files(limit=2), engine.files(limit=2)
    assert told.pop("properties") == engine.vocabulary() and told == plain and "properties" not in plain
    assert "properties" not in core.silica_files(limit=2, cursor="2") and "properties" not in core.silica_files(folder="no")
    assert core.silica_files(folder="bare") == engine.files(folder="bare")  # no property there: the reply as it was
    assert core.silica_files(folder="x")["properties"] == engine.vocabulary(folder="x")
    # of the folder, whatever the rows are narrowed to
    for scope in ({"prop": ["type: task"]}, {"order": "due"}, {"status": "failed"}, {"since": "2099-01-01"}):
        assert core.silica_files(**scope)["properties"] == engine.vocabulary(), scope


def test_a_listing_walks_once_and_reads_only_the_notes_that_changed(vault, monkeypatch):
    engine = vault({"a.md": "type: Task", "b.md": "type: Person", "x/c.md": "type: Person"})
    core.gather_properties()
    walks, reads, walk, read = [], [], core._walk, properties._read_block
    monkeypatch.setattr(core, "_walk", lambda *a: walks.append(a) or walk(*a))
    monkeypatch.setattr(properties, "_read_block", lambda full: reads.append(str(full)) or read(full))
    assert core.silica_files()["properties"]["notes"] == 3 and len(walks) == 1 and reads == []
    write(engine.root, "new.md", "type: Task", "An invoice.")
    assert key(core.silica_files()["properties"], "type")["values"] == [["Person", 2], ["Task", 2]]
    assert [r.rsplit("/", 1)[1] for r in reads] == ["new.md"]


def test_a_listing_without_the_keys_at_hand_does_not_wait_for_them(vault, monkeypatch):
    engine = vault({"a.md": "type: Task", "b.md": "type: Person"})
    with monkeypatch.context() as patched:
        patched.setattr(properties, "_read_block", lambda full: pytest.fail("read for a listing that asked for no property"))
        assert core.silica_files() == engine.files()
    core.gather_properties()
    assert "properties" in core.silica_files()
    monkeypatch.setattr(core, "STALE_BUDGET", 1)
    monkeypatch.setattr(core, "gather_properties_apart", lambda: None)
    for rel in ("c.md", "d.md"):
        write(engine.root, rel, "type: Task", "An invoice.")
    assert core.silica_files() == engine.files()


def test_what_is_kept_up_note_by_note_is_the_vocabulary_of_the_notes(vault):
    """A listing's, after edits seen by a search, by a listing, and by a listing of one folder."""
    engine = vault({f"{at % 3}/n{at}.md": f"type: T{at % 4}\nTitle: note {at}\nsee: ['[[n{at + 1}]]', '[[n{at + 9}]]']\ndue: 2026-01-{at + 1:02}\nn: [{at}, x]"
                    for at in range(24)} | {"0.md": "type: own", "odd.md": "a: [b"})
    core.gather_properties()

    def agree():
        for folder in ("", "0", "1", "2"):
            assert core.silica_files(folder=folder)["properties"] == engine.vocabulary(folder=folder), folder
    agree()
    steps = [("0/n0.md", "type: t1\nTITLE: Note 3\ndue: soon"), ("1/n1.md", ""), ("1/n4.md", "see: ['[[n1]]', '[[N1]]', n1]\ndue: 1999-01-01"),
             ("2/new.md", "type: [T1, T2]\nmeta: {a: 1}"), ("odd.md", "a: b"), ("2/n2.md", None), ("0/n3.md", "type: T9"), ("0/n3.md", None)]
    for at, (rel, block) in enumerate(steps):
        if block is None:
            (engine.root / rel).unlink()
        else:
            write(engine.root, rel, block, "An invoice.")
            os.utime(engine.root / rel, (1e9 + at, 1e9 + at))
        [lambda: core.silica_search("invoice"), core.silica_files, lambda: core.silica_files(folder=rel.split("/")[0])][at % 3]()
        agree()


def test_two_folders_that_differ_in_case_are_listed_apart(vault):
    engine = vault({"In/a.md": "type: One", "in/b.md": "type: Two"})
    if len(list(engine.root.iterdir())) < 2:
        pytest.skip("this disk does not tell case")
    core.gather_properties()
    assert key(core.silica_files(folder="In")["properties"], "type")["values"] == [["One", 1]]


def test_a_folders_listing_reads_no_note_of_a_folder_whose_name_begins_the_same(vault, monkeypatch):
    engine = vault({"In/a.md": "type: One"} | {f"Inner/{at}.md": "type: Two" for at in range(3)})
    core.gather_properties()
    monkeypatch.setattr(core, "STALE_BUDGET", 2)
    assert core.silica_files(folder="In")["properties"] == engine.vocabulary(folder="In")


def test_a_time_set_back_after_a_folders_listing_is_seen(vault):
    engine = vault({"x/a.md": "type: One", "b.md": "type: Two"})
    note = engine.root / "x" / "a.md"
    os.utime(note, (1e9, 1e9))
    core.gather_properties()
    for value, at, folder in (("Three", 1.1e9, "x"), ("Later", 1e9, "")):
        note.write_text(f"---\ntype: {value}\n---\n")
        os.utime(note, (at, at))
        assert core.silica_files(folder=folder)["properties"] == engine.vocabulary(folder=folder), value


def test_the_vocabulary_says_nothing_of_a_note_outside_the_list(vault):
    engine = vault({"in/a.md": 'type: Task\npeople: "[[Mario]]"', "in/b.md": "type: Task",
                    "out/Mario.md": 'type: Secret\nhidden: "[[Anna]]"\nstatus: closed', "out/broken.md": "a: [b"})
    whole, told = engine.vocabulary(), engine.vocabulary(within=["in"])
    assert key(whole, "people")["to"] == {"Secret": 1} and key(whole, "hidden") and whole["unreadable"] == 1
    assert told == {"notes": 2, "with_properties": 2, "unreadable": 0, "more_keys": 0, "keys": [
        {"key": "type", "kind": "text", "notes": 2, "values": [["Task", 2]], "more": 0},
        {"key": "people", "kind": "link", "notes": 1, "to": {"": 1}, "values": [["Mario", 1]], "more": 0}]}
    assert engine.vocabulary(within=[])["keys"] == []


def test_a_note_written_now_whose_list_holds_itself_is_told_twice(vault):
    engine = vault({"a.md": "type: Task"})
    (engine.root / "new.md").write_text("---\npeople: &people [*people]\n---\n")  # read again at every call
    assert engine.vocabulary() == engine.vocabulary() and engine.vocabulary()["notes"] == 2


def test_a_tag_is_one_value_with_its_sign_and_without(vault):
    told = vault({"a.md": 'tags: ["#law", "#a/b"]', "b.md": "tags: law", "c.md": 'colour: "#law"'}).vocabulary()
    assert key(told, "tags")["values"] == [["law", 2], ["a/b", 1]] and key(told, "colour")["values"] == [["#law", 1]]


def test_a_mixed_key_has_the_range_its_order_would_use(vault):
    engine = vault({"a.md": "when: 2026-03-01\nsize: [1, 2, 3, 4]\neven: 2026-01-01\nlinks: '[[a]]'", "b.md": "when: [2025-01-01, 2025-06-01]\nsize: 2026-01-01\neven: 5",
                    "c.md": "when: 24/10/2025 14:12\nsize: 2026-02-01\nlinks: soon", "d.md": "when: 7"})
    told = engine.vocabulary()
    assert key(told, "when") == {"key": "when", "kind": "mixed", "notes": 4, "kinds": {"date": 3, "number": 1, "text": 1},
                                 "min": "2025-01-01", "max": "2026-03-01",
                                 "values": [["2025-01-01", 1], ["2025-06-01", 1], ["2026-03-01", 1], ["24/10/2025 14:12", 1], ["7", 1]], "more": 0}
    assert key(told, "when")["min"] == engine.files(order="when")["files"][0]["value"]
    # `size` goes by its dates, in more notes, and they are 2 of 6 values; half is not most
    assert not any("min" in key(told, name) or "max" in key(told, name) for name in ("size", "even", "links"))


def test_the_keys_most_notes_carry_keep_their_values(vault):
    """15 keys alike would fill the size with a few values each: the first are whole, and no key has none."""
    notes = {f"{at:02}.md": "\n".join(f"key{i:02}: {i:02} v{at:02}" for i in range(15)) + f"\npeople: \"[[p{at}]]\"" for at in range(20)}
    told = vault(notes | {f"p{at}.md": f"kind: K\ntype: T{at}" for at in range(6)}).vocabulary()
    shown = [len(key(told, f"key{i:02}")["values"]) for i in range(15)]
    assert shown[:8] == [20] * 8 and shown[-1] == 1 and sorted(shown, reverse=True) == shown
    assert len(written_out(told)) <= 4096 and told["more_keys"] == 0
    assert all(k["more"] == 20 - len(k["values"]) for k in told["keys"] if k["key"].startswith("key"))


def test_links_that_are_half_of_the_values_say_no_types(vault):
    told = vault({"a.md": 'half: "[[b]]"\nmost: ["[[b]]", "[[c]]", x]', "b.md": "half: word\ntype: Person"}).vocabulary()
    assert "to" not in key(told, "half") and key(told, "most")["to"] == {"": 1, "Person": 1}


def test_a_key_written_twice_in_one_note_is_the_first(vault):
    told = vault({"a.md": "Due: one\ndue: two"}).vocabulary()
    assert key(told, "due") == {"key": "due", "kind": "text", "notes": 1, "values": [["one", 1]], "more": 0}


def test_types_that_are_one_once_cut_are_counted_together(vault):
    kinds = [worst("text", 1), worst("text", 1) + "!"]  # they differ past the 40th character
    told = vault({f"{at}.md": f"type: {kinds[at]}\npeople: ['[[0]]', '[[1]]']\nlong: {'x' * 4000}"
                  for at in (0, 1)}).vocabulary()
    assert key(told, "people")["to"] == {kinds[0][:39] + "…": 2}


def test_a_vocabulary_leaves_nothing_of_its_own_with_the_notes(vault, monkeypatch):
    """What a filter compares is kept with each note, for the key asked: a vocabulary asks for all of them, once."""
    engine = vault({"a.md": "type: Task\ndue: 2026-01-01\npeople: '[[a]]'", "b.md": "n: [1, 2]\nempty: ''"})
    monkeypatch.setattr(properties, "_texts", lambda *a: pytest.fail("widened for a filter nobody asked"))
    monkeypatch.setattr(properties._Note, "readings", lambda *a: pytest.fail("kept for a comparison nobody asked"))
    assert engine.vocabulary()["with_properties"] == 2 and [k["key"] for k in engine.vocabulary()["keys"]] == ["due", "n", "people", "type"]
