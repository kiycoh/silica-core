# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""What a search says of the notes' properties: the values of a key whose
criterion found nothing, and, with no `prop`, which keys there are to ask by."""
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from silica_core import core, embeddings, properties
from silica_core.onboarding.adopt import mark_root
from silica_core.ui.mcp import configure_retrieval
from tests.test_engine import _restore_engine_state  # noqa: F401
from tests.test_property_vocabulary import key, nothing_gathered as _nothing_gathered, vault as _vault
from tests.test_search_by_property import write

vault, nothing_gathered = _vault, _nothing_gathered  # the fixtures


# --- the key a criterion named and found nothing under --------------------------

def test_a_criterion_that_finds_nothing_is_answered_with_its_keys_values(vault):
    engine = vault({"a.md": "type: Contract\nstatus: open\ndue: 2026-01-01", "b.md": "type: Person\nstatus: open", "c.md": "type: Contract"})
    told = engine.vocabulary()
    for reply in (engine.search("invoice", prop=["type: contrct", "status: open"]),
                  core.silica_search("invoice", prop=["type: contrct", "status: open"])):
        assert reply["hits"] == [] and reply["scope"]["prop_values"] == [key(told, "type")]
        assert "properties" not in reply["scope"]
    assert engine.search("invoice", prop=["due > 2027-01-01"])["scope"]["prop_values"] == [key(told, "due")]
    # both, as the vocabulary orders them, and a key asked twice once
    asked = ["due > 2027-01-01", "type: x", "type: y"]
    assert engine.search("invoice", prop=asked)["scope"]["prop_values"] == [key(told, "type"), key(told, "due")]


def test_a_criterion_has_one_answer(vault):
    """The values, or what to write in its place, or that no note has the key."""
    engine = vault({"a.md": "type: Contract\ndue: 2026-01-01", "b.md": "type: Person\nstatus: open"})
    scope = engine.search("invoice", prop=["due > 2026", "kind: x", "type: >=3"])["scope"]
    assert len(scope["prop_hints"]) == 2 and scope["prop_unknown"] == ["kind"] and "prop_values" not in scope
    # each finds a note, and no note both: neither key's values say why
    assert "prop_values" not in engine.search("invoice", prop=["due: 2026-01-01", "status: open"])["scope"]
    assert "prop_values" not in engine.search("invoice", prop=["type: person"])["scope"]
    assert "prop_values" not in engine.files(prop=["type: contrct"])["scope"]  # a listing has them under `properties`


def test_the_values_told_are_those_of_the_notes_the_search_may_see(vault):
    engine = vault({"in/a.md": "type: Contract", "in/b.md": "type: Person", "out/c.md": "type: Secret\nhidden: yes", "out/d.md": "type: Person"})
    seen = {"key": "type", "kind": "text", "notes": 2, "values": [["Contract", 1], ["Person", 1]], "more": 0}
    for scope in ({"within": ["in"]}, {"folder": "in"}):
        assert engine.search("invoice", prop=["type: x"], **scope)["scope"]["prop_values"] == [seen]
        reply = engine.search("invoice", prop=["hidden: x"], **scope)
        assert reply["scope"]["prop_unknown"] == ["hidden"] and "prop_values" not in reply["scope"]


# --- the keys there are, in a search that asked for none ------------------------

def told(**scope) -> list[str] | None:
    """What a search says of the properties, once the server has gathered them."""
    core.gather_properties()
    return core.silica_search("invoice", **scope)["scope"].get("properties")


def many(block: str, n: int = 3, folder: str = "", at: int = 0) -> dict[str, str]:
    """`n` notes with this frontmatter, `{i}` in it being each one's number."""
    return {f"{folder}n{at + i}.md": block.replace("{i}", str(at + i)) for i in range(n)}


def test_a_search_names_the_keys_there_are_to_ask_by_and_none_of_their_values(vault):
    vault(many("type: Contract{i}\ndue: 2026-01-0{i}\npeople: \"[[Mario{i}]]\"\nyear: 199{i}\n", at=1)
          | many("type: Contract\nlast modified: 2025-05-05", 4, at=10) | many("last modified: 24/10/2025 14:1{i}", 2, at=20))
    assert told() == ["type (text, 4 values): 7 notes", "last modified (date 4, text 2): 6 notes",
                      "due (date): 3 notes", "people (link): 3 notes", "year (number): 3 notes",
                      'narrow with prop=["key: value", "last modified >= 2026-12-23"]; in order: silica_files(prop=[...], order="last modified")']


