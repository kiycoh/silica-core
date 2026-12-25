# SPDX-License-Identifier: AGPL-3.0-only
"""A first index of many source files is cut in several processes, by the
command line and the server alone; the index is the one a single process makes."""
import concurrent.futures
import os
import signal
import subprocess
import sys
import time

import orjson
import pytest

import silica_core.core as core
from silica_core import cli
from silica_core.config import CONFIG
from silica_core.kernel.code.codeast import definitions
from silica_core.kernel.recall import paths

pytest.importorskip("tree_sitter_language_pack")
FILES = 70


@pytest.fixture
def folder(tmp_path, monkeypatch):
    root = tmp_path / "folder"
    (root / "deep").mkdir(parents=True)
    for i in range(FILES):
        (root / "deep" / f"part{i}.py").write_text(
            f"import os\n\nclass Part{i}:\n    def open_door_{i}(self, key):\n        return key * {i}\n\ndef shut_{i}():\n    return 'bye'\n",
            encoding="utf-8")
    (root / "notes.md").write_text("# Doors\n\nHow a door opens.\n", encoding="utf-8")
    (root / "deep" / "latin.py").write_bytes("def perch\xe9():\n    return 1\n".encode("latin-1"))
    monkeypatch.setattr(CONFIG, "vault_path", str(root))
    monkeypatch.setattr(CONFIG, "index_code", True)
    monkeypatch.setattr(core, "_FEWEST_FILES_FOR_PROCESSES", 10)
    return root


def built(monkeypatch, tmp_path, name: str, processes: int):
    """The reply, the store and the kept sections of a first index in a home of its own."""
    monkeypatch.setattr(paths, "_SILICA_HOME", tmp_path / name)
    monkeypatch.setattr(core, "cutting_processes", processes)
    core._section_cache.clear()
    reply = core.build_index()
    store = core.get_store(core._index_name())
    kept = {p.name: p.read_bytes() for p in (paths.index_dir() / "sections").iterdir()}
    return reply, [(p, list(d.items()), store._len[p]) for p, d in store._docs.items()], kept


def test_several_processes_make_the_index_one_makes(folder, tmp_path, monkeypatch):
    alone, store, kept = built(monkeypatch, tmp_path, "one", 1)
    cut_here = []
    real = core._cut
    monkeypatch.setattr(core, "_cut", lambda rel, *a: cut_here.append(rel) or real(rel, *a))
    reply, store_of_several, kept_of_several = built(monkeypatch, tmp_path, "several", 2)
    assert cut_here == [], "every source file was cut in another process"
    assert store_of_several == store and kept_of_several == kept and len(kept) == FILES + 1
    assert (reply["docs"], reply["changed"], reply["failed"]) == (alone["docs"], alone["changed"], {})


def no_process(*_a, **_k):
    raise AssertionError("a process was started")


def test_an_app_that_embeds_the_engine_starts_no_process(folder, monkeypatch):
    from silica_core.engine import Engine, EngineSettings
    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", no_process)
    assert core.cutting_processes == 1, "nothing but the command line raises it"
    core.build_index()
    monkeypatch.setattr(core, "cutting_processes", 4)  # an Engine used by a process that did
    settings = EngineSettings.from_env()
    assert Engine(folder, settings).build_index(rebuild=True)["docs"] == FILES + 2


def test_a_few_changed_files_are_cut_here(folder, monkeypatch):
    monkeypatch.setattr(core, "cutting_processes", 4)
    monkeypatch.setattr(core, "_FEWEST_FILES_FOR_PROCESSES", FILES + 2)
    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", no_process)
    assert core.build_index()["docs"] == FILES + 2


def test_a_language_with_no_parser_is_cut_here_as_before(folder, monkeypatch):
    """Else each process would ask the network for it, and the file be named or not by which of them had it."""
    monkeypatch.setattr(core, "cutting_processes", 4)
    monkeypatch.setattr(core, "missing_parser", lambda rel: "python" if rel.endswith(".py") else None)
    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", no_process)
    assert core.build_index()["docs"] == FILES + 2


def dies(_rels):
    os._exit(1)


def test_processes_that_die_or_cannot_start_leave_the_whole_index_all_the_same(folder, tmp_path, monkeypatch):
    _reply, store, kept = built(monkeypatch, tmp_path, "one", 1)
    with monkeypatch.context() as broken:
        broken.setattr(core, "_keep_sections_of", dies)
        reply, after, kept_after = built(monkeypatch, tmp_path, "dead", 2)
    assert after == store and kept_after == kept and reply["failed"] == {} and reply["index"]["state"] == "ready"

    def refused(*_a, **_k):
        raise PermissionError("no semaphores in this sandbox")
    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", refused)
    assert built(monkeypatch, tmp_path, "refused", 2)[1:] == (store, kept)


def test_only_the_process_of_the_command_line_cuts_in_several(folder, monkeypatch, capsys):
    monkeypatch.setattr(core, "cutting_processes", 1)
    seen = []
    monkeypatch.setattr(core, "build_index", lambda **_k: seen.append(core.cutting_processes) or {"docs": 0})
    cli.main(["--vault", str(folder), "index"])
    monkeypatch.setattr(sys, "argv", ["silica-core", "--vault", str(folder), "index"])
    cli.main()
    assert seen == [1, cli.CUTTING_PROCESSES] and cli.CUTTING_PROCESSES > 1


def processes_of(home) -> list[str]:
    found = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/environ", "rb") as environ:
                if f"SILICA_HOME={home}".encode() in environ.read().split(b"\0"):
                    found.append(pid)
        except OSError:
            continue
    return found


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="reads /proc")
def test_a_build_killed_halfway_leaves_no_process_and_the_next_one_ends_it(folder, tmp_path, monkeypatch):
    for i in range(FILES, 1500):
        (folder / "deep" / f"part{i}.py").write_text(f"def shut_{i}():\n    return {i}\n" * 20, encoding="utf-8")
    _reply, store, kept = built(monkeypatch, tmp_path, "one", 1)
    home = tmp_path / "killed"
    run = subprocess.Popen([sys.executable, "-c", "import sys; from silica_core import cli; sys.exit(cli.main())", "--vault", str(folder), "index"],
                           env={**os.environ, "SILICA_HOME": str(home), "SILICA_INDEX_CODE": "1"},
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    until = time.monotonic() + 30
    while time.monotonic() < until and sum(1 for _ in home.glob("index/*/sections/*")) < 40 and run.poll() is None:
        time.sleep(0.002)
    children = len(processes_of(home))
    run.send_signal(signal.SIGKILL)
    run.wait()
    assert children > 2 and not list(home.glob(f"index/*/{core._index_name()}*")), "killed while they cut, before the first save"
    until = time.monotonic() + 10
    while processes_of(home) and time.monotonic() < until:
        time.sleep(0.02)
    assert processes_of(home) == []
    assert built(monkeypatch, tmp_path, "killed", 2)[1:] == (store, kept)


def test_no_answer_of_a_parser_is_kept_from_the_check(folder, tmp_path, monkeypatch):
    """`doctor` reads which files had no parser from the index: the same with several processes."""
    definitions._UNAVAILABLE.clear()
    built(monkeypatch, tmp_path, "several", 2)
    assert orjson.loads(core._meta_path().read_bytes())["no_parser"] == {}
