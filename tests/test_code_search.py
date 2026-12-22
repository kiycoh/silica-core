# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""Source files in the index, one unit per symbol: the search ranks units
beside notes and cites the symbol and its lines; the read serves a symbol by
name; an edit invalidates the file's units; the switch off keeps code out."""
from __future__ import annotations

import os

import pytest

from silica_core.kernel.code.codeunits import units
from silica_core.kernel.recall.lexical import _tokens

SRC = '''"""The store."""
import os

LIMIT = 5

# what a profile holds
class UserStore:
    """Users on disk."""
    root = "/tmp"

    def get_user_profile(self, uid):
        """Fetch one profile by id."""
        return os.path.join(self.root, uid)

    def purge(self):
        pass

def unrelated():
    return LIMIT

registry.add(UserStore)
'''


def test_units_are_symbols_residue_and_windows():
    got = [(title, part.strip().splitlines()[0]) for _off, part, title in units("a.py", SRC)]
    assert got == [("", '"""The store."""'), ("LIMIT", "LIMIT = 5"),
                   ("UserStore", "# what a profile holds"),  # the comment above the class belongs to it
                   ("UserStore.get_user_profile", "def get_user_profile(self, uid):"),
                   ("UserStore.purge", "def purge(self):"), ("unrelated", "def unrelated():"),
                   ("", "registry.add(UserStore)")]
    long = "def f():\n" + "    x = 1\n" * 200
    parts = units("b.py", long)
    assert [t for _o, _p, t in parts] == ["f", "f", "f"] and parts[1][0] == len("def f():\n" + "    x = 1\n" * 79)
    assert [t for _o, _p, t in units("c.sql", "SELECT 1;\n" * 200)] == [""] * 3  # no parser: windows


def test_identifiers_are_indexed_whole_and_in_pieces():
    t = _tokens("getUserProfile best_window_spans HTTPServer fget")
    for term in ("getuserprofile", "get", "user", "profile", "best_window_spans", "best", "window", "spans",
                 "httpserver", "http", "server", "fget"):
        assert term in t, term


@pytest.fixture
def root(tmp_path, monkeypatch):
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "store.py").write_text(SRC, encoding="utf-8")
    (tmp_path / "pkg" / "big.json").write_text("[" + "1," * 300000 + "1]", encoding="utf-8")
    (tmp_path / "notes.md").write_text("# Profiles\n\nA user profile is fetched by id from the store.\n", encoding="utf-8")
    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(CONFIG, "index_code", True)
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    import silica_core.core as core
    core._section_cache.clear()
    return core


def test_search_cites_the_symbol_and_its_lines(root):
    r = root.search("getUserProfile")
    top = r["hits"][0]
    assert top["path"] == "pkg/store.py" and top["section"] == "UserStore.get_user_profile"
    assert top["span"] == [11, 13] and 11 <= top["line"] <= 13
    assert "get_user_profile" in top["window"]
    assert r["documents"][0]["path"] == "pkg/store.py" and r["documents"][0]["line"] == 11
    assert r["scope"]["docs"] == 2  # two files, whatever the number of units
    # the prose query reaches the method through its words, and the note beside it
    paths = {(h["path"], h["section"]) for h in root.search("fetch a user profile by id")["hits"]}
    assert ("pkg/store.py", "UserStore.get_user_profile") in paths and ("notes.md", "Profiles") in paths
    files = root.files()
    by = {f["path"]: f for f in files["files"]}
    assert by["pkg/store.py"]["status"] == "indexed" and by["pkg/big.json"]["status"] == "excluded"


def test_read_serves_a_symbol_by_name(root):
    r = root.read("pkg/store.py", section="UserStore.get_user_profile")
    assert (r["start"], r["end"]) == (11, 13) and r["text"].startswith("    def get_user_profile")
    assert {h["title"] for h in r["outline"]} >= {"UserStore", "UserStore.get_user_profile", "unrelated", "LIMIT"}


def test_an_edit_replaces_the_units(root, tmp_path):
    assert root.search("purge")["hits"][0]["section"] == "UserStore.purge"
    import os
    p = tmp_path / "pkg" / "store.py"
    p.write_text(SRC.replace("def purge(self):\n        pass\n", "def wipe(self):\n        pass\n"), encoding="utf-8")
    os.utime(p, (p.stat().st_atime, p.stat().st_mtime + 5))
    r = root.search("purge")
    assert r["hits"] == [] and r["terms_absent"] == ["purge"]
    assert root.search("wipe")["hits"][0]["section"] == "UserStore.wipe"
    from silica_core.kernel.recall.lexical import get_store
    assert all(not k.startswith("pkg/store.py#") or k in root._load_meta()["units"]["pkg/store.py"]
               for k in get_store(root.INDEX).paths())