def test_only_a_key_worth_asking_by_is_named(vault):
    vault(many("few: a\nmany: v{i}\nsame: X\nnote: {a: 1}\ntwelve: v{i}", 12) | many("same: x\nmany: v{i}\nrare: 2026-01-01", 2, at=12))
    assert told() == ["same (text, 1 value): 14 notes", "few (text, 1 value): 12 notes", "twelve (text, 12 values): 12 notes",
                      'narrow with prop=["key: value"]; more keys in silica_files()']


def test_a_mixed_key_is_what_over_half_of_its_values_are(vault):
    """A `title` that is a year in four notes is a text, with as many values as titles."""
    vault(many("title: T{i}\nsource: http://{i}\nrating: good\nhalf: 2026-01-0{i}", 9, at=1)
          | many("title: 198{i}\nsource: '[[Book {i}]]'\nrating: {i}\nhalf: word", 9, at=10))
    assert told() == ["half (text, 10 values): 18 notes", "rating (text, 10 values): 18 notes",
                      'narrow with prop=["key: value"]; more keys in silica_files()']


def test_a_text_is_named_up_to_twelve_values(vault):
    vault(many("twelve: v{i}", 12) | many("thirteen: v{i}", 13, folder="x/"))
    assert told() == ["twelve (text, 12 values): 12 notes", 'narrow with prop=["key: value"]; more keys in silica_files()']


def test_six_keys_and_six_hundred_characters_and_where_the_rest_is(vault):
    vault(many("\n".join(f"key{i}: 2026-01-01" for i in range(9))))
    lines = told()
    assert [line.split(" ")[0] for line in lines[:-1]] == [f"key{i}" for i in range(6)] and lines[-1].endswith("; more keys in silica_files()")
    long = "\n".join(f"{i}{'k' * 200}: [2026-01-01, 2026-01-02, 2026-01-03, 2026-01-04, 2026-01-05, 5, '[[a]]', word, {{a: 1}}]" for i in range(9))
    vault(many(long, folder="long/") | many('"a\\"\\nb": 1\n"-c": 1\n"d:e": 1', folder="odd/"))
    lines = told(folder="long")
    assert len(json.dumps(lines, ensure_ascii=False)) <= 600 and 1 < len(lines) < 7 and "k" * 41 not in str(lines)
    assert lines[-1].endswith('; more keys in silica_files(folder="long")')
    assert told(folder="odd")[-1] == 'narrow with prop=["key: value"]'  # none of these can be written in a criterion as it is


def test_the_hint_promises_no_number_the_listing_does_not_keep(vault):
    """A listing names 40 keys: of 48, six named here, it adds 34 and not 42."""
    vault(many("\n".join(f"key{i:02}: 2026-01-01" for i in range(48)), folder="a \"b\"/In/"))
    listed = core.silica_files(folder='a "b"/In') if told() else {}
    assert (len(listed["properties"]["keys"]), listed["properties"]["more_keys"]) == (40, 8)
    assert told()[-1].endswith("; more keys in silica_files()")
    assert told(folder='A "b"/in/')[-1].endswith(r'; more keys in silica_files(folder="a \"b\"/In")')  # as the listing takes it


def test_a_search_says_nothing_until_the_keys_are_gathered_nor_where_there_are_none(vault):
    vault(many("type: Task", folder="typed/") | many("", folder="bare/") | many("type: Task\ntitle: T{i}", 2, folder="few/"))
    before = {folder: core.silica_search("invoice", folder=folder) for folder in ("", "typed", "bare", "few")}
    assert not any("properties" in reply["scope"] for reply in before.values())
    assert told() and told(folder="typed")
    for folder in ("bare", "few"):
        assert json.dumps(core.silica_search("invoice", folder=folder)) == json.dumps(before[folder])
    after = core.silica_search("invoice")
    assert after["scope"].pop("properties") and json.dumps(after) == json.dumps(before[""])


def test_only_the_tool_and_only_without_a_prop_carries_the_hint(vault):
    engine = vault(many("type: Task"))
    assert told() and told(prop=[])
    assert "properties" not in core.silica_search("invoice", prop=["type: task"])["scope"]
    assert "properties" not in engine.search("invoice")["scope"] and "properties" not in engine.search("invoice", within=["n0.md"])["scope"]


