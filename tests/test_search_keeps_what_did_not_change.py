# SPDX-License-Identifier: AGPL-3.0-only
"""A search keeps the stamps it read and the documents it counted while the
index is the same one; every reply is the one a new process gives."""
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import orjson
import pytest

import silica_core.core as core
from silica_core.config import CONFIG
from silica_core.engine import Engine, EngineSettings
from silica_core.kernel.recall import lexical, paths


@pytest.fixture
def root(tmp_path, monkeypatch):
    folder = tmp_path / "root"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "door.py").write_text("def open_door(key):\n    return key\n\n\ndef shut_door():\n    return None\n", encoding="utf-8")
    (folder / "src" / "one.py").write_text("def window():\n    return 1\n", encoding="utf-8")
    (folder / "notes.md").write_text("---\nstatus: open\n---\n# Doors\n\nHow a door opens with a key.\n", encoding="utf-8")
    (folder / "plan.md").write_text("# Plan\n\nPaint the door.\n", encoding="utf-8")
    monkeypatch.setattr(CONFIG, "vault_path", str(folder))
    monkeypatch.setattr(CONFIG, "index_code", True)
    core.build_index()
    return folder


FORMS = [{}, {"folder": "src"}, {"folder": "src/door.py"}, {"folder": "notes.md"}, {"exclude": ["notes.md"]}, {"k": 1}, {"queries": ["window"]},
         {"prop": ["status: open"]}, {"prop": ["status: shut"]}]


def replies() -> list[str]:
    return [json.dumps(core.search("door key", **form), sort_keys=True) for form in FORMS]


def as_a_new_process_says(monkeypatch) -> list[str]:
    with monkeypatch.context() as new:
        new.setattr(core, "_KEPT_STAMPS", None)
        new.setattr(core, "_KEPT_DOCUMENTS", None)
        new.setattr(lexical, "_STORE_CACHE", {})
        core._section_cache.clear()
        return replies()


def test_a_search_reads_the_stamps_once_while_they_are_the_same(root, monkeypatch):
    """2.7 MB read three times were 18 ms of a search's 161 in laravel-framework (2026-12-22)."""
    core.search("door")
    read = []
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: read.append(self.name) or real(self))
    core.search("window")
    assert read.count("stamps.json") == 0
    (root / "plan.md").write_text("# Plan\n\nPaint the gate, not the door.\n", encoding="utf-8")
    assert core.search("gate")["hits"][0]["path"] == "plan.md" and read.count("stamps.json") > 0


def test_the_documents_are_counted_once_while_the_index_is_the_same(root, monkeypatch):
    """From 39,000 units it took 15 ms of every search."""
    core.search("door")
    counted = []
    real = lexical.LexicalStore.paths
    monkeypatch.setattr(lexical.LexicalStore, "paths", lambda self: counted.append(1) or real(self))
    assert core.search("window")["scope"]["docs"] == 4 and counted == []


@pytest.mark.parametrize("change", [
    lambda r: (r / "new.py").write_text("def door_bell():\n    return 'key'\n", encoding="utf-8"),
    lambda r: (r / "src" / "one.py").unlink(),
    lambda r: (r / "src" / "one.py").rename(r / "src" / "two.py"),
    lambda r: (r / "src" / "one.py").rename(r / "one.md"),
    lambda r: (r / "src" / "door.py").write_text("def gate(key):\n    return key\n", encoding="utf-8"),
    lambda r: (r / "src" / "one.py").write_text("", encoding="utf-8"),  # no unit is left of it
])
@pytest.mark.parametrize("by_another", [False, True])
def test_a_change_is_seen_whoever_indexes_it(root, monkeypatch, change, by_another):
    before = replies()
    change(root)
    if by_another:
        subprocess.run([sys.executable, "-c", "import sys; from silica_core import cli; sys.exit(cli.main())", "--vault", str(root), "index"], check=True,
                       env={**os.environ, "SILICA_HOME": str(paths._SILICA_HOME), "SILICA_INDEX_CODE": "1"}, stdout=subprocess.DEVNULL)
    after = replies()
    assert after != before and after == as_a_new_process_says(monkeypatch)


def test_stamps_of_the_same_size_written_since_are_read(root):
    core.search("door")
    path = core._meta_path()
    before = path.stat()
    stamps = orjson.loads(path.read_bytes())
    stamps["sources"] = {}
    raw = path.read_bytes().replace(b'"plan.md":', b'"gone.md":')
    paths.atomic_write_bytes(path, raw)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size and core.index_state()["state"] == "stale"


