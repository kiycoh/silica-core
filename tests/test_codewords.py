# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""The learned weights of the words of code (codewords.py): their arithmetic on
a table of three pieces, and their vote on the order of a search."""
import subprocess

import pytest

from silica_core import codewords

REAL_TABLE = codewords._table  # conftest puts another in its place, for no test to download it


@pytest.fixture
def table(monkeypatch):
    tokenizers = pytest.importorskip("tokenizers")
    words = {"fetch": 0, "download": 1, "the": 2, "[UNK]": 3}
    tokenizer = tokenizers.Tokenizer(tokenizers.models.WordLevel(words, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    near = [{0: 1.0, 1: 0.5}, {1: 1.0, 0: 0.5}, {2: 0.1}, {}]
    monkeypatch.setattr(codewords, "_table", lambda: codewords._Table(tokenizer, near, k1=0.2, length_exponent=0.4))


def test_a_word_is_found_by_one_near_it_in_meaning(table):
    same, near, none, nothing = codewords.scores("fetch", ["fetch", "download", "the the", "unheard of"])
    assert same == pytest.approx(1 / 1.2) and near == pytest.approx(0.5 ** 0.7 / (0.5 ** 0.7 + 0.2))
    assert same > near > 0 and none == nothing == 0


def test_a_longer_text_with_the_same_words_scores_less(table):
    short, long = codewords.scores("fetch", ["fetch", "fetch" + " the" * 40])
    assert short > long > 0


def test_half_a_character_in_a_question_is_no_error(table):
    assert codewords.scores("fetch caf\udce9", ["fetch \udce9"])[0] > 0


def test_a_search_never_goes_to_the_network(monkeypatch, tmp_path):
    """It holds the index's lock: with packets dropped it held it for 394 s."""
    hub = pytest.importorskip("huggingface_hub")
    asked: list[tuple] = []
    # even for files on this disk alone, it asks the hub a list of agents when it is a process's first call (1.30)
    monkeypatch.setattr(hub, "hf_hub_download", lambda *names, **_options: asked.append(names))
    monkeypatch.setattr(codewords, "_table", REAL_TABLE)
    monkeypatch.setattr(codewords, "_loaded", None)
    codewords.unavailable()
    assert asked == []


def test_a_table_never_downloaded_is_said_in_the_users_terms(monkeypatch, tmp_path):
    pytest.importorskip("huggingface_hub")
    monkeypatch.setattr(codewords, "_table", REAL_TABLE)
    monkeypatch.setattr(codewords, "_loaded", None)
    monkeypatch.setattr(codewords, "_MODEL", "minishlab/never-downloaded")
    said = codewords.unavailable()
    assert said.startswith("not downloaded yet: ") and "the plugin" in said and "`silica-core index --embed`" in said


def test_a_fetch_that_hangs_is_left_behind_and_a_later_one_is_used(monkeypatch):
    import threading
    release, state = threading.Event(), {"table": "not in the cache"}

    def download():
        release.wait(20)
        state["table"] = object()

    monkeypatch.setattr(codewords, "_fetching", None)
    monkeypatch.setattr(codewords, "_download", download)
    monkeypatch.setattr(codewords, "_table", lambda: state["table"])
    monkeypatch.setattr(codewords, "FETCH_WAIT_S", 0.05)
    codewords.fetch()
    assert codewords.unavailable() == "not in the cache"
    monkeypatch.setattr(codewords, "FETCH_WAIT_S", 60)
    codewords.fetch()  # a host that builds at every change does not wait again: this returns, or the test hangs
    assert not release.is_set() and codewords.unavailable() == "not in the cache"
    release.set()
    for _ in range(100):
        if codewords.unavailable() is None:
            break
        threading.Event().wait(0.02)
    assert codewords.unavailable() is None


@pytest.fixture
def root(tmp_path, monkeypatch):
    from silica_core import embeddings
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    (tmp_path / "guide.md").write_text("# Retry\n\nretry retry retry retry\n", encoding="utf-8")
    (tmp_path / "loud.py").write_text("def loud(retry):\n    return retry, retry, retry\n", encoding="utf-8")
    (tmp_path / "quiet.py").write_text("def quiet(value):\n    wait = 1\n    return retry(value, wait)\n", encoding="utf-8")
    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(CONFIG, "index_code", True)
    monkeypatch.setattr(CONFIG, "embedding_model", "model2vec/fake")
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: [[1.0, 0.0]] * len(texts))
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    import silica_core.core as core
    core._section_cache.clear()
    core.build_index(embed=True)
    return core


def _paths_of(reply: dict) -> list[str]:
    return [hit["path"] for hit in reply["hits"]]


def test_the_learned_weights_vote_among_the_code_and_leave_the_notes(root, monkeypatch):
    monkeypatch.setattr(codewords, "unavailable", lambda: None)
    monkeypatch.setattr(codewords, "scores", lambda question, texts: [0.0] * len(texts))
    before = _paths_of(root.search("retry"))
    assert before == ["guide.md", "loud.py", "quiet.py"]
    asked: list[str] = []

    def favour_quiet(question, texts):
        asked.extend(texts)
        return [1.0 if "def quiet" in text else 0.0 for text in texts]

    monkeypatch.setattr(codewords, "scores", favour_quiet)
    assert _paths_of(root.search("retry")) == ["guide.md", "quiet.py", "loud.py"]
    assert not any("# Retry" in text for text in asked) and any("quiet.py" in f"{text.split()[-1]}.py" for text in asked)