def test_the_switch_off_keeps_code_out(root, monkeypatch):
    from silica_core.config import CONFIG
    monkeypatch.setattr(CONFIG, "index_code", False)
    r = root.search("getUserProfile")  # the note still answers through the words of the name
    assert {h["path"] for h in r["hits"]} == {"notes.md"} and r["scope"]["docs"] == 1


def test_a_txt_note_is_prose_without_the_code_lane(root, monkeypatch, tmp_path):
    from silica_core.config import CONFIG
    monkeypatch.setattr(CONFIG, "index_code", False)
    (tmp_path / "readme.txt").write_text("Leveled compaction merges sorted runs level by level.\n", encoding="utf-8")
    assert root.search("leveled compaction")["hits"][0]["path"] == "readme.txt"
    by = {f["path"]: f for f in root.files()["files"]}
    assert by["readme.txt"]["status"] == "indexed"


def test_a_txt_never_becomes_a_code_unit(root, tmp_path):
    (tmp_path / "readme.txt").write_text("Leveled compaction merges sorted runs level by level.\n", encoding="utf-8")
    assert root.search("leveled compaction")["hits"][0]["path"] == "readme.txt"
    from silica_core.kernel.recall.lexical import get_store
    assert "readme.txt" in get_store(root.INDEX).paths()  # one prose document, not `readme.txt#0` windows


def test_config_files_enter_only_with_the_code_lane(root, monkeypatch, tmp_path):
    from silica_core.config import CONFIG
    (tmp_path / "settings.yaml").write_text("compaction: leveled\nlevels: 7\n", encoding="utf-8")
    assert root.search("compaction leveled")["hits"][0]["path"] == "settings.yaml"
    monkeypatch.setattr(CONFIG, "index_code", False)
    assert root.search("compaction leveled")["hits"] == []
    by = {f["path"]: f for f in root.files()["files"]}
    assert by["settings.yaml"]["status"] == "excluded"


def test_the_whole_build_waits_for_another_builder(root):
    import threading
    done = threading.Event()
    with root._paths.index_lock(root._paths.index_dir() / "build"):  # another server mid-build
        t = threading.Thread(target=lambda: (root.build_index(), done.set()), daemon=True)
        t.start()
        assert not done.wait(0.5)
    assert done.wait(10)


def test_a_build_says_that_it_waits_and_gives_up_in_the_end(root, monkeypatch, caplog):
    """A builder that hangs holds the lock for as long as it lives: every build after it waited for ever and said nothing."""
    root.build_index()
    monkeypatch.setattr(root, "_LOCK_WAIT_S", 0.3)
    with root._paths.index_lock(root._paths.index_dir() / "build"):
        out = root.build_index()
    assert out["error"]["code"] == "index_busy" and out["busy"] and out["index"]["state"] == "ready"
    assert [r.levelname for r in caplog.records if "another process" in r.getMessage()] == ["WARNING"]
    assert "error" not in root.build_index()


def test_a_refresh_does_not_wait_for_another_builder(root, tmp_path):
    import threading
    root.build_index()
    (tmp_path / "later.md").write_text("# Later\n\na profile arrives later\n", encoding="utf-8")
    with root._paths.index_lock(root._paths.index_dir() / "build"):  # another server mid-build
        out: dict = {}
        s = threading.Thread(target=lambda: out.update(root.silica_search("profile")), daemon=True)
        s.start()
        s.join(3)
        assert not s.is_alive(), "the search waited on the other process's build"
        assert out["index"]["state"] == "stale" and out["index"]["pending"] == 1  # served as committed, and says so
        assert out["hits"] and all(h["path"] != "later.md" for h in out["hits"])


GO = "package a\n\nfunc Free() {\n}\n\nfunc Dispatch() {\n}\n"


def _as_an_older_version_left_it(root, monkeypatch, *, touch=()):
    """Build with the Go functions unnamed and no record of the code rules, as
    0.16 does; `touch` are the files alone that it reads again."""
    from silica_core.kernel.code import codeunits

    with monkeypatch.context() as older:
        older.setattr(codeunits, "definitions", lambda rel, text: [])
        root._section_cache.clear()
        if touch:  # it shares the folder: what it does not know, it writes back as it was
            before = root._load_meta().get("code_at", {})
            root.build_index()
            meta = root._load_meta()
            meta["code_at"] = before
        else:
            root.build_index()
            meta = root._load_meta()
            meta.pop("code_at", None), meta.pop("code_rules")
        root._meta_path().write_bytes(root.orjson.dumps(meta))
    import shutil
    shutil.rmtree(root._paths.index_dir() / "sections", ignore_errors=True)
    root._section_cache.clear()