def test_the_hint_is_of_the_folder_asked(vault):
    vault(many("type: Task\nhidden: 2026-01-01", folder="Out/") | many("type: Person{i}", folder="In/Deep/") | many("type: Person{i}", 2, folder="In/")
          | {"In.md": "type: Folder", "In/Deep.md": "type: Folder", "Inner/x.md": "type: Other"})
    assert told(folder="In")[0] == "type (text, 4 values): 7 notes"  # and In.md, the folder's own note, as `prop` has it
    assert told(folder="in/deep")[0] == told(folder="In/Deep/")[0] == "type (text, 4 values): 4 notes"
    assert told(folder="Out")[:2] == ["hidden (date): 3 notes", "type (text, 1 value): 3 notes"]
    for folder in ("In", "In/Deep"):
        assert "hidden" not in str(told(folder=folder)) and len(told(folder=folder)) == 2
    assert told(folder="none") is None
    assert told(folder="In")[0] == "type (text, 4 values): 7 notes"  # asked again, the same


def test_the_hint_is_of_the_notes_as_they_are_now(vault, monkeypatch):
    engine = vault(many("type: Task\ndue: 2026-01-01", 4) | many("type: Person", 3, folder="x/"))
    assert told()[:2] == ["type (text, 2 values): 7 notes", "due (date): 4 notes"]
    reads, read = [], properties._read_block
    monkeypatch.setattr(properties, "_read_block", lambda full: reads.append(str(full)) or read(full))
    now = lambda **scope: core.silica_search("invoice", **scope)["scope"].get("properties")
    assert now()[0] == "type (text, 2 values): 7 notes" and reads == []

    (engine.root / "n0.md").write_text("---\ntype: Done\ndue: soon\n---\n")
    assert now()[:2] == ["type (text, 3 values): 7 notes", "due (date 3, text 1): 4 notes"]
    assert {r.rsplit("/", 1)[1] for r in reads} == {"n0.md"}
    (engine.root / "n1.md").unlink()
    (engine.root / "x" / "new.md").write_text("---\ntype: Person\nsize: 3\n---\n")
    assert now()[:2] == ["type (text, 3 values): 7 notes", "due (date 2, text 1): 3 notes"]
    assert now(folder="x")[0] == "type (text, 1 value): 4 notes"
    (engine.root / "n0.md").unlink()
    kept = now()
    assert kept[0] == "type (text, 2 values): 6 notes" and "due" not in kept[1]
    core._TALLY = None
    assert told() == kept  # as if gathered anew


