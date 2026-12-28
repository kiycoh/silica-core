"""The library entry point: one Engine per process, its settings passed in,
an allow-list checked before any work (spec goals 1 to 7)."""
from __future__ import annotations

import contextlib
import inspect
import os
import sys
import threading
import time
from dataclasses import replace

import pytest

import silica_core.config as core_config
import silica_core.core as core
from silica_core import Engine, EngineBusy, EngineRetired, EngineSettings
from silica_core import engine as engine_mod
from silica_core.core import silica_search
from silica_core.kernel.recall import paths

_WRITTEN = ("vault_path", "embedding_model", "embedding_base_url", "embedding_api_key",
            "embedding_doc_prefix", "embedding_query_prefix", "rerank_base_url", "rerank_model",
            "rerank_pool", "index_code")


@pytest.fixture(autouse=True)
def _restore_engine_state(monkeypatch):
    """An Engine writes core's globals on every call; monkeypatch puts each
    back, so no embedder or reader set here reaches another test."""
    for name in _WRITTEN:
        monkeypatch.setattr(core_config.CONFIG, name, getattr(core_config.CONFIG, name))
    for name in ("INDEX", "STALE_BUDGET", "_PDF_READER"):
        monkeypatch.setattr(core, name, getattr(core, name))
    monkeypatch.setattr(engine_mod, "_LIVE", None)
    monkeypatch.setattr(engine_mod, "_BUILDS", [])
    core._section_cache.clear()
    yield
    core._section_cache.clear()


@pytest.fixture
def tmp_root(tmp_path):
    root = tmp_path / "root"
    (root / "a").mkdir(parents=True)
    (root / "a" / "one.md").write_text("# One\n\nmemtable compaction leveled\n", encoding="utf-8")
    (root / "b.md").write_text("# B\n\nmemtable flush\n", encoding="utf-8")
    return root


@pytest.fixture
def other_root(tmp_path):
    root = tmp_path / "other"
    root.mkdir()
    (root / "c.md").write_text("tiered compaction\n", encoding="utf-8")
    return root


@pytest.fixture
def slow_build(monkeypatch):
    """`build_index` running in a thread, held inside the build until the
    block ends: the window in which an embedder change must be refused."""
    @contextlib.contextmanager
    def running(eng):
        started, release = threading.Event(), threading.Event()

        seen: dict = {}

        def held(*_args, **_kwargs):
            started.set()
            release.wait(10)
            # what the build's own thread cuts with once the block has run
            seen.update(index_code=core._is_code("x.py"), root=core._root())
            return {}

        monkeypatch.setattr(core, "_build_index", held)
        thread = threading.Thread(target=eng.build_index)
        thread.start()
        assert started.wait(10)
        try:
            yield seen
        finally:
            release.set()
            thread.join(10)
    return running


class _Reader:
    def __init__(self, name):
        self.name = name

    def __call__(self, full):
        return [f"{self.name} text"]


def test_a_new_engine_retires_the_old_one(tmp_root, other_root):
    old = Engine(tmp_root); new = Engine(other_root)
    with pytest.raises(EngineRetired):
        old.search("x")
    assert new.root == other_root.resolve() and old.retired


def test_every_method_of_a_retired_engine_raises(tmp_root, other_root):
    old = Engine(tmp_root)
    Engine(other_root)
    for call in (lambda: old.read("b.md"), lambda: old.files(), lambda: old.walk(), lambda: old.unreadable(),
                 lambda: old.version_of("b.md"), lambda: old.document_text("b.md"), lambda: old.build_index(),
                 lambda: old.index_inventory(), lambda: old.index_stamp(), lambda: old.configure(index_code=True)):
        with pytest.raises(EngineRetired):
            call()


def test_configure_reaches_the_embedder(tmp_root):
    eng = Engine(tmp_root, EngineSettings.from_env())
    eng.configure(embedding_model="model2vec/x")
    eng.search("x")
    assert core_config.CONFIG.embedding_model == "model2vec/x"


def test_every_call_writes_the_engines_state_back(tmp_root):
    settings = EngineSettings.from_env()
    eng = Engine(tmp_root, settings, index="retrieval")
    eng.configure(stale_budget=7, index_code=True)
    core_config.CONFIG.vault_path, core.INDEX, core.STALE_BUDGET = "/elsewhere", "lexical", 50
    eng.files()
    assert (core_config.CONFIG.vault_path, core.INDEX, core.STALE_BUDGET, core_config.CONFIG.index_code) \
        == (str(tmp_root.resolve()), "retrieval", 7, True)