def test_a_build_stopped_halfway_leaves_no_trace_in_a_search(root, monkeypatch):
    before = replies()
    (root / "new.md").write_text("# New\n\nA door with a key.\n", encoding="utf-8")
    with monkeypatch.context() as stopped:
        stopped.setattr(core, "_flush", lambda *_a: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            core.build_index()
    assert core.index_state()["state"] == "stale", "what it had stamped was saved nowhere"
    after = replies()
    assert after != before and after == as_a_new_process_says(monkeypatch)


@pytest.mark.parametrize("damage", [
    lambda p: p.unlink(),
    lambda p: p.write_bytes(p.read_bytes()[:40]),
    lambda p: p.write_bytes(orjson.dumps({**orjson.loads(p.read_bytes()), "tokenizer": "another"})),
    lambda p: p.write_bytes(orjson.dumps({**orjson.loads(p.read_bytes()), "code_rules": -1})),
])
def test_stamps_lost_or_of_other_rules_between_two_searches_are_made_again(root, monkeypatch, damage):
    before = replies()
    damage(core._meta_path())
    assert core.index_state()["state"] != "ready"
    after = replies()
    built_at = [json.loads(r)["index"].pop("built_at") for r in after]
    assert built_at and [{**json.loads(r), "index": 0} for r in after] == [{**json.loads(r), "index": 0} for r in before]
    assert after == as_a_new_process_says(monkeypatch)


def test_two_roots_in_turn_and_an_engine_without_code_each_have_their_own(root, tmp_path, monkeypatch):
    other = tmp_path / "other"
    other.mkdir()
    (other / "a.md").write_text("# Door\n\nThe only door, no key.\n", encoding="utf-8")
    here = replies()
    settings = EngineSettings.from_env()
    for _ in range(2):
        monkeypatch.setattr(CONFIG, "vault_path", str(other))
        assert core.search("door")["scope"]["docs"] == 1
        monkeypatch.setattr(CONFIG, "vault_path", str(root))
        assert replies() == here
    with_code = Engine(root, settings).search("door key", within=["src", "notes.md"])
    assert with_code["scope"] == {"within": 2, "docs": 3, "unconverted": 0, "failed": 0} and replies() == here


def test_searches_while_the_index_is_built_answer_from_one_index_or_the_next(root):
    wrong, stop = [], threading.Event()

    def ask():
        while not stop.is_set():
            r = core.search("door key")
            if "error" in r or not 4 <= r["scope"]["docs"] <= 24 or not r["hits"]:
                wrong.append(r)
    askers = [threading.Thread(target=ask) for _ in range(2)]
    [t.start() for t in askers]
    for i in range(20):
        (root / f"n{i}.md").write_text(f"# N{i}\n\nA door {i}.\n", encoding="utf-8")
        core.build_index()
    stop.set()
    [t.join() for t in askers]
    assert not wrong and core.search("door")["scope"]["docs"] == 24


def rewritten(path: Path) -> None:
    """The stamps as another process would leave them: `plan.md` is a new file to the index."""
    paths.atomic_write_bytes(path, path.read_bytes().replace(b'"plan.md":', b'"gone.md":'))


@pytest.mark.parametrize("lands", ["before the reading", "after the reading"])
def test_a_write_between_the_look_and_the_reading_is_seen_at_the_next_search(root, monkeypatch, lands):
    path, real, landed = core._meta_path(), core._load_meta, []

    def slow() -> dict:
        if lands == "before the reading":
            rewritten(path)
        meta = real()
        if lands == "after the reading":
            rewritten(path)
        landed.append(1)
        return meta
    os.utime(path)  # another file to whoever keeps it: it is read now, slowly
    with monkeypatch.context() as during:
        during.setattr(core, "_load_meta", slow)
        core.index_state()
    assert landed == [1] and core.index_state()["state"] == "stale"


def test_what_a_caller_does_to_the_inventory_or_a_build_to_its_stamps_reaches_no_search(root):
    before = replies()
    engine = Engine(root, EngineSettings.from_env())
    given = engine.index_inventory()
    given["stamps"].clear()
    given["no_text"]["src/door.py"] = {"mtime": 0.0, "reason": "said by the caller"}
    assert replies() == before and len(engine.index_inventory()["stamps"]) == 4


def test_an_index_made_again_or_put_back_from_a_copy_is_read(root, tmp_path, monkeypatch):
    before = replies()
    folder, copy = paths.index_dir(), tmp_path / "copy"
    shutil.copytree(folder, copy)
    (root / "new.md").write_text("# New\n\nA door with a key.\n", encoding="utf-8")
    after = replies()
    assert after != before
    shutil.rmtree(folder)
    again = replies()
    assert [{**json.loads(r), "index": 0} for r in again] == [{**json.loads(r), "index": 0} for r in after]
    (root / "new.md").unlink()
    core.build_index()
    shutil.rmtree(folder)
    shutil.copytree(copy, folder)  # with its older dates
    assert replies() == before


def test_stamps_that_could_not_be_written_reach_no_search(root, monkeypatch):
    replies()
    (root / "new.md").write_text("# New\n\nA door with a key.\n", encoding="utf-8")
    real = paths.atomic_write_bytes

    def full(path, data, **how):
        if Path(path).name == "stamps.json":
            raise OSError(28, "No space left on device")
        return real(path, data, **how)
    with monkeypatch.context() as disk:
        disk.setattr(paths, "atomic_write_bytes", full)
        with pytest.raises(OSError):
            core.build_index()
        assert core.index_state()["pending"] == 1, "the new note is still to be indexed"
    assert replies() == as_a_new_process_says(monkeypatch)


def test_what_is_kept_is_one_roots_however_many_are_searched(tmp_path, monkeypatch):
    for i in range(8):
        folder = tmp_path / f"r{i}"
        folder.mkdir()
        (folder / f"a{i}.md").write_text("# Door\n\nA door.\n", encoding="utf-8")
        monkeypatch.setattr(CONFIG, "vault_path", str(folder))
        assert core.search("door")["scope"]["docs"] == 1
        assert list(core._KEPT_STAMPS[1]["stamps"]) == [f"a{i}.md"] and core._KEPT_DOCUMENTS[2] == {f"a{i}.md"}


def test_a_reading_that_failed_once_is_not_what_is_kept(root, monkeypatch):
    """Too many open files for a moment: the index reads as never built, and must not go on so."""
    os.utime(core._meta_path())  # another file to whoever keeps it: it is read now
    real = Path.read_bytes

    def refused(self):
        if self.name == "stamps.json":
            raise OSError(24, "Too many open files")
        return real(self)
    with monkeypatch.context() as crowded:
        crowded.setattr(Path, "read_bytes", refused)
        assert core.index_state()["state"] == "cold"
    assert core.index_state()["state"] == "ready"