def test_a_search_without_the_table_says_why_and_goes_on(root, monkeypatch):
    monkeypatch.setattr(codewords, "_table", lambda: "ConnectError: no network")
    reply = root.search("retry")
    assert _paths_of(reply) == ["guide.md", "loud.py", "quiet.py"]
    assert reply["dense"]["state"] == "ready" and reply["dense"]["code_words"] == "ConnectError: no network"


def test_the_reranker_reads_what_per_doc_would_leave_out(root, monkeypatch, tmp_path):
    """A file's third function is in its pool: `per_doc` cuts the order the reranker made."""
    from silica_core import rerank
    (tmp_path / "many.py").write_text("".join(
        f"def {name}(retry):\n    return retry, retry, {name}\n\n\n" for name in ("first", "second", "third", "fourth")), encoding="utf-8")
    for i in range(25):
        (tmp_path / f"other{i}.py").write_text(f"def other{i}(value):\n    again = value\n    return retry(again), value, again\n", encoding="utf-8")
    root.build_index(embed=True)
    monkeypatch.setattr(rerank, "enabled", lambda: True)
    monkeypatch.setattr(rerank, "refused_host", lambda: None)
    monkeypatch.setattr(rerank, "scores", lambda _q, docs: [1.0 if "def third" in doc else 0.1 for doc in docs])
    assert root.search("retry")["hits"][0]["section"] == "third"
    by_words = _paths_of(root.search("retry"))
    monkeypatch.setattr(rerank, "scores", lambda _q, docs: 1 / 0)
    down = _paths_of(root.search("retry"))
    monkeypatch.setattr(rerank, "enabled", lambda: False)
    assert down == _paths_of(root.search("retry")) and by_words, "a reranker that is down changes nothing"


def test_vectors_replaced_in_the_middle_of_a_search_do_not_break_it(root, monkeypatch):
    """Another process may write them between their ranking and the look at their names."""
    from silica_core import embeddings
    expected = _paths_of(root.search("retry"))
    meta, rows = embeddings.load()
    ranked = embeddings.section_cosines

    def rank(query, live):
        got = ranked(query, live)
        monkeypatch.setattr(embeddings, "load", lambda: ({**meta, "docs": {}}, rows))
        return got

    monkeypatch.setattr(embeddings, "section_cosines", rank)
    assert _paths_of(root.search("retry")) == expected


def test_a_file_of_code_named_as_the_folder_is_out_of_every_leg_alike(root):
    """The index holds its units, not the file: words, vectors and counts must agree on it."""
    reply = root.search("retry", folder="quiet.py")
    assert reply["hits"] == [] and reply["documents"] == []
    assert reply["scope"]["docs"] == 0 and reply["dense"]["docs"] == 0


def test_the_scope_counts_the_store_that_was_searched_not_its_stamps(root, tmp_path):
    """Another process builds for another version: the stamps are void, the store still answers."""
    import json
    from silica_core.kernel.recall import paths
    stamps = tmp_path / ".idx" / "stamps.json"
    held = json.loads(stamps.read_text(encoding="utf-8"))
    stamps.write_text(json.dumps({**held, "tokenizer": held["tokenizer"] - 1}), encoding="utf-8")
    with paths.index_lock(stamps.parent / "build", 5):
        reply = root.search("retry")
    assert len(reply["hits"]) == 3 and reply["scope"]["docs"] == 3


def test_the_vectors_ranking_still_names_documents_and_sections(root):
    from silica_core import embeddings
    documents, sections = embeddings.rank("retry", root._notes())
    assert [path for path, _cosine in documents] == ["guide.md", "loud.py", "quiet.py"]
    assert {path for path, _offset in sections} == {"guide.md", "loud.py", "quiet.py"}


def test_words_alone_never_ask_for_the_table(root, monkeypatch):
    from silica_core.config import CONFIG

    def asked():
        raise AssertionError("nothing is downloaded for a search by words")

    monkeypatch.setattr(codewords, "_table", asked)
    monkeypatch.setattr(CONFIG, "embedding_model", "off")
    assert _paths_of(root.search("retry"))[0] == "guide.md"


def test_whoever_builds_the_vectors_of_code_fetches_the_table(root, monkeypatch):
    from silica_core import cli, embeddings
    from silica_core.config import CONFIG
    from silica_core import engine
    from silica_core.engine import Engine, EngineSettings
    fetched: list[int] = []

    def fetch():
        assert not engine._BUILDS, "the build is over: another may start, or the settings change"
        fetched.append(1)

    monkeypatch.setattr(codewords, "fetch", fetch)
    monkeypatch.chdir(CONFIG.vault_path)  # the CLI indexes the folder it is run in, with code when it is a repository
    subprocess.run(["git", "init", "-q"], check=True)
    cli.main(["--vault", CONFIG.vault_path, "index", "--embed"])
    assert fetched == [1]
    Engine(CONFIG.vault_path, EngineSettings.from_env()).build_index(embed=True)
    assert fetched == [1, 1]
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: 1 / 0)
    assert "error" in Engine(CONFIG.vault_path, EngineSettings.from_env()).build_index(embed=True, rebuild=True)
    cli.main(["--vault", CONFIG.vault_path, "index", "--embed", "--rebuild"])
    assert fetched == [1, 1], "a build that failed says so at once"
    monkeypatch.setattr(CONFIG, "index_code", False)
    embeddings.fetch_code_words()
    assert fetched == [1, 1], "a folder of documents needs none"


def test_a_long_word_is_cut_into_terms_in_no_time():
    import time
    from silica_core.kernel.recall.lexical import _tokens
    start = time.monotonic()
    assert _tokens("a1" * 20_000) == ["a1" * 20_000]
    assert time.monotonic() - start < 1
    assert "using" in _tokens("us\ufffeing")