def test_a_note_changed_twice_in_one_tick_is_read_again(vault):
    engine = vault(many("type: Task", 3))
    note = engine.root / "n0.md"
    note.write_text("---\ntype: One\n---\n")
    st = note.stat()
    assert told()[0] == "type (text, 2 values): 3 notes"
    note.write_text("---\ntype: Task\n---\n")
    os.utime(note, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert core.silica_search("invoice")["scope"]["properties"][0] == "type (text, 1 value): 3 notes"


def test_a_search_never_waits_for_the_keys(vault, monkeypatch):
    engine = vault(many("type: Task", 4))
    assert told()
    monkeypatch.setattr(core, "STALE_BUDGET", 2)
    started = []
    monkeypatch.setattr(core, "gather_properties_apart", lambda: started.append(1))
    for i in range(3):
        write(engine.root, f"n{i}.md", "type: Done", "An invoice.")
        os.utime(engine.root / f"n{i}.md", (1e9, 1e9))
    # more notes than one search refreshes: gathered anew apart, and nothing is said meanwhile
    assert "properties" not in core.silica_search("invoice")["scope"] and started == [1]
    assert "properties" not in core.silica_search("invoice")["scope"] and started == [1]
    assert told()[0] == "type (text, 2 values): 4 notes"
    with core._TALLYING:  # another search is bringing them up to date
        assert "properties" not in core.silica_search("invoice")["scope"]


@pytest.mark.parametrize("retrieval", ["lexical", "local-hybrid"])
def test_a_servers_second_search_has_the_hint(vault, monkeypatch, retrieval):
    vault(many("type: Task"))
    monkeypatch.setattr("silica_core.models.use_installed", lambda embedder: None)
    monkeypatch.setattr(embeddings, "enabled", lambda: False)
    warm_up = configure_retrieval(retrieval)
    assert (warm_up is None) == (retrieval == "lexical")
    core.silica_search("invoice")
    for thread in threading.enumerate():
        if thread.name in ("silica-properties", "silica-warm-up"):
            thread.join(10)
    assert core.silica_search("invoice")["scope"]["properties"][0] == "type (text, 1 value): 3 notes"


def test_another_root_gets_no_hint_of_this_one(vault, tmp_path, monkeypatch):
    vault(many("type: Task"))
    assert told()
    for i in range(3):  # the same names and times
        write(tmp_path / "other", f"n{i}.md", "", "An invoice.")
    core.CONFIG.vault_path = str(tmp_path / "other")
    assert "properties" not in core.silica_search("invoice")["scope"]


def test_a_note_that_could_not_be_opened_is_read_once_it_can(vault):
    engine = vault(many("type: Task", 4))
    note = engine.root / "n0.md"
    note.chmod(0)
    try:
        if os.access(note, os.R_OK):
            pytest.skip("this user reads any file")
        assert told()[0] == "type (text, 1 value): 3 notes"
    finally:
        note.chmod(0o644)  # which moves neither its time nor its size
    assert core.silica_search("invoice")["scope"]["properties"][0] == "type (text, 1 value): 4 notes"


def test_two_folders_that_differ_in_case_have_no_hint_of_one(vault):
    """A search by folder takes both."""
    engine = vault(many("type: One", folder="In/") | many("type: Two", folder="in/"))
    if len(list(engine.root.iterdir())) < 2:
        pytest.skip("this disk does not tell case")
    assert told()[0] == "type (text, 2 values): 6 notes" and told(folder="in") is None and told(folder="In") is None


def test_notes_refused_while_the_keys_are_gathered_are_no_change_after(vault, monkeypatch):
    engine = vault(many("type: Task", 3) | many("type: Person", 3, folder="shut/"))
    core.silica_search("invoice")  # the index holds them
    monkeypatch.setattr(core, "STALE_BUDGET", 2)
    monkeypatch.setattr(core, "gather_properties_apart", lambda: None)
    (engine.root / "shut").chmod(0)
    try:
        if os.access(engine.root / "shut", os.R_OK):
            pytest.skip("this user reads any folder")
        assert told()[0] == "type (text, 1 value): 3 notes"
    finally:
        (engine.root / "shut").chmod(0o755)


def test_a_folder_the_system_refuses_is_not_counted(vault):
    engine = vault(many("type: Task", 3) | many("type: Person", 3, folder="shut/"))
    assert told()[0] == "type (text, 2 values): 6 notes"
    (engine.root / "shut").chmod(0)
    try:
        if os.access(engine.root / "shut", os.R_OK):
            pytest.skip("this user reads any folder")
        assert core.silica_search("invoice")["scope"]["properties"][0] == "type (text, 1 value): 3 notes"
    finally:
        (engine.root / "shut").chmod(0o755)
    assert core.silica_search("invoice")["scope"]["properties"][0] == "type (text, 2 values): 6 notes"


def test_vectors_that_are_there_are_loaded_before_the_keys_are_gathered(vault, monkeypatch):
    """A first search waits for them; vectors still to make take minutes, and the keys do not wait for those."""
    vault(many("type: Task"))
    order = []
    monkeypatch.setattr(embeddings, "enabled", lambda: True)
    monkeypatch.setattr(embeddings, "_local_model", lambda: False)
    monkeypatch.setattr("silica_core.models.wait_first_answer", lambda url: None)
    monkeypatch.setattr("silica_core.models.use_installed", lambda embedder: None)
    monkeypatch.setattr(core, "build_index", lambda embed=False: order.append("vectors" if embed else "words") or {})
    monkeypatch.setattr(core, "gather_properties_apart", lambda: order.append("keys" if embeddings._LEXICAL.is_set() else "too soon"))
    for held, expected in (({}, ["words", "vectors", "keys"]), (None, ["words", "keys", "vectors", "keys"])):
        order.clear()
        monkeypatch.setattr(embeddings, "load", lambda held=held: held)
        configure_retrieval("local-hybrid").join(10)
        assert order == expected


def test_keys_that_cannot_be_gathered_cost_the_search_nothing_else(vault, monkeypatch):
    vault(many("type: Task"))
    fetched = []
    monkeypatch.setattr(embeddings, "enabled", lambda: True)
    monkeypatch.setattr(embeddings, "_local_model", lambda: False)
    monkeypatch.setattr(embeddings, "load", lambda: None)
    monkeypatch.setattr(embeddings, "fetch_code_words", lambda: fetched.append(1))
    monkeypatch.setattr("silica_core.models.wait_first_answer", lambda url: None)
    monkeypatch.setattr(core, "build_index", lambda embed=False: {})
    monkeypatch.setattr(threading, "excepthook", lambda args: None)

    def broken():
        raise RuntimeError("a frontmatter nobody thought of")
    monkeypatch.setattr(core, "gather_properties", broken)
    monkeypatch.setattr("silica_core.models.use_installed", lambda embedder: None)
    configure_retrieval("local-hybrid").join(10)
    assert embeddings.warmup_state()["state"] == "ready" and fetched == [1]


def test_keys_that_could_not_be_gathered_are_tried_again_a_minute_later(vault, monkeypatch):
    vault(many("type: Task"))
    clock, tries, read = [1000.0], [], properties._read_block
    monkeypatch.setattr(core, "_now", lambda: clock[0])
    monkeypatch.setattr(threading, "excepthook", lambda args: None)

    def broken(full):
        tries.append(1)
        raise RuntimeError("a frontmatter nobody thought of")

    def asked(call=lambda: core.silica_search("invoice")["scope"]):
        reply = call()
        for thread in threading.enumerate():
            if thread.name == "silica-properties":
                thread.join(10)
        return reply.get("properties")
    monkeypatch.setattr(properties, "_read_block", broken)
    assert asked() is None and tries == []  # no server gathered here
    core.gather_properties_apart()
    assert asked() is None and asked() is None and asked(core.silica_files) is None and len(tries) == 1
    clock[0] += 61
    assert asked() is None and asked() is None and len(tries) == 2
    monkeypatch.setattr(properties, "_read_block", read)
    assert asked() is None and core._TALLY is None  # within the minute
    clock[0] += 61
    assert asked(core.silica_files) is None and asked()[0] == "type (text, 1 value): 3 notes"


def test_a_note_that_fails_the_keys_does_not_fail_the_call(vault, monkeypatch):
    engine = vault(many("type: Task", 4))
    for at, call in enumerate((lambda: core.silica_search("invoice")["scope"], core.silica_files)):
        assert told()
        write(engine.root, "n0.md", f"type: Done{at}", "An invoice.")
        os.utime(engine.root / "n0.md", (1e9 + at, 1e9 + at))
        with monkeypatch.context() as patched:
            patched.setattr(properties, "_read_block", lambda full: 1 / 0)
            assert "properties" not in call()
        assert core._TALLY is None  # half brought up to date: gathered anew


def gathering() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == "silica-properties"]