def test_an_index_cut_by_older_code_rules_reads_its_code_again_and_nothing_else(root, monkeypatch, tmp_path):
    """The mtime of a Go file does not move when this version learns to name its
    functions: its units, and its vectors at the old offsets, are made again;
    the notes beside it are not."""
    from silica_core import embeddings

    (tmp_path / "pkg" / "route.go").write_text(GO, encoding="utf-8")
    _as_an_older_version_left_it(root, monkeypatch)
    forgotten: list[set[str]] = []
    monkeypatch.setattr(embeddings, "forget", lambda rels, offsets_of: forgotten.append(set(rels)))
    assert root.build_index()["changed"] == 2  # store.py and route.go; big.json is over the size, notes.md is no code
    assert forgotten == [{"pkg/store.py", "pkg/route.go"}]
    assert [h["section"] for h in root.search("dispatch")["hits"]] == ["Dispatch"]
    assert root.build_index()["changed"] == 0 and len(forgotten) == 1


def test_a_file_an_older_version_read_since_is_cut_again(root, monkeypatch, tmp_path):
    """The plugin and the app share one index folder at two versions."""
    go = tmp_path / "pkg" / "route.go"
    go.write_text(GO, encoding="utf-8")
    root.build_index()
    go.write_text(GO.replace("Free", "Release"), encoding="utf-8")
    os.utime(go, (1, 1_900_000_000))
    _as_an_older_version_left_it(root, monkeypatch, touch=[go])
    assert [h["section"] for h in root.search("dispatch")["hits"]] == ["Dispatch"]


