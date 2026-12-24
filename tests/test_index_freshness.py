# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""What a search does with an index that is behind, what a build leaves on
disk when it is interrupted, and what `.silicaignore` hides from the index."""
from __future__ import annotations

import errno
import json
import os
import sys
import types

import orjson
import pytest


@pytest.fixture
def root(tmp_path, monkeypatch):
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    for i in range(3):
        (tmp_path / f"n{i}.md").write_text(f"# Note {i}\n\ncompaction merges runs, note {i}\n", encoding="utf-8")
    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    import silica_core.core as core
    core._section_cache.clear()
    return core


def test_state_counts_pending_and_a_small_drift_is_refreshed_inline(root, tmp_path):
    assert root.build_index()["index"] == {"state": "ready", "docs": 3, "built_at": pytest.approx(root._load_meta()["built_at"]), "pending": 0}
    (tmp_path / "n3.md").write_text("# Note 3\n\ncompaction again\n", encoding="utf-8")
    (tmp_path / "n0.md").unlink()
    assert root.index_state()["pending"] == 2  # one new, one gone
    r = root.search("compaction")
    assert r["index"]["state"] == "ready" and r["index"]["docs"] == 3
    assert {h["path"] for h in r["hits"]} <= {"n1.md", "n2.md", "n3.md"}


def test_a_drift_past_the_budget_is_served_stale(root, tmp_path, monkeypatch):
    root.build_index()
    monkeypatch.setattr(root, "STALE_BUDGET", 1)
    for i in range(3, 6):
        (tmp_path / f"n{i}.md").write_text(f"# Note {i}\n\nzebra {i}\n", encoding="utf-8")
    r = root.search("zebra")
    assert r["index"]["state"] == "stale" and r["index"]["pending"] == 3
    assert r["terms_absent"] == ["zebra"] and r["index"]["docs"] == 3, "served from the index as it was"
    assert root.build_index()["changed"] == 3
    assert root.search("zebra")["index"] == {**root.search("zebra")["index"], "state": "ready", "pending": 0}


def test_an_interrupted_build_resumes_where_it_stopped(root, tmp_path, monkeypatch):
    monkeypatch.setattr(root, "_FLUSH_S", 0.0)  # flush after every document
    monkeypatch.setattr(root, "_FLUSH_SPACING", 0)
    real_read = root._read
    seen = []

    def read_then_die(full):
        seen.append(full.name)
        if len(seen) == 3:
            raise KeyboardInterrupt
        return real_read(full)

    monkeypatch.setattr(root, "_read", read_then_die)
    with pytest.raises(KeyboardInterrupt):
        root.build_index()
    meta = orjson.loads((tmp_path / ".idx" / "stamps.json").read_bytes())
    assert set(meta["stamps"]) == {"n0.md", "n1.md"} and meta["built_at"]
    assert root.index_state()["pending"] == 1
    monkeypatch.setattr(root, "_read", real_read)
    assert root.build_index()["changed"] == 1  # only the one it had not reached


def test_silicaignore_hides_files_by_name_and_by_path(root, tmp_path):
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / "daily.md").write_text("# daily\n\ncompaction template\n", encoding="utf-8")
    (tmp_path / "templates" / "keep.txt").write_text("x", encoding="utf-8")
    (tmp_path / "README.md").write_text("# readme\n\ncompaction readme\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "README.md").write_text("# docs readme\n\ncompaction nested\n", encoding="utf-8")
    (tmp_path / ".silicaignore").write_text("templates/*.md\n/README.md\n*.draft.md\n", encoding="utf-8")
    (tmp_path / "n1.draft.md").write_text("# draft\n\ncompaction draft\n", encoding="utf-8")
    root.build_index()
    hits = {h["path"] for h in root.search("compaction", k=10)["hits"]}
    assert "templates/daily.md" not in hits and "README.md" not in hits and "n1.draft.md" not in hits
    assert "docs/README.md" in hits, "an anchored pattern names the root file only"
    rows = {f["path"]: f for f in root.files(status="excluded")["files"]}
    assert rows["templates/daily.md"]["reason"] == "ignore rule"
    assert rows["README.md"]["reason"] == "ignore rule" and rows["n1.draft.md"]["reason"] == "ignore rule"
    assert "templates/keep.txt" not in rows, "a .txt is prose: the *.md rule does not name it"
    assert "templates/keep.txt" in {f["path"] for f in root.files(status="indexed")["files"]}


def test_a_build_names_its_root_beside_the_index(root, tmp_path):
    """The index dir is a digest of the root; root.json is the way back, which
    is what a cleanup of indexes whose folder is gone reads."""
    root.build_index()
    marker = tmp_path / ".idx" / "root.json"
    assert orjson.loads(marker.read_bytes()) == {"path": str(tmp_path.resolve())}
    assert not (tmp_path / ".idx" / "vault.json").exists(), "vault.json is silica-agent's: it would route to this folder"


def test_a_search_lists_the_files_without_a_path_object_for_each(root, tmp_path, monkeypatch):
    # Every search lists every file, to know what changed. Building a Path for
    # each was over half of that: 253 ms a search on 19,953 files (profiled
    # 2026-12-12). The stat stays, one a file.
    for i in range(3, 40):
        (tmp_path / f"n{i}.md").write_text(f"# Note {i}\n\nbody\n", encoding="utf-8")
    made, read = [], []
    real_path, real_stat = root.Path, os.stat
    monkeypatch.setattr(root, "Path", lambda *parts: made.append(parts) or real_path(*parts))
    monkeypatch.setattr(os, "stat", lambda p, *a, **k: read.append(os.fspath(p)) or real_stat(p, *a, **k))
    live, _unextracted = root._inventory()
    monkeypatch.undo()
    assert len(live) == 40 and len(made) < 10
    assert all(read.count(str(tmp_path / rel)) == 1 for rel in live)


# ---------------------------------------------------------------------------
# a folder the walk cannot list is not a folder that was emptied
# ---------------------------------------------------------------------------

def _vectors(monkeypatch) -> list[str]:
    """An embedder that answers at once, and every text it was asked for."""
    from silica_core import embeddings
    from silica_core.config import CONFIG
    asked: list[str] = []
    monkeypatch.setattr(CONFIG, "embedding_model", "model2vec/fake")
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: asked.extend(texts) or [[1.0, 0.0] for _ in texts])
    return asked


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads a 000 folder")
@pytest.mark.parametrize("mode, said", [(0o000, "shut/"), (0o444, "shut/s0.md")])
def test_a_folder_that_cannot_be_read_keeps_what_the_index_holds_of_it(root, tmp_path, monkeypatch, mode, said):
    """It read as emptied: one search dropped its documents and their vectors, and the index said `ready`."""
    asked = _vectors(monkeypatch)
    (tmp_path / "shut").mkdir()
    for i in range(2):
        (tmp_path / "shut" / f"s{i}.md").write_text(f"# Shut {i}\n\nzebra {i}\n", encoding="utf-8")
    (tmp_path / "shut" / "scan.pdf").write_bytes(b"%PDF-1.4 no text in it")
    root.build_index(embed=True)
    assert list(root._load_meta()["no_text"]) == ["shut/scan.pdf"]
    (tmp_path / "n3.md").write_text("# Note 3\n\ncompaction again\n", encoding="utf-8")  # so the search refreshes
    (tmp_path / "shut").chmod(mode)
    try:
        assert root.search("compaction")["index"]["docs"] == 6
        out = root.build_index(embed=True)
        rows = root.files(status="failed")["files"]
        scoped = root._run_files(status="failed", within=["n0.md"])["files"]
        missed, named = root.search("zebra"), root.unreadable("shut")
        hidden = root.unreadable(within=["n0.md"])
    finally:
        (tmp_path / "shut").chmod(0o755)
    assert out["docs"] == 6 and "Permission denied" in out["unlisted"][said]
    assert [row["path"] for row in rows][:1] == [said] and "Permission denied" in rows[0]["reason"]
    assert scoped == [], "an allow-list does not name what is outside it"
    assert list(root._load_meta()["no_text"]) == ["shut/scan.pdf"]
    assert not [h for h in missed["hits"] if h["matched_terms"]] and missed["scope"]["failed"] == 3, "a miss that says why"
    assert [(row["path"], row["status"]) for row in named["files"]] == [
        ("shut/s0.md", "failed"), ("shut/s1.md", "failed"), ("shut/scan.pdf", "failed")]
    assert "Permission denied" in named["files"][0]["reason"] and hidden["files"] == []
    asked.clear()
    assert "unlisted" not in root.build_index(embed=True) and asked == [], "nothing is read or embedded again"
    assert {h["path"] for h in root.search("zebra")["hits"] if h["matched_terms"]} == {"shut/s0.md", "shut/s1.md"}


@pytest.mark.parametrize("number, docs", [(errno.EIO, 4), (errno.ENOENT, 3)])
def test_a_folder_deleted_during_the_walk_is_gone_and_one_that_fails_is_not(root, tmp_path, monkeypatch, number, docs):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "s.md").write_text("# Sub\n\nzebra\n", encoding="utf-8")
    root.build_index()
    real = os.scandir

    def scandir(path="."):
        if os.path.basename(os.fspath(path)) == "sub":
            raise OSError(number, os.strerror(number), os.fspath(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    assert root.build_index()["docs"] == docs


def test_a_root_that_is_away_keeps_its_index(root, tmp_path, monkeypatch):
    """A disk that is not mounted: `index --prune` already leaves its index alone, and a build emptied it."""
    from silica_core.config import CONFIG
    vault = tmp_path / "disk" / "vault"
    vault.mkdir(parents=True)
    (vault / "a.md").write_text("# A\n\nzebra\n", encoding="utf-8")
    monkeypatch.setattr(CONFIG, "vault_path", str(vault))
    assert root.build_index()["docs"] == 1
    vault.rename(tmp_path / "disk" / "away")
    out = root.build_index()
    assert out["docs"] == 1 and list(out["unlisted"]) == ["./"]
    (tmp_path / "disk" / "away").rename(vault)
    assert root.build_index()["changed"] == 0


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads a 000 folder")
def test_a_rebuild_is_refused_when_it_could_not_read_again_what_it_drops(root, tmp_path):
    (tmp_path / "shut").mkdir()
    (tmp_path / "shut").chmod(0)
    try:
        assert root.build_index(rebuild=True)["docs"] == 3, "a folder the index holds nothing of (a lost+found) stops no rebuild"
        (tmp_path / "shut").chmod(0o755)
        (tmp_path / "shut" / "s.md").write_text("# Shut\n\nzebra\n", encoding="utf-8")
        root.build_index()
        (tmp_path / "shut").chmod(0)
        out = root.build_index(rebuild=True)
    finally:
        (tmp_path / "shut").chmod(0o755)
    assert out["error"]["code"] == "unlisted" and "shut/" in out["error"]["hint"]
    assert root.index_state() == {**root.index_state(), "state": "ready", "docs": 4}, "nothing was dropped"


# ---------------------------------------------------------------------------
# what the saves of a build cost
# ---------------------------------------------------------------------------

def test_the_saves_take_a_small_share_of_a_build_however_big_the_index(root, tmp_path, monkeypatch):
    """A save writes the whole store. Every 5 s whatever it cost, a save of 2 s was two fifths of the build."""
    for i in range(400):
        (tmp_path / f"m{i}.md").write_text(f"# M {i}\n\nbody\n", encoding="utf-8")
    clock, saving = [0.0], []
    monkeypatch.setattr(root, "time", types.SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    real_read, real_flush = root._read, root._flush

    def read(full):
        clock[0] += 1.0
        return real_read(full)

    def flush(*args):
        clock[0] += 2.0
        saving.append(2.0)
        real_flush(*args)

    monkeypatch.setattr(root, "_read", read)
    monkeypatch.setattr(root, "_flush", flush)
    root.build_index()
    assert len(saving) > 3, "it still saves on its way"
    assert sum(saving) / clock[0] < 0.04


def test_a_build_that_finds_nothing_changed_does_not_write_the_store_again(root, tmp_path):
    root.build_index()
    store = tmp_path / ".idx" / f"{root._index_name()}.json"
    before = store.stat().st_ino, store.stat().st_mtime_ns
    root.build_index()
    assert (store.stat().st_ino, store.stat().st_mtime_ns) == before


def test_an_interrupted_build_of_code_resumes_where_it_stopped(root, tmp_path, monkeypatch):
    """The save sat after a `continue` every code file took, so a folder of code saved once, at its end."""
    from silica_core.config import CONFIG
    monkeypatch.setattr(CONFIG, "index_code", True)
    for i in range(3):
        (tmp_path / f"z{i}.py").write_text(f"def zebra_{i}():\n    return {i}\n", encoding="utf-8")
    monkeypatch.setattr(root, "_FLUSH_S", 0.0)
    monkeypatch.setattr(root, "_FLUSH_SPACING", 0)
    real = root._sections_of

    def die_at_the_last(key):
        if key == "z2.py":
            raise KeyboardInterrupt
        return real(key)

    monkeypatch.setattr(root, "_sections_of", die_at_the_last)
    with pytest.raises(KeyboardInterrupt):
        root.build_index()
    assert {"z0.py", "z1.py"} <= set(orjson.loads((tmp_path / ".idx" / "stamps.json").read_bytes())["stamps"])


@pytest.mark.skipif(os.name == "nt" or sys.platform == "darwin", reason="the system refuses such a name itself")
def test_a_name_that_is_not_text_is_left_out_and_said(root, tmp_path):
    """The bytes of another encoding, as an old zip leaves them: the build stopped at the first such
    file, whose name no index can hold, and the folder was never searched."""
    from silica_core.driver.fs_backend import ObsidianFSBackend
    from silica_core.kernel.recall.paths import first_source_file

    here = os.fsencode(tmp_path)
    for folder in (b"/d\xe9j\xe0", b"/.hid\xe9"):
        os.mkdir(here + folder)
    for name in (b"/caf\xe9.md", b"/caf\xe8.md", b"/caf\xe9.pdf", b"/a\xe9.py", b"/d\xe9j\xe0/in.md", b"/.hid\xe9/in.md"):
        with open(here + name, "wb") as f:
            f.write(b"# Text\n\ncompaction [[n0]]\n")

    out = root.build_index(rebuild=True)
    left_out = {r"caf\xe9.md", r"caf\xe8.md", r"caf\xe9.pdf", r"a\xe9.py", "d\\xe9j\\xe0/"}
    assert out["docs"] == 3 and set(out["unlisted"]) == left_out
    assert {h["path"] for h in root.search("compaction")["hits"]} == {"n0.md", "n1.md", "n2.md"}
    json.dumps(root.files(), ensure_ascii=False).encode()
    said = root.files(status="failed")["files"]
    assert {row["path"] for row in said} == left_out and "not valid UTF-8" in said[0]["reason"]
    assert root._run_files(within=["n0.md"])["counts"]["failed"] == 0, "an allow-list does not name what is outside it"
    assert first_source_file(tmp_path) is None
    assert ObsidianFSBackend(str(tmp_path)).backlinks("n0") == []