def test_an_embedder_change_during_a_build_is_refused(tmp_root, slow_build):
    eng = Engine(tmp_root)
    with slow_build(eng):                         # build_index running in a thread
        with pytest.raises(EngineBusy):
            eng.configure(embedding_model="other")
        Engine(tmp_root, eng.settings)            # same embedder: allowed


def test_a_new_engine_with_another_embedder_during_a_build_is_refused(tmp_root, other_root, slow_build):
    eng = Engine(tmp_root)
    with slow_build(eng):
        with pytest.raises(EngineBusy):
            Engine(other_root, replace(eng.settings, embedding_model="other"))
        assert not eng.retired  # the refused Engine retired nothing
    Engine(other_root, replace(eng.settings, embedding_model="other"))  # the build is over: allowed


def test_a_change_of_index_or_reader_during_a_build_is_refused(tmp_root, slow_build):
    eng = Engine(tmp_root)  # the built-in reader, the lexical index
    with slow_build(eng):
        with pytest.raises(EngineBusy):
            Engine(tmp_root, eng.settings, index="retrieval")
        with pytest.raises(EngineBusy):
            Engine(tmp_root, eng.settings, pdf_reader=_Reader("two/1"))
        assert not eng.retired


def test_a_vault_switch_with_another_code_lane_leaves_the_running_build_its_own(tmp_root, other_root, slow_build):
    eng = Engine(tmp_root, replace(EngineSettings.from_env(), index_code=False))
    with slow_build(eng) as seen:
        Engine(other_root, replace(eng.settings, index_code=True))
        assert core._is_code("x.py")
    assert seen == {"index_code": False, "root": tmp_root.resolve()}


