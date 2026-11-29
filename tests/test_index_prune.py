"""`silica-core index --prune`: which index folders go, which stay and why.
Every folder lives under the per-test index home conftest binds."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import orjson
import pytest


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    import silica_core.core as core
    from silica_core.kernel.recall import paths
    # Every tmp_path is under /tmp, which the rule treats as temp, and the
    # real mount bases are this machine's: stand-ins keep every case
    # reachable from a test and the same on any machine.
    temp = tmp_path / "systemp"
    temp.mkdir()
    monkeypatch.setattr(core, "_TEMP_ROOTS", (str(temp),))
    monkeypatch.setattr(core, "_MOUNT_BASES", (str(tmp_path / "mnt"), str(tmp_path / "run-media")))
    monkeypatch.setattr(core, "_USER_MOUNT_BASES", (str(tmp_path / "run-media"),))
    # Where most gone roots sit: a folder that is there and not empty, as a
    # deleted vault's parent is.
    (tmp_path / "vaults" / "still-here").mkdir(parents=True)
    h = paths.index_dir_for("")
    h.mkdir(parents=True, exist_ok=True)
    return h


def _folder(home: Path, root: Path | str | None, *, name: str = "", marker: str = "root.json",
            days: float = 0.0, body: bytes | None = None) -> Path:
    from silica_core.kernel.recall import paths
    d = home / (name or paths.vault_digest(str(root)))
    d.mkdir()
    (d / "lexical.json").write_bytes(b"x" * 100)
    if body is not None:
        (d / marker).write_bytes(body)
    elif root is not None:
        (d / marker).write_bytes(orjson.dumps({"path": str(root)}))
    t = time.time() - days * 86400
    for p in d.iterdir():
        os.utime(p, (t, t))
    os.utime(d, (t, t))  # last: writing the files moved the folder's own mtime
    return d


def _names(rows: list[dict]) -> list[str]:
    return [r["name"] for r in rows]


def _snapshot(home: Path) -> list[tuple]:
    out = []
    for top, dirs, files in os.walk(home):
        for n in dirs + files:
            st = os.lstat(os.path.join(top, n))
            out.append((os.path.relpath(os.path.join(top, n), home), st.st_mtime_ns, st.st_size))
    return sorted(out)


def test_a_gone_root_is_listed_and_removed_with_yes(home, tmp_path):
    import silica_core.core as core
    d = _folder(home, tmp_path / "vaults" / "deleted", days=3)
    plan = core.prune_index()
    assert _names(plan["remove"]) == [d.name] and d.is_dir()
    row = plan["remove"][0]
    assert row["root"] == str(tmp_path / "vaults" / "deleted") and row["bytes"] > 0 and 2.9 < row["days"] < 3.1
    done = core.prune_index(remove=True)
    assert _names(done["removed"]) == [d.name] and not done["failed"] and not d.exists()


def test_a_root_still_there_is_kept(home, tmp_path):
    import silica_core.core as core
    (tmp_path / "live").mkdir()
    d = _folder(home, tmp_path / "live", days=90)
    plan = core.prune_index(remove=True)
    assert _names(plan["kept"]) == [d.name] and not plan["removed"] and d.is_dir()


def test_a_root_under_a_missing_subfolder_of_a_non_empty_ancestor_is_gone(home, tmp_path):
    import silica_core.core as core
    d = _folder(home, tmp_path / "vaults" / "bench" / "eg2" / "conv-26")
    assert _names(core.prune_index(remove=True)["removed"]) == [d.name] and not d.exists()


@pytest.mark.parametrize("root", ["run-media/kiycoh/Data", "run-media/kiycoh/Data/vault", "mnt/disk/vault"])
def test_a_root_on_a_disk_that_is_away_is_unreachable(home, tmp_path, root):
    import silica_core.core as core
    # The per-user folder and the base are there and not empty: the mount
    # base, not emptiness, is what keeps these.
    (tmp_path / "run-media" / "kiycoh" / "Other").mkdir(parents=True)
    (tmp_path / "mnt" / "usb").mkdir(parents=True)
    d = _folder(home, tmp_path / root, days=60)
    plan = core.prune_index(remove=True)
    assert _names(plan["unreachable"]) == [d.name] and not plan["removed"] and d.is_dir()


def test_a_root_whose_nearest_existing_ancestor_is_empty_is_unreachable(home, tmp_path):
    import silica_core.core as core
    (tmp_path / "static-mount").mkdir()  # a mount point left behind by its disk
    d = _folder(home, tmp_path / "static-mount" / "vault")
    assert _names(core.prune_index(remove=True)["unreachable"]) == [d.name] and d.is_dir()


def test_a_dangling_symlink_root_is_unreachable(home, tmp_path):
    import silica_core.core as core
    (tmp_path / "vaults" / "link").symlink_to(tmp_path / "away" / "vault", target_is_directory=True)
    d = _folder(home, tmp_path / "vaults" / "link")
    assert _names(core.prune_index(remove=True)["unreachable"]) == [d.name] and d.is_dir()


def test_a_dangling_link_on_the_way_to_the_root_is_unreachable(home, tmp_path):
    import silica_core.core as core
    (tmp_path / "vaults" / "disk").symlink_to(tmp_path / "away", target_is_directory=True)
    d = _folder(home, tmp_path / "vaults" / "disk" / "vault")
    assert _names(core.prune_index(remove=True)["unreachable"]) == [d.name] and d.is_dir()


def test_a_root_under_temp_is_gone_whatever_its_ancestors(home, tmp_path):
    import silica_core.core as core
    # systemp is empty: outside temp that alone would keep the folder
    d = _folder(home, tmp_path / "systemp" / "pytest-of-x" / "pytest-1" / "vault")
    plan = core.prune_index(remove=True)
    assert _names(plan["removed"]) == [d.name] and not d.exists()


def test_a_temp_root_is_matched_by_path_components_not_by_prefix(home, tmp_path):
    import silica_core.core as core
    (tmp_path / "systempfoo").mkdir()
    d = _folder(home, tmp_path / "systempfoo" / "x" / "vault")
    assert _names(core.prune_index()["unreachable"]) == [d.name]


def test_an_unmarked_folder_is_counted_and_left_alone_whatever_its_age(home):
    import silica_core.core as core
    old = _folder(home, None, name="a" * 12, days=400)
    young = _folder(home, None, name="b" * 12, days=2)
    plan = core.prune_index(remove=True)
    assert _names(plan["unmarked"]) == [old.name, young.name] and not plan["removed"]
    assert all(r["bytes"] > 0 for r in plan["unmarked"]) and old.is_dir() and young.is_dir()


def test_a_marker_naming_another_folders_root_makes_the_folder_unmarked(home, tmp_path):
    import silica_core.core as core
    (tmp_path / "live").mkdir()
    moved = _folder(home, tmp_path / "vaults" / "deleted", name="a" * 12)  # copied here with its marker
    live = _folder(home, tmp_path / "live", name="b" * 12)
    plan = core.prune_index(remove=True)
    assert _names(plan["unmarked"]) == [moved.name, live.name] and not plan["removed"] and moved.is_dir()


def test_vault_json_alone_counts_as_a_marker(home, tmp_path):
    import silica_core.core as core
    d = _folder(home, tmp_path / "vaults" / "deleted", marker="vault.json")
    assert _names(core.prune_index()["remove"]) == [d.name]


def test_root_json_wins_over_vault_json(home, tmp_path):
    import silica_core.core as core
    (tmp_path / "live").mkdir()
    d = _folder(home, tmp_path / "live")
    (d / "vault.json").write_bytes(orjson.dumps({"path": str(tmp_path / "vaults" / "gone")}))
    assert _names(core.prune_index()["kept"]) == [d.name]


@pytest.mark.parametrize("body", [b"{not json", b'{"path": 3}', b'["/x"]', b'{"path": "relative/vault"}'])
def test_a_damaged_marker_makes_the_folder_unmarked(home, body):
    import silica_core.core as core
    d = _folder(home, None, name="c" * 12, body=body, days=40)
    plan = core.prune_index(remove=True)
    assert _names(plan["unmarked"]) == [d.name] and d.is_dir()


def test_the_listing_deletes_nothing(home, tmp_path, monkeypatch, capsys):
    import silica_core.core as core
    from silica_core.cli import main
    monkeypatch.delenv("SILICA_VAULT", raising=False)  # _bind_root exports it; restored after
    (tmp_path / "here").mkdir()
    _folder(home, tmp_path / "vaults" / "deleted", days=5)
    _folder(home, None, name="d" * 12, days=50)
    (home / "lexical.json").write_bytes(b"legacy")
    before = _snapshot(home)
    assert main(["--vault", str(tmp_path / "here"), "index", "--prune"]) == 0
    assert main(["--vault", str(tmp_path / "here"), "index", "--prune", "--json"]) == 0
    core.prune_index()
    assert _snapshot(home) == before


def test_the_listing_prints_each_folder_it_would_remove(home, tmp_path, monkeypatch, capsys):
    from silica_core.cli import main
    monkeypatch.delenv("SILICA_VAULT", raising=False)
    (tmp_path / "here").mkdir()
    d = _folder(home, tmp_path / "vaults" / "deleted", days=5)
    (tmp_path / "run-media" / "kiycoh").mkdir(parents=True)
    u = _folder(home, tmp_path / "run-media" / "kiycoh" / "Data")
    assert main(["--vault", str(tmp_path / "here"), "index", "--prune"]) == 0
    out = capsys.readouterr().out
    line = next(ln for ln in out.splitlines() if d.name in ln)
    assert str(tmp_path / "vaults" / "deleted") in line and "5.0 days" in line
    assert u.name in out and "--yes" in out
    assert main(["--vault", str(tmp_path / "here"), "index", "--prune", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert _names(payload["remove"]) == [d.name] and _names(payload["unreachable"]) == [u.name]


def test_the_current_roots_folder_is_never_removed(home, tmp_path, monkeypatch, capsys):
    # Its root is there, so only a rule gone wrong could choose it: the
    # guard is what is left standing then.
    import silica_core.core as core
    from silica_core.cli import main
    monkeypatch.delenv("SILICA_VAULT", raising=False)
    monkeypatch.setattr(core, "_root_state", lambda root: "remove")
    here = tmp_path / "here"
    here.mkdir()
    own = _folder(home, here)
    other = _folder(home, tmp_path / "vaults" / "deleted")
    assert main(["--vault", str(here), "index", "--prune", "--yes", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert _names(payload["removed"]) == [other.name] and _names(payload["this_root"]) == [own.name]
    assert own.is_dir() and not other.exists()


def test_loose_files_and_other_names_are_untouched(home, tmp_path):
    import silica_core.core as core
    gone = tmp_path / "vaults" / "deleted"
    (home / "lexical.json").write_bytes(b"legacy")
    for name in ("locks", "extract", "ABCDEF012345", "0123456789abc", "0123456789a"):
        _folder(home, gone, name=name)
    before = _snapshot(home)
    plan = core.prune_index(remove=True)
    assert plan["other"] == 6 and not plan["removed"] and _snapshot(home) == before


def test_a_symlink_in_the_index_home_is_not_followed(home, tmp_path):
    import silica_core.core as core
    from silica_core.kernel.recall import paths
    gone = tmp_path / "vaults" / "deleted"
    outside = tmp_path / "outside"
    outside.mkdir()
    target = _folder(outside, gone)
    (home / paths.vault_digest(str(gone))).symlink_to(target, target_is_directory=True)
    plan = core.prune_index(remove=True)
    assert plan["other"] == 1 and not plan["removed"]
    assert (target / "root.json").is_file() and (home / target.name).is_symlink()


@pytest.mark.skipif(os.name != "posix", reason="flock is POSIX")
def test_a_folder_a_build_holds_a_lock_on_is_skipped(home, tmp_path):
    import silica_core.core as core
    from silica_core.kernel.recall import paths
    d = _folder(home, tmp_path / "vaults" / "deleted", days=5)
    with paths.index_lock(d / "build"):
        plan = core.prune_index(remove=True)
    assert _names(plan["busy"]) == [d.name] and not plan["removed"] and d.is_dir()
    assert _names(core.prune_index(remove=True)["removed"]) == [d.name]


def test_without_fcntl_a_folder_written_in_the_last_hour_is_skipped(home, tmp_path, monkeypatch):
    import silica_core.core as core
    from silica_core.kernel.recall import paths
    fresh = _folder(home, tmp_path / "vaults" / "fresh")
    old = _folder(home, tmp_path / "vaults" / "old", days=0.1)  # 2.4 hours
    monkeypatch.setattr(paths, "locks_held", lambda index: None)  # what Windows answers
    done = core.prune_index(remove=True)
    assert _names(done["busy"]) == [fresh.name] and _names(done["removed"]) == [old.name]
    assert fresh.is_dir() and not old.exists()


def test_a_lock_taken_after_the_listing_keeps_the_folder(home, tmp_path, monkeypatch):
    import silica_core.core as core
    from silica_core.kernel.recall import paths
    d = _folder(home, tmp_path / "vaults" / "deleted")
    probes = iter([False, True])  # free while the plan is made, held when its turn to go comes
    monkeypatch.setattr(paths, "locks_held", lambda index: next(probes))
    done = core.prune_index(remove=True)
    assert _names(done["failed"]) == [d.name] and not done["removed"] and d.is_dir()


def test_a_folder_that_fails_to_delete_is_a_line_and_the_run_goes_on(home, tmp_path, monkeypatch):
    import shutil

    import silica_core.core as core
    a = _folder(home, tmp_path / "vaults" / "a")
    b = _folder(home, tmp_path / "vaults" / "b")
    real = shutil.rmtree

    def rmtree(path, *args, **kw):
        if Path(path).name == a.name:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kw)
    monkeypatch.setattr(core.shutil, "rmtree", rmtree)
    done = core.prune_index(remove=True)
    assert _names(done["failed"]) == [a.name] and "Permission denied" in done["failed"][0]["error"]
    assert _names(done["removed"]) == [b.name] and a.is_dir() and not b.exists()


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads a 000 folder")
def test_a_size_that_cannot_be_read_is_unknown(home, tmp_path):
    import silica_core.core as core
    d = _folder(home, tmp_path / "vaults" / "deleted")
    (d / "sections").mkdir()
    (d / "sections").chmod(0)
    try:
        row = core.prune_index()["remove"][0]
    finally:
        (d / "sections").chmod(0o755)
    assert row["name"] == d.name and row["bytes"] is None


@pytest.mark.parametrize("argv", [["index", "--yes"], ["index", "--json"], ["index", "--prune", "--unmarked-days", "3"],
                                  ["index", "--prune", "--rebuild"], ["index", "--prune", "--embed"]])
def test_the_prune_options_go_with_prune_alone(home, tmp_path, monkeypatch, argv):
    import silica_core.core as core
    from silica_core.cli import main
    monkeypatch.delenv("SILICA_VAULT", raising=False)
    monkeypatch.setattr(core, "build_index", lambda **kw: pytest.fail("built an index"))
    (tmp_path / "here").mkdir()
    with pytest.raises(SystemExit) as e:
        main(["--vault", str(tmp_path / "here"), *argv])
    assert e.value.code == 2