def test_the_keys_are_gathered_between_calls_and_never_during_one(vault, monkeypatch):
    engine = vault(many("type: Task", 6))
    reads, read, second = [], properties._read_block, threading.Event()

    def slowly(full):
        reads.append(str(full))
        if len(reads) == 2:
            second.set()
        time.sleep(0.02)
        return read(full)
    monkeypatch.setattr(properties, "_read_block", slowly)
    monkeypatch.setattr(core, "_QUIET", 0.01)
    walks, walk = [], core._inventory
    monkeypatch.setattr(core, "_inventory", lambda *a, **k: walks.append(1) or walk(*a, **k))
    with core.answering():  # it does not begin
        core.gather_properties_apart()
        time.sleep(0.1)
        assert reads == walks == [] and "properties" not in core.silica_search("invoice")["scope"]
    assert second.wait(10)
    with core.answering():  # nor go on, past the note in hand, while any call is in flight
        with core.answering():
            assert "properties" not in core.silica_search("invoice")["scope"]
        time.sleep(0.05)
        held = len(reads)
        time.sleep(0.1)
        assert len(reads) == held <= 3 and gathering()
        # what a steady stream of calls changes meanwhile, one note already read and one not
        for rel in ("n0.md", "n5.md"):
            write(engine.root, rel, "type: Done", "An invoice.")
            os.utime(engine.root / rel, (1e9, 1e9))
        assert "properties" not in core.silica_search("invoice")["scope"]
    for thread in gathering():
        thread.join(10)
    assert core.silica_search("invoice")["scope"]["properties"][0] == "type (text, 2 values): 6 notes"
    assert core.silica_files()["properties"] == engine.vocabulary()