def test_a_copied_root_is_never_served_the_last_roots_sections(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    for root, text in ((first, "# X\n\nalpha apple\n"), (second, "# X\n\nbeta banana apple\n")):
        root.mkdir()
        (root / "x.md").write_text(text, encoding="utf-8")
        os.utime(root / "x.md", (1_700_000_000, 1_700_000_000))  # same path, same mtime: one cache key
    Engine(first).search("apple")
    hit = Engine(second).search("apple")["hits"][0]
    assert "banana" in hit["window"]


def test_a_call_still_on_the_last_root_cannot_seed_the_new_roots_sections(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    for root, text in ((first, "# X\n\nalpha apple\n"), (second, "# X\n\nbeta banana apple\n")):
        root.mkdir()
        (root / "x.md").write_text(text, encoding="utf-8")
        os.utime(root / "x.md", (1_700_000_000, 1_700_000_000))
    eng = Engine(second)  # the switch has cleared the cache
    with paths.pinned(str(first)):  # a retired Engine's call, pinned to its root, reads after it
        core._sections_of("x.md")
    assert "banana" in eng.search("apple")["hits"][0]["window"]


def test_a_retired_engines_call_in_flight_never_writes_the_new_roots_index(tmp_root, other_root, monkeypatch):
    old = Engine(tmp_root)
    real = core._inventory

    def switched_mid_call(*args, **kwargs):
        walked = real(*args, **kwargs)
        if engine_mod._LIVE is old:
            Engine(other_root)  # lands after the old root's walk, before its lazy refresh
        return walked

    monkeypatch.setattr(core, "_inventory", switched_mid_call)
    old.search("memtable")
    assert (paths.index_dir_for(str(tmp_root)) / "stamps.json").is_file()
    assert not (paths.index_dir_for(str(other_root)) / "stamps.json").exists()


def test_a_build_keeps_its_root_when_the_setting_moves(tmp_root, other_root):
    with paths.pinned(str(tmp_root)):
        core_config.CONFIG.vault_path = str(other_root)
        core.build_index()
    assert (paths.index_dir_for(str(tmp_root)) / "stamps.json").is_file()
    assert not (paths.index_dir_for(str(other_root)) / "stamps.json").exists()


def test_an_engine_build_stays_on_its_root_when_another_engine_moves_the_setting(tmp_root, other_root, monkeypatch):
    real = core.build_index

    def moved(**kwargs):
        core_config.CONFIG.vault_path = str(other_root)  # a new Engine's write, landing mid-call
        return real(**kwargs)

    monkeypatch.setattr(core, "build_index", moved)
    Engine(tmp_root).build_index()
    assert (paths.index_dir_for(str(tmp_root)) / "stamps.json").is_file()
    assert not (paths.index_dir_for(str(other_root)) / "stamps.json").exists()


def test_engine_search_without_within_is_the_tool_reply(tmp_root):
    assert Engine(tmp_root).search("memtable") == silica_search("memtable")


def test_a_bad_entry_fails_before_searching(tmp_root):
    with pytest.raises(ValueError):
        Engine(tmp_root).search("x", within=[""])


def test_a_bad_entry_or_a_bare_string_fails_before_any_work(tmp_root, monkeypatch):
    eng = Engine(tmp_root)
    monkeypatch.setattr(core, "_inventory", lambda *a, **k: pytest.fail("walked before validating"))
    monkeypatch.setattr(core, "_walk", lambda *a, **k: pytest.fail("walked before validating"))
    calls = (lambda w: eng.search("x", within=w), lambda w: eng.read("b.md", within=w),
             lambda w: eng.files(within=w), lambda w: eng.walk(within=w), lambda w: eng.unreadable(within=w),
             lambda w: eng.version_of("b.md", within=w), lambda w: eng.document_text("b.md", within=w))
    for call in calls:
        with pytest.raises(ValueError):
            call(["a", "/etc"])
        with pytest.raises(TypeError):
            call("a")  # read as a list, "ab" would admit the folders a and b


def test_within_scopes_every_read(tmp_root):
    eng = Engine(tmp_root)
    assert [r for r, _p in eng.walk(within=["a"])] == ["a/one.md"]
    assert eng.read("b.md", within=["a"])["error"]["code"] == "not_found"
    assert eng.version_of("b.md", within=["a"]) is None and eng.version_of("b.md") is not None
    with pytest.raises(FileNotFoundError):
        eng.document_text("b.md", within=["a"])
    assert eng.document_text("b.md").text.startswith("# B")
    assert [h["path"] for h in eng.search("memtable", within=["a"])["hits"]] == ["a/one.md"]
    assert eng.search("memtable", within=[])["hits"] == []


@pytest.fixture
def reranker(monkeypatch):
    """The documents each rerank call was sent, the endpoint standing in."""
    from silica_core import rerank
    sent: list[list[str]] = []

    def answer(url, body):
        sent.append(body["documents"])
        return {"results": [{"index": i, "relevance_score": float(i)} for i in range(len(body["documents"]))]}

    monkeypatch.setattr(rerank, "_post", answer)
    return sent


def test_an_engine_reranks_only_when_its_settings_name_a_reranker(tmp_root, reranker, monkeypatch):
    """Settings are passed in: one left by the environment must not send a
    host's text anywhere the host did not say."""
    bare = {name: getattr(EngineSettings.from_env(), name) for name in _WRITTEN
            if name.startswith("embedding_") or name == "index_code"}
    monkeypatch.setattr(core_config.CONFIG, "rerank_base_url", "http://127.0.0.1:9/v1")
    engine = Engine(tmp_root, EngineSettings(**bare))
    assert "rerank" not in engine.search("memtable") and reranker == []
    engine.configure(rerank_base_url="http://127.0.0.1:9/v1", rerank_pool=1)
    assert engine.search("memtable", k=1)["rerank"]["ran"] is True and len(reranker[0]) == 1
    assert Engine(tmp_root, EngineSettings.from_env()).settings.rerank_pool == 1


def test_the_reranker_is_sent_only_what_within_admits(tmp_root, reranker):
    engine = Engine(tmp_root, replace(EngineSettings.from_env(), rerank_base_url="http://127.0.0.1:9/v1"))
    assert engine.search("memtable", within=["b.md"])["rerank"]["ran"] is True
    assert [d.partition(" ")[0] for d in reranker[0]] == ["b"]


def test_a_searchs_inline_refresh_keeps_its_engines_index_name_through_a_switch(tmp_path, monkeypatch):
    first, second = tmp_path / "A", tmp_path / "B"
    for root in (first, second):
        root.mkdir()
    (first / "a.md").write_text("# A\n\nmemtable alpha\n", encoding="utf-8")
    (first / "b.md").write_text("# B\n\nother note here\n", encoding="utf-8")
    (second / "c.md").write_text("# C\n\nnothing\n", encoding="utf-8")
    old = Engine(first)
    old.build_index()
    (first / "a.md").write_text("# A\n\nmemtable zebracorn\n", encoding="utf-8")
    later = time.time() + 5
    os.utime(first / "a.md", (later, later))  # stale by one document: the search refreshes inline
    real = core._inventory

    def switched(*args, **kwargs):
        walked = real(*args, **kwargs)
        if engine_mod._LIVE is old:
            Engine(second, index="retrieval")  # lands after the walk, before the refresh
        return walked

    monkeypatch.setattr(core, "_inventory", switched)
    old.search("zebracorn")
    monkeypatch.setattr(core, "_inventory", real)
    assert not (paths.index_dir_for(str(first)) / "retrieval.json").exists()
    assert [h["path"] for h in Engine(first).search("zebracorn")["hits"]] == ["a.md"]


def test_two_threads_pinned_to_two_roots_each_get_their_own(tmp_path, monkeypatch):
    first, second = tmp_path / "A", tmp_path / "B"
    first.mkdir(); second.mkdir()
    monkeypatch.setattr(core, "_ROOT", None)
    paused, go, got = threading.Event(), threading.Event(), {}
    lines, start = inspect.getsourcelines(core._root)
    return_line = start + next(i for i, line in enumerate(lines) if line.strip().startswith("return"))

    def hold_at_return(frame, event, _arg):
        # stops the first thread inside `_root` after its slot is set, before its return line runs
        if frame.f_code is core._root.__code__:
            def local(frame, event, _arg):
                if event == "line" and frame.f_lineno == return_line:
                    paused.set()
                    go.wait(10)
                return local
            return local
        return None

    def first_thread():
        sys.settrace(hold_at_return)
        try:
            with paths.pinned(str(first)):
                got["first"] = core._root()
        finally:
            sys.settrace(None)

    thread = threading.Thread(target=first_thread)
    thread.start()
    assert paused.wait(10)
    with paths.pinned(str(second)):
        got["second"] = core._root()
    go.set()
    thread.join(10)
    assert got == {"first": first.resolve(), "second": second.resolve()}


def test_inventory_and_stamp(tmp_root):
    eng = Engine(tmp_root); eng.build_index()
    assert set(eng.index_inventory()) == {"stamps", "no_text", "live"} and eng.index_stamp()[0] > 0


def test_a_build_takes_the_callers_inventory_for_its_own_walk(tmp_root, monkeypatch):
    eng = Engine(tmp_root)
    live = eng.index_inventory()["live"]
    monkeypatch.setattr(core, "_inventory", lambda *a, **kw: pytest.fail("the build walked again"))
    assert eng.build_index(live={"b.md": live["b.md"]})["docs"] == 1
    assert eng.build_index(live=live)["changed"] == 1  # b.md is at its stamp: not read again
    assert eng.build_index(live={"a/one.md": live["a/one.md"]})["docs"] == 1
    with pytest.raises(ValueError, match="rebuild"):
        eng.build_index(rebuild=True, live=live)


def test_inventory_and_stamp_before_any_build(tmp_root):
    eng = Engine(tmp_root)
    assert eng.index_inventory()["no_text"] == {} and eng.index_stamp() == (0, 0)


def test_a_reader_change_drops_the_cached_sections(tmp_root):
    Engine(tmp_root, pdf_reader=_Reader("one/1"))
    core._section_cache[("x.pdf", 1.0)] = ("old text", [])
    Engine(tmp_root, pdf_reader=_Reader("one/1"))
    assert ("x.pdf", 1.0) in core._section_cache  # same reader: kept
    Engine(tmp_root, pdf_reader=_Reader("two/1"))
    assert core._section_cache == {}
    core._section_cache[("x.pdf", 1.0)] = ("old text", [])
    Engine(tmp_root)  # back to the built-in reader
    assert core._section_cache == {} and core._PDF_READER is None
    core._section_cache[("x.pdf", 1.0)] = ("old text", [])
    Engine(tmp_root, replace(EngineSettings.from_env(), index_code=not core_config.CONFIG.index_code))
    assert core._section_cache == {}  # a file's kind, note or code, follows the code lane


def test_a_root_that_is_not_a_folder_is_refused(tmp_path):
    with pytest.raises(NotADirectoryError):
        Engine(tmp_path / "missing")