def test_the_first_search_after_an_upgrade_finds_the_code(root, monkeypatch, tmp_path):
    """However many files wait: at the old offsets none of their functions is a hit."""
    monkeypatch.setattr(root, "STALE_BUDGET", 0)
    (tmp_path / "pkg" / "route.go").write_text(GO, encoding="utf-8")
    _as_an_older_version_left_it(root, monkeypatch)
    assert [h["section"] for h in root.search("dispatch")["hits"]] == ["Dispatch"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any folder")
def test_an_upgrade_keeps_the_code_of_a_folder_it_cannot_read(root, monkeypatch, tmp_path):
    shut = tmp_path / "shut"
    shut.mkdir()
    (shut / "route.go").write_text(GO, encoding="utf-8")
    _as_an_older_version_left_it(root, monkeypatch)
    shut.chmod(0)
    try:
        root.build_index()
        assert "shut/route.go" in root._load_meta()["stamps"]
    finally:
        shut.chmod(0o755)
    root.build_index()
    assert [h["section"] for h in root.search("dispatch")["hits"]] == ["Dispatch"]


def test_a_file_named_in_the_question_leaves_room_for_the_others(root, tmp_path):
    """Each of its thirty functions carries the file's name: alone they fill
    the pool, `per_doc` keeps two, and three places stayed empty."""
    (tmp_path / "sessions.py").write_text("".join(f"def step_{n}(value):\n    return value + {n}\n\n\n" for n in range(30)), encoding="utf-8")
    for n in range(6):
        (tmp_path / f"client_{n}.py").write_text(f"def connect_{n}(host):\n    # opens one of the sessions\n    return host\n", encoding="utf-8")
    root.build_index()
    hits = root.search("sessions", k=5)["hits"]
    assert len(hits) == 5 and [h["path"] for h in hits].count("sessions.py") == 2


def test_a_bracket_left_between_two_functions_takes_no_place(root, tmp_path):
    for n in range(12):
        (tmp_path / "billing").mkdir(exist_ok=True)
        (tmp_path / "billing" / f"part_{n}.ts").write_text(f"class Part{n} {{\n  add(row) {{\n    return row + {n}\n  }}\n}}\n", encoding="utf-8")
    root.build_index()
    assert len(root.search("billing", k=5)["hits"]) == 5


def test_a_code_file_is_found_by_the_words_of_its_path(root, tmp_path):
    """No line of the file says `billing` or `invoice`: its folder and its name
    do. The reply counts them as matched, since the hit's `path` holds them; a
    note's folder stays out of its words, as before."""
    (tmp_path / "billing").mkdir()
    (tmp_path / "billing" / "invoice_total.py").write_text("def add(rows):\n    return sum(rows)\n", encoding="utf-8")
    (tmp_path / "billing" / "minutes.md").write_text("# Meeting\n\nNothing was decided.\n", encoding="utf-8")
    root.build_index()
    reply = root.search("billing invoice")
    assert [(h["path"], h["section"], h["matched_terms"]) for h in reply["hits"]] == [
        ("billing/invoice_total.py", "add", ["billing", "invoice"])]
    assert reply["terms_absent"] == []


def test_the_words_of_a_path_are_no_part_of_the_text_served(root, tmp_path):
    """Nor do they make a hit of a scrap: the `)` left between two functions."""
    (tmp_path / "invoice.py").write_text("def add(rows):\n    return sum(rows)\n\n(1\n )\n\ndef sub(rows):\n    pass\n", encoding="utf-8")
    root.build_index()
    hits = root.search("invoice rows")["hits"]
    assert {h["section"] for h in hits} == {"add", "sub"}
    assert hits[0]["window"].strip() in ("def add(rows):\n    return sum(rows)", "def sub(rows):\n    pass")


def test_code_is_reordered_only_among_the_places_code_holds(root, tmp_path):
    """Else a definition the question names would push every note down: with
    notes and code in one folder a note was first for 0.34 of the questions
    it answers, against 0.81."""
    (tmp_path / "guide.md").write_text("# Guide\n\n## Retry policy\n\nretry policy backoff retryPolicy retry policy\n")
    (tmp_path / "calls.py").write_text("def go():\n    # retry policy backoff\n    retryPolicy(); retryPolicy(); retryPolicy()\n")
    (tmp_path / "policy.py").write_text("def retryPolicy():\n    wait = 1\n    total = 2\n    limit = 3\n    return wait, total, limit\n")
    root.build_index()
    paths = [h["path"] for h in root.search("retryPolicy backoff retry policy")["hits"]]
    assert paths[0] == "guide.md"
    assert paths.index("policy.py") < paths.index("calls.py")


def test_functions_do_not_crowd_a_note_out(root, tmp_path):
    """Each function is ranked beside whole notes, so forty that hold a word of
    the question took every candidate place, and the note was never read."""
    (tmp_path / "guide.md").write_text("# Guide\n\n" + "Other matters of the project, at length.\n\n" * 60
                                       + "## Custom retry\n\nHow a custom retry is set.\n", encoding="utf-8")
    (tmp_path / "retry").mkdir()
    for n in range(40):
        (tmp_path / "retry" / f"retry_{n}.py").write_text(f"def custom_retry_{n}(retry):\n    return retry\n", encoding="utf-8")
    root.build_index()
    assert "guide.md" in [h["path"] for h in root.search("Custom retry")["hits"]]


def test_a_note_keeps_its_place_though_a_file_has_its_two(root, tmp_path):
    """`a.py` holds the first three places and shows two of them, so the note
    was third; reordered, its third unit no longer stood before the note."""
    (tmp_path / "a.py").write_text("".join(f"def retry_{n}(retry):\n    return retry, retry, retry\n\n\n" for n in range(3)), encoding="utf-8")
    (tmp_path / "guide.md").write_text("# Retry\n\nA retry, and what the guide says of it at some length, in words of its own.\n", encoding="utf-8")
    (tmp_path / "c.py").write_text("def sendRequest(value):\n    first = value\n    second = first\n    return retry(second), first, value\n", encoding="utf-8")
    root.build_index()
    from silica_core.kernel.code import codeorder
    real = codeorder.ordered
    for question in ("retry", "retry sendRequest"):
        hits = [h["path"] for h in root.search(question, k=5)["hits"]]
        root._code_ordered = lambda scores, titles, questions: list(scores)
        try:
            as_ranked = [h["path"] for h in root.search(question, k=5)["hits"]]
        finally:
            root._code_ordered = real
        assert hits.index("guide.md") == as_ranked.index("guide.md"), (question, hits, as_ranked)


def test_a_k_below_one_does_not_open_the_whole_folder(root, tmp_path):
    (tmp_path / "many.py").write_text("".join(f"def retry_{n}(retry):\n    return retry\n\n\n" for n in range(60)), encoding="utf-8")
    root.build_index()
    assert len(root.search("retry", k=-1, per_doc=99)["hits"]) <= 20