def test_the_keys_wait_for_a_moment_without_calls(vault, monkeypatch):
    """A reply is still to be written when its call ends, and the next may be on its way; so at a server's start."""
    vault(many("type: Task", 4))
    reads, read = [], properties._read_block
    monkeypatch.setattr(properties, "_read_block", lambda full: reads.append(time.monotonic()) or read(full))
    monkeypatch.setattr(core, "_QUIET", 0.2, raising=False)
    started = time.monotonic()
    core.gather_properties_apart()
    for _ in range(3):
        time.sleep(0.1)
        with core.answering():
            assert reads == []
    ended = time.monotonic()
    for thread in gathering():
        thread.join(10)
    assert len(reads) == 4 and reads[0] >= ended + 0.19 > started + 0.4


def test_a_servers_call_is_one_until_it_is_answered(vault, monkeypatch):
    """Whether the tool answers or raises."""
    import anyio
    import mcp.types as types

    from silica_core.tools import TOOLS
    from silica_core.ui.mcp import make_server
    mark_root(vault(many("type: Task")).root)
    during = []
    monkeypatch.setattr(TOOLS["silica_search"], "fn", lambda **asked: during.append(core._NO_CALL.is_set()) or 1 / len(asked["query"]))
    answer = make_server().request_handlers[types.CallToolRequest]
    for query in ("invoice", ""):
        anyio.run(answer, types.CallToolRequest(method="tools/call", params={"name": "silica_search", "arguments": {"query": query}}))
        assert during.pop() is False and core._NO_CALL.is_set()


def test_a_server_answers_whatever_a_frontmatter_holds(vault):
    """Through its own pipe: a reply it cannot write closes the connection, and every later call fails."""
    engine = vault(many(r'"kind \ud83d\ude00": "\ud83d\ude00 party"' "\n" r'due: ["\ud83d", 2026-01-02]', 3)
                   | {"deep.md": "a: " + "[" * 40_000, "loop.md": "a: &a [x, *a]", "half.md": r'"\ud83d": "\ude00"'})
    asks = [("silica_search", {"query": "invoice"}), ("silica_files", {"order": "due"}), ("silica_files", {"prop": ["kind \U0001f600: \U0001f600 party"]}),
            ("silica_search", {"query": "invoice", "prop": ["kind \U0001f600: x"]}), ("silica_search", {"query": "invoice"}), ("silica_files", {})]
    mark_root(engine.root)
    proc = subprocess.Popen([sys.executable, "-c", "import sys; from silica_core.ui.mcp import run_mcp; sys.exit(run_mcp())"], cwd=engine.root,
                            env={**os.environ, "SILICA_VAULT": str(engine.root), "PYTHONPATH": os.pathsep.join(sys.path)},
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    stuck = threading.Timer(60, proc.kill)  # one that failed to write may keep its pipe open and say nothing more
    stuck.start()

    def send(**message):
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        proc.stdin.flush()

    def call(name, arguments):
        send(id=1, method="tools/call", params={"name": name, "arguments": arguments})
        line = proc.stdout.readline()
        assert line, f"{name}({arguments}) was never answered"
        return json.loads(json.loads(line)["result"]["content"][0]["text"])
    try:
        send(id=0, method="initialize", params={"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}})
        assert proc.stdout.readline()
        send(method="notifications/initialized")
        until = time.monotonic() + 20
        while "properties" not in call(*asks[0])["scope"] and time.monotonic() < until:
            time.sleep(0.4)  # the keys are gathered while no call is made
        replies = [call(*ask) for ask in asks]
    finally:
        stuck.cancel()
        proc.kill()
        proc.communicate()
    assert "kind \U0001f600 (text, 1 value): 3 notes" in replies[4]["scope"]["properties"]
    assert replies[3]["scope"]["prop_values"][0]["values"] == [["\U0001f600 party", 3]] and replies[2]["total"] == 3
    assert key(replies[5]["properties"], "\ufffd")["values"] == [["\ufffd", 1]] and replies[5]["properties"]["unreadable"] == 1
    assert replies[1]["files"][0]["value"] == "2026-01-02"


def test_a_search_with_no_words_is_answered_as_before(vault):
    vault(many("type: Task"))
    before = [core.silica_search(""), core.silica_search("invoice", folder="none")]
    assert told()
    after = [core.silica_search(""), core.silica_search("invoice", folder="none")]
    after[0].get("scope", {}).pop("properties", None)
    assert after == before
