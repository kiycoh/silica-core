# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia
"""`silica-core models install`: what it downloads, checks and starts, with a
stand-in for llama-server and a loopback host in place of GitHub and Hugging Face."""
from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import sys
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the command installs on Linux only")

# Answers as llama-server does where this module asks: the card list (b13171's own words, 2026-12-13; on a Mac the name its
# source gives), /health, which says 200 before the first answer is ready too, /v1/rerank and /v1/embeddings.
_SERVER = f"""#!{sys.executable}
import json, os, socket, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
socket.getfqdn = str  # as in `machine`
if "--list-devices" in sys.argv:
    print(os.environ.get("STAND_IN_CARDS") or "Available devices:\\n  Vulkan0: Intel(R) Graphics (RPL-S) (23471 MiB, 18887 MiB free)\\n  Vulkan1: NVIDIA GeForce RTX 4080 Laptop GPU (12282 MiB, 6326 MiB free)\\n  MTL0: Apple M4 (12124 MiB, 12124 MiB free)")
    sys.exit(os.environ.get("STAND_IN_LISTS_NONE"))
if os.environ.get("STAND_IN_DIES"):
    sys.exit("no memory left on the card")
open(os.path.join(os.path.dirname(__file__), "started"), "a").write(json.dumps(sys.argv[1:]) + "\\n")
class H(BaseHTTPRequestHandler):
    first_s = float(os.environ.get("STAND_IN_FIRST_S", 0))
    loaded_at = time.time() + float(os.environ.get("STAND_IN_LOADS_S", 0))
    def send(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        model = os.environ.get("STAND_IN_SERVES") or os.path.basename(sys.argv[sys.argv.index("-m") + 1])
        self.send({{"object": "list", "data": [{{"id": model}}]}}, 200 if time.time() >= H.loaded_at else 503)
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        time.sleep(H.first_s); H.first_s = 0
        if "--embeddings" in sys.argv:
            self.send({{"data": [{{"index": i, "embedding": [None, None] if os.environ.get("STAND_IN_NULLS") else [1.0, 0.0] if "compaction" in x.lower() else [0.0, 1.0]}} for i, x in enumerate(body["input"])]}})
        else:
            self.send({{"results": [{{"index": i, "relevance_score": float(i)}} for i in range(len(body["documents"]))]}})
    def log_message(self, *a): pass
HTTPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])), H).serve_forever()
"""


def _runtime() -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as t:
        info = tarfile.TarInfo("llama-b1/llama-server")
        info.size, info.mode = len(_SERVER.encode()), 0o755
        t.addfile(info, io.BytesIO(_SERVER.encode()))
    return out.getvalue()


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A machine with one NVIDIA card, and the three files on a host that counts what it served."""
    from silica_core import models
    from silica_core.config import CONFIG

    files = {"runtime.tar.gz": _runtime(), "embed.gguf": b"GGUF embedder", "rerank.gguf": b"GGUF weights"}
    served: list[str] = []

    class Host(BaseHTTPRequestHandler):
        def do_GET(self):
            name = self.path.strip("/")
            served.append(name)
            self.send_response(200)
            self.send_header("Content-Length", str(len(files[name])))
            self.end_headers()
            self.wfile.write(files[name])

        def log_message(self, *a):
            pass

    # http.server looks up the name of 127.0.0.1 when it binds, for nothing here: 35 s a process on GitHub's Mac, where
    # each test that starts a server took 36 s or 72 and four gave up waiting (2026-12-14)
    monkeypatch.setattr(socket, "getfqdn", str)
    host = ThreadingHTTPServer(("127.0.0.1", 0), Host)
    threading.Thread(target=host.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{host.server_address[1]}"

    def download(real, name):
        return real._replace(url=f"{base}/{name}", sha256=hashlib.sha256(files[name]).hexdigest(), size=len(files[name]))

    linux = models.RUNTIMES["linux", "x86_64"]
    monkeypatch.setattr(models, "RUNTIMES", {system: download(linux, "runtime.tar.gz") for system in models.RUNTIMES})
    monkeypatch.setattr(models, "_system", lambda: ("linux", "x86_64"))
    with socket.socket() as one, socket.socket() as two:
        one.bind(("127.0.0.1", 0))
        two.bind(("127.0.0.1", 0))
        ports = {"embed": one.getsockname()[1], "rerank": two.getsockname()[1]}
    monkeypatch.setattr(models, "MODELS", {
        kind: model._replace(weights=download(model.weights, f"{kind}.gguf"), port=ports[kind]) for kind, model in models.MODELS.items()})
    monkeypatch.setattr(models, "gpu", lambda: models.Gpu("NVIDIA GeForce RTX 4080 Laptop GPU", 12282, 6326))
    for state in ("_PROCESSES", "_SPAWNED", "_HELD", "_BRINGING"):
        monkeypatch.setattr(models, state, {})
    for name, value in (("rerank_base_url", ""), ("embedding_base_url", ""), ("embedding_model", ""), ("embedding_doc_prefix", ""),
                        ("embedding_query_prefix", ""), ("index_code", False)):
        monkeypatch.setattr(CONFIG, name, value)
    models.files, models.served = files, served
    yield models
    _settle(models)
    host.shutdown()
    _stop(models)
    del models.files, models.served


def _settle(models) -> None:
    for thread in list(models._BRINGING.values()):
        thread.join(30)


def _stop(models) -> None:
    """Both servers gone, as after a reboot: this process no longer knows them."""
    for process in models._PROCESSES.values():
        process.kill()
        process.wait()
    models._PROCESSES.clear()
    models._SPAWNED.clear()


def _arg(args: list[str], name: str) -> str:
    return args[args.index(name) + 1]


def _started(models) -> list[list[str]]:
    return [json.loads(x) for log in models.folder().glob("*/llama-b1/started") for x in log.read_text().splitlines()]


def test_install_downloads_checks_starts_and_tries_both(machine, capsys):
    assert machine.install(ask=lambda question: True) == 0
    said = capsys.readouterr().out
    assert "NVIDIA GeForce RTX 4080" in said and "Apache 2.0" in said and "Ready" in said
    assert "gemma/prohibited_use_policy" in said, "Google's card asks whoever runs the model to keep to it"
    assert machine.served == ["runtime.tar.gz", "embed.gguf", "rerank.gguf"]
    started = _started(machine)
    assert sorted(_arg(args, "--port") for args in started) == sorted(str(m.port) for m in machine.MODELS.values())
    for args in started:
        assert _arg(args, "--device") == "Vulkan1", "the NVIDIA card, not the one listed first"
        assert _arg(args, "--host") == "127.0.0.1"
        assert int(_arg(args, "--sleep-idle-seconds")) > 0, "the card is given back when nobody searches"

    # again: nothing to download, the servers already up
    assert machine.install(ask=lambda question: pytest.fail("asked")) == 0
    assert len(machine.served) == 3 and len(_started(machine)) == 2


def test_a_no_downloads_nothing(machine):
    assert machine.install(ask=lambda question: False) == 1
    assert machine.served == [] and not machine.folder().exists() and machine.installed() is None


def test_the_question_comes_after_what_will_change_on_disk(machine, capsys):
    def no(question):
        assert "the ones there now are kept" in capsys.readouterr().out
        return False

    assert machine.install(ask=no) == 1


@pytest.mark.parametrize("card, says", [(None, "no NVIDIA GPU found"), (("Small", 2048, 1500), "1,500 MiB free")])
def test_a_machine_that_cannot_run_it_is_told_before_any_question(machine, monkeypatch, capsys, card, says):
    monkeypatch.setattr(machine, "gpu", lambda: card and machine.Gpu(*card))
    assert machine.install(ask=lambda question: pytest.fail("asked")) == 1
    said = capsys.readouterr().out
    assert says in said and "nothing was installed" in said and machine.served == []


@pytest.mark.parametrize("name", ["embed.gguf", "rerank.gguf"])
def test_a_file_that_is_not_the_one_we_measured_is_deleted(machine, capsys, name):
    machine.files[name] = b"GGUF other  "
    assert machine.install(ask=lambda question: True) == 1
    assert "checksum" in capsys.readouterr().out and machine.installed() is None
    assert not [p for p in machine.folder().rglob("*") if name in p.name]


def test_one_model_alone_is_not_an_installation_and_the_command_adds_the_other(machine):
    """Only the two together were shown to help."""
    machine.install(ask=lambda question: True)
    record = json.loads(machine._record().read_bytes())
    machine._record().write_text(json.dumps({"rerank": record["rerank"]}))
    Path(record["embed"]["model"]).unlink()
    assert machine.installed() is None
    machine.served.clear()
    assert machine.install(ask=lambda question: True) == 0
    assert machine.served == ["embed.gguf"] and set(machine.installed()) == {"embed", "rerank"}


def _use(machine, retrieval="local-hybrid"):
    from silica_core import embeddings

    embeddings.set_retrieval(retrieval)
    machine.use_installed(embedder=retrieval == "local-hybrid")


def test_the_plugin_uses_what_was_installed_and_starts_it(machine):
    from silica_core.config import CONFIG

    _use(machine)
    assert CONFIG.rerank_base_url == CONFIG.embedding_base_url == "", "nothing installed, nothing changed"
    machine.install(ask=lambda question: True)
    _stop(machine)
    _use(machine)
    assert CONFIG.embedding_base_url == f"http://127.0.0.1:{machine.MODELS['embed'].port}/v1"
    assert CONFIG.rerank_base_url == f"http://127.0.0.1:{machine.MODELS['rerank'].port}/v1"
    assert CONFIG.embedding_model == "embeddinggemma-2"
    # the model card's, and the trailing spaces are part of them
    assert (CONFIG.embedding_doc_prefix, CONFIG.embedding_query_prefix) == ("title: none | text: ", "task: search result | query: ")
    _settle(machine)
    assert len(_started(machine)) == 4 and not machine._HELD


def test_without_the_hybrid_mode_only_the_reranker_is_bound(machine, monkeypatch):
    """`silica-core mcp` as it is serves the embedder SILICA_EMBEDDING_* names, or none."""
    from silica_core.config import CONFIG

    machine.install(ask=lambda question: True)
    monkeypatch.setattr(CONFIG, "embedding_base_url", "http://127.0.0.1:9/v1")
    _use(machine, "lexical")
    assert CONFIG.embedding_base_url == "http://127.0.0.1:9/v1" and CONFIG.rerank_base_url


def test_the_users_own_reranker_is_left_alone(machine, monkeypatch):
    from silica_core.config import CONFIG

    machine.install(ask=lambda question: True)
    monkeypatch.setattr(CONFIG, "rerank_base_url", "http://127.0.0.1:9/v1")
    _use(machine)
    assert CONFIG.rerank_base_url == "http://127.0.0.1:9/v1" and CONFIG.embedding_model == "embeddinggemma-2"


def test_the_users_own_static_model_is_left_alone(machine, monkeypatch):
    from silica_core.config import CONFIG

    machine.install(ask=lambda question: True)
    monkeypatch.setattr(CONFIG, "embedding_model", "model2vec/minishlab/potion-base-8M")
    _use(machine)
    assert CONFIG.embedding_model == "model2vec/minishlab/potion-base-8M" and CONFIG.embedding_base_url == ""


@pytest.mark.parametrize("source_file", [True, False])
def test_a_git_folder_gets_potion_with_a_source_file_and_the_pair_without(machine, tmp_path, monkeypatch, source_file):
    """The owner's rulings of 2026-12-13: potion stays on code, where neither new model was shown to help, and a git
    folder that holds only documents gets the pair with nothing to write in vault.yaml."""
    from silica_core import embeddings
    from silica_core.config import CONFIG

    root = _git_folder(tmp_path, monkeypatch)
    (root / "paper.md").write_text("# Paper\n", encoding="utf-8")
    if source_file:
        (root / "main.py").write_text("x = 1\n", encoding="utf-8")
    machine.install(ask=lambda question: True)
    _use(machine)
    assert CONFIG.index_code, "what the index reads is git's to say, as before"
    assert (CONFIG.embedding_model == embeddings.POTION) is source_file
    assert (CONFIG.embedding_base_url == CONFIG.rerank_base_url == "") is source_file


def test_a_source_file_git_ignores_does_not_make_a_folder_one_of_code(tmp_path, monkeypatch):
    """`uv venv venv` in a folder of documents writes `venv/bin/activate_this.py`, and the folder went to potion."""
    from silica_core.kernel.vault_manifest import searched_as_code

    root = _git_folder(tmp_path, monkeypatch)
    for rel in ("paper.md", "venv/bin/activate_this.py", "venv/città/mòdulo.py", "zz/main.py"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("x = 1\n", encoding="utf-8")
    assert "venv/bin/activate_this.py" in searched_as_code()
    (root / ".gitignore").write_text("venv/\n", encoding="utf-8")
    assert "zz/main.py" in searched_as_code()
    (root / "zz" / "main.py").unlink()
    assert searched_as_code() is None


def _git_folder(tmp_path, monkeypatch) -> Path:
    import subprocess

    from silica_core.config import CONFIG
    from silica_core.kernel.vault_manifest import apply_manifest_to_config, reset_manifest_cache

    root = tmp_path / "repository"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    monkeypatch.delenv("SILICA_INDEX_CODE", raising=False)
    monkeypatch.setattr(CONFIG, "vault_path", str(root))
    reset_manifest_cache()
    apply_manifest_to_config()
    return root


@pytest.fixture
def folder_of_notes(machine, tmp_path, monkeypatch):
    """A root, its index home, and the core to search it with."""
    import silica_core.core as core
    from silica_core.config import CONFIG
    from silica_core.kernel.recall import paths

    root = tmp_path / "notes"
    root.mkdir()
    (root / "lsm.md").write_text("# Compaction\n\nLeveled compaction merges sorted runs level by level.\n", encoding="utf-8")
    (root / "cats.md").write_text("# Cats\n\nThe cat sleeps on the sorted laundry all day long.\n", encoding="utf-8")
    monkeypatch.setattr(CONFIG, "vault_path", str(root))
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    core._section_cache.clear()
    return core


def test_a_session_embeds_with_the_installed_model_and_reranks(machine, folder_of_notes):
    """The whole way: servers down, the plugin's start, the vectors, one search."""
    from silica_core import embeddings
    from silica_core.ui.mcp import configure_retrieval

    machine.install(ask=lambda question: True)
    _stop(machine)
    configure_retrieval("local-hybrid").join(30)
    assert embeddings.warmup_state() == {"retrieval": "local-hybrid", "state": "ready"}
    assert embeddings.load()[0]["model"] == "embeddinggemma-2"
    _settle(machine)
    reply = folder_of_notes.silica_search("how does compaction work")
    assert reply["dense"] == {"state": "ready", "docs": 2} and reply["rerank"]["ran"] is True


def test_a_folder_that_gets_its_first_source_file_goes_to_potion_and_says_so_once(machine, folder_of_notes, tmp_path, monkeypatch):
    from silica_core import embeddings
    from silica_core.config import CONFIG
    from silica_core.ui.mcp import configure_retrieval

    root = _git_folder(tmp_path, monkeypatch)
    (root / "lsm.md").write_text("# Compaction\n\nLeveled compaction merges sorted runs level by level.\n", encoding="utf-8")
    machine.install(ask=lambda question: True)
    configure_retrieval("local-hybrid").join(30)
    _settle(machine)
    kept = embeddings._meta_path()
    before = kept.read_bytes()
    (root / "main.py").write_text("def compaction():\n    return 1\n", encoding="utf-8")
    monkeypatch.setattr(CONFIG, "rerank_base_url", "")  # the next session starts without one
    monkeypatch.setattr(embeddings, "_static_model", lambda: None)
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: [[1.0, 0.0, 0.0] for _ in texts])
    configure_retrieval("local-hybrid").join(30)
    first, second = (folder_of_notes.silica_search("how does compaction work") for _ in range(2))
    assert CONFIG.embedding_model == embeddings.POTION and CONFIG.rerank_base_url == "", "the reranker goes with the pair"
    assert first["dense"]["state"] == "ready" and "main.py" in first["dense"]["hint"]
    assert "embeddinggemma-2" in first["dense"]["hint"] and "kept" in first["dense"]["hint"]
    assert "hint" not in second["dense"]
    assert kept.read_bytes() == before


def test_an_embedder_that_does_not_start_leaves_words_and_the_old_vectors(machine, folder_of_notes, monkeypatch):
    """A build that failed before its first vector wrote an empty store over the one on disk."""
    from silica_core import embeddings
    from silica_core.config import CONFIG
    from silica_core.ui.mcp import configure_retrieval

    with monkeypatch.context() as static:
        static.setattr(CONFIG, "embedding_model", "model2vec/fake")
        static.setattr(embeddings, "embed_texts", lambda texts: [[1.0, 0.0] for _ in texts])
        folder_of_notes.build_index(embed=True)
        store = embeddings._meta_path(), embeddings._rows_path()
    before = [file.read_bytes() for file in store]
    machine.install(ask=lambda question: True)
    _stop(machine)
    monkeypatch.setenv("STAND_IN_DIES", "1")
    configure_retrieval("local-hybrid").join(30)
    reply = folder_of_notes.silica_search("how does compaction work")
    assert reply["dense"]["state"] == "failed" and "embed-server.log" in reply["dense"]["hint"]
    assert reply["hits"][0]["path"] == "lsm.md"
    assert [file.read_bytes() for file in store] == before and not embeddings._meta_path().exists()

    # a minute on, with the card free again: a search starts the whole warm-up over, in the same session
    monkeypatch.delenv("STAND_IN_DIES")
    assert folder_of_notes.silica_search("how does compaction work")["dense"]["state"] == "failed", "not at every search"
    monkeypatch.setattr(machine, "_RESPAWN_S", 0.0)
    folder_of_notes.silica_search("how does compaction work")
    for thread in threading.enumerate():
        if thread.name == "silica-warm-up":
            thread.join(30)
    assert folder_of_notes.silica_search("how does compaction work")["dense"]["state"] == "ready"


def test_an_embedder_that_fails_at_the_first_batch_leaves_the_old_vectors(folder_of_notes, monkeypatch):
    from silica_core import embeddings
    from silica_core.config import CONFIG

    monkeypatch.setattr(CONFIG, "embedding_model", "model2vec/fake")
    with monkeypatch.context() as static:
        static.setattr(embeddings, "embed_texts", lambda texts: [[1.0, 0.0] for _ in texts])
        folder_of_notes.build_index(embed=True)
    store = embeddings._meta_path()
    before = store.read_bytes()

    def refuses(texts):
        raise RuntimeError("down")

    monkeypatch.setattr(embeddings, "embed_texts", refuses)
    monkeypatch.setattr(CONFIG, "embedding_model", "model2vec/another")
    assert "down" in folder_of_notes.build_index(embed=True)["error"]["hint"]
    assert store.read_bytes() == before and not embeddings._meta_path().exists()


def test_a_folder_of_documents_without_the_models_is_searched_by_words_and_says_how_to_add_them(machine, folder_of_notes):
    """The owner's ruling of 2026-12-13: potion is no longer what a machine without a GPU gets."""
    from silica_core import embeddings
    from silica_core.ui.mcp import configure_retrieval

    configure_retrieval("local-hybrid").join(30)
    assert not embeddings.enabled() and not embeddings._meta_path().exists()
    first, second = (folder_of_notes.silica_search("how does compaction work") for _ in range(2))
    assert first["hits"][0]["path"] == "lsm.md" and "rerank" not in first
    assert first["dense"]["state"] == "off" and "models install" in first["dense"]["hint"]
    assert second["dense"] == {"state": "off"}, "an agent reads every reply: said once a session"


def test_no_search_reaches_a_server_that_has_not_answered_yet(machine, folder_of_notes, monkeypatch):
    """/health says 200 while the driver prepares the card: without a display it keeps another cache, the first answer took
    13.7 s, a search waited 10 of them and lost the reranker for the session (2026-12-13)."""
    from silica_core import rerank
    from silica_core.config import CONFIG

    machine.install(ask=lambda question: True)
    _stop(machine)
    monkeypatch.setattr(rerank, "_TIMEOUT_S", 0.3)
    monkeypatch.setenv("STAND_IN_FIRST_S", "1.5")
    _use(machine)
    while not machine.ready(machine.MODELS["rerank"].port):
        time.sleep(0.02)
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="starting"):
        rerank.scores("q", ["a", "b"])
    assert time.monotonic() - started < 0.3
    _settle(machine)
    assert rerank.scores("q", ["a", "b"]) == [0.0, 1.0] and CONFIG.rerank_base_url


def test_a_window_whose_server_finds_the_port_taken_waits_for_the_other_windows(machine, monkeypatch):
    """Two windows opened together start two servers, and the second exits while the first still loads its model."""
    machine.install(ask=lambda question: True)
    _stop(machine)
    monkeypatch.setenv("STAND_IN_LOADS_S", "2")
    entry = machine.installed()["rerank"]
    machine.start("rerank", entry)
    others = machine._PROCESSES.pop("rerank")
    machine._SPAWNED.clear()
    try:
        while machine._status(entry["port"]) is None:
            time.sleep(0.02)
        _use(machine, "lexical")
        _settle(machine)
        assert machine._PROCESSES["rerank"].poll() is not None, "this window's own server found the port taken"
        assert machine.waiting(machine.base_url(entry)) == ""
    finally:
        others.kill()
        others.wait()


def test_each_server_keeps_what_the_driver_compiled_in_a_folder_of_its_own(machine, monkeypatch):
    """In the user's one, two servers up together swapped files at the second start and compiled everything again, 60 s."""
    real, given = machine.subprocess.Popen, []
    monkeypatch.setattr(machine.subprocess, "Popen", lambda *a, **kw: given.append(kw.get("env")) or real(*a, **kw))
    machine.install(ask=lambda question: True)
    folders = {env["__GL_SHADER_DISK_CACHE_PATH"] for env in given if env}
    assert len(folders) == 2 and all(Path(folder).is_dir() and Path(folder).is_relative_to(machine.folder()) for folder in folders)


def test_a_server_that_died_is_started_again_once_a_minute(machine, monkeypatch):
    from silica_core import embeddings, rerank

    machine.install(ask=lambda question: True)
    _use(machine)
    _settle(machine)
    _stop(machine)
    for _ in range(3):
        with pytest.raises(Exception):
            rerank.scores("q", ["a", "b"])
        with pytest.raises(Exception):
            embeddings.embed_texts(["compaction"])
    _settle(machine)
    assert rerank.scores("q", ["a", "b"]) == [0.0, 1.0] and embeddings.embed_texts(["compaction"]) == [[1.0, 0.0]]
    assert len(_started(machine)) == 4


def test_a_server_that_would_not_start_is_tried_again_later(machine, monkeypatch):
    """A card filled by another program at the session's start may be free ten minutes on."""
    from silica_core import rerank

    machine.install(ask=lambda question: True)
    _stop(machine)
    monkeypatch.setenv("STAND_IN_DIES", "1")
    _use(machine)
    _settle(machine)
    monkeypatch.delenv("STAND_IN_DIES")
    with pytest.raises(RuntimeError, match="rerank-server.log"):
        rerank.scores("q", ["a"])
    monkeypatch.setattr(machine, "_RESPAWN_S", 0.0)
    with pytest.raises(RuntimeError):
        rerank.scores("q", ["a"])
    _settle(machine)
    assert rerank.scores("q", ["a", "b"]) == [0.0, 1.0]


def test_our_own_reranker_that_times_out_is_asked_again_behind_the_searches(machine, monkeypatch):
    import httpx

    from silica_core import rerank

    machine.install(ask=lambda question: True)
    _use(machine)
    _settle(machine)
    def slow(url, body):
        raise httpx.ReadTimeout("timed out")

    with monkeypatch.context() as stuck:
        stuck.setattr(rerank, "_post", slow)
        with pytest.raises(RuntimeError, match="took more than"):
            rerank.scores("q", ["a"])
    _settle(machine)
    assert rerank.scores("q", ["a", "b"]) == [0.0, 1.0]


def test_a_reranker_of_the_users_that_times_out_is_off_until_restart(machine, monkeypatch):
    import httpx

    from silica_core import rerank
    from silica_core.config import CONFIG

    monkeypatch.setattr(rerank, "_off", "")
    monkeypatch.setattr(CONFIG, "rerank_base_url", "http://127.0.0.1:9/v1")
    asked = []

    def slow(url, body):
        asked.append(url)
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(rerank, "_post", slow)
    for _ in range(3):
        with pytest.raises(RuntimeError, match="off until restart"):
            rerank.scores("q", ["a"])
    assert len(asked) == 1


def test_doctor_names_the_command_and_what_it_installed(machine, tmp_path, monkeypatch):
    from silica_core.config import CONFIG
    from silica_core.onboarding import checks

    row = checks.check_models(CONFIG)
    assert row.status == "ok" and "silica-core models install" in row.detail
    machine.install(ask=lambda question: True)
    assert "running" in checks.check_models(CONFIG).detail
    _stop(machine)
    assert "not running" in checks.check_models(CONFIG).detail
    (_git_folder(tmp_path, monkeypatch) / "main.py").write_text("x = 1\n", encoding="utf-8")
    detail = checks.check_models(CONFIG).detail
    assert "main.py" in detail and "sources: [prose]" in detail
    monkeypatch.setenv("SILICA_INDEX_CODE", "1")
    assert "SILICA_INDEX_CODE" in checks.check_models(CONFIG).detail and "sources:" not in checks.check_models(CONFIG).detail


def test_the_command_asks_and_a_pipe_is_not_a_yes(machine, monkeypatch, capsys):
    from silica_core.cli import main

    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert main(["models", "install"]) == 1
    assert "--yes" in capsys.readouterr().out and machine.served == []
    assert main(["models", "install", "--yes"]) == 0
    assert os.access(machine.installed()["embed"]["binary"], os.X_OK)


def test_a_reranker_the_user_named_is_not_replaced_by_an_install(machine, monkeypatch, capsys):
    from silica_core.config import CONFIG

    monkeypatch.setattr(CONFIG, "rerank_base_url", "http://127.0.0.1:9/v1")
    assert machine.install(ask=lambda question: pytest.fail("asked")) == 1
    assert "SILICA_RERANK_BASE_URL" in capsys.readouterr().out and machine.served == []


def test_a_card_is_found_by_its_name_at_every_start(machine, monkeypatch):
    """`Vulkan1` is a place in a list: a driver that lists one card more, or an external one unplugged, moves the others,
    and the models went to the integrated card."""
    assert machine.install(ask=lambda question: True) == 0
    _stop(machine)
    monkeypatch.setenv("STAND_IN_CARDS", "  Vulkan0: NVIDIA GeForce RTX 4080 Laptop GPU (12282 MiB, 6326 MiB free)\n"
                                         "  Vulkan1: Intel(R) Graphics (RPL-S) (23471 MiB, 18887 MiB free)")
    _use(machine)
    _settle(machine)
    assert [_arg(args, "--device") for args in _started(machine)[2:]] == ["Vulkan0", "Vulkan0"]


def test_a_card_that_is_gone_is_named_and_no_other_takes_its_place(machine, monkeypatch):
    from silica_core import rerank

    assert machine.install(ask=lambda question: True) == 0
    _stop(machine)
    monkeypatch.setenv("STAND_IN_CARDS", "  Vulkan1: Intel(R) Graphics (RPL-S) (23471 MiB, 18887 MiB free)")
    _use(machine)
    _settle(machine)
    with pytest.raises(RuntimeError, match="NVIDIA GeForce RTX 4080 Laptop GPU"):
        rerank.scores("q", ["a"])
    assert len(_started(machine)) == 2


def test_a_server_of_somebody_elses_on_the_port_is_not_taken_for_ours(machine, monkeypatch):
    """Any 200 at `/health` was one. A llama-server with another embedder there answers vectors of another space, of a
    length that may be the same, and every search would rank by noise."""
    from silica_core import embeddings

    machine.install(ask=lambda question: True)
    _stop(machine)
    entry = machine.installed()["embed"]
    with monkeypatch.context() as theirs:
        theirs.setenv("STAND_IN_SERVES", "another-embedder.gguf")
        machine.start("embed", entry)
        while not machine.ready(entry["port"]):
            time.sleep(0.02)
    _use(machine)
    _settle(machine)
    with pytest.raises(RuntimeError, match="another-embedder.gguf"):
        embeddings.embed_texts(["compaction"])


def test_a_second_window_does_not_empty_the_log_a_server_is_writing(machine):
    machine.install(ask=lambda question: True)
    _stop(machine)
    machine._log("embed").write_text("what the server up there says\n", encoding="utf-8")
    machine.start("embed", machine.installed()["embed"])
    assert machine._log("embed").read_text(encoding="utf-8").startswith("what the server up there says\n")
    _stop(machine)
    machine._log("embed").write_bytes(b"x" * ((1 << 20) + 1))
    machine.start("embed", machine.installed()["embed"])
    assert machine._log("embed").stat().st_size < 1 << 20, "nor does it grow for ever"


def test_a_runtime_without_its_server_is_unpacked_again(machine):
    """The folder was there and not empty, so every install after failed on moving the new one into its place."""
    assert machine.install(ask=lambda question: True) == 0
    _stop(machine)
    Path(machine.installed()["embed"]["binary"]).unlink()
    assert machine.install(ask=lambda question: True) == 0


def test_a_python_whose_tarfile_has_no_filter_is_refused_before_any_download(machine, monkeypatch, capsys):
    """3.11.0 to 3.11.3: `extractall(filter=)` raised a TypeError at the end of 300 MB, a traceback for the user."""
    monkeypatch.delattr(tarfile, "data_filter")
    assert machine.install(ask=lambda question: pytest.fail("asked")) == 1
    assert "3.11.4" in capsys.readouterr().out and machine.served == []


def test_an_embedder_that_answers_no_numbers_is_not_installed(machine, monkeypatch, capsys):
    monkeypatch.setenv("STAND_IN_NULLS", "1")
    assert machine.install(ask=lambda question: True) == 1
    assert "not numbers" in capsys.readouterr().out and machine.installed() is None


def test_a_runtime_that_does_not_run_says_why(machine, monkeypatch, capsys):
    """Its exit code was ignored, and the message blamed a missing driver."""
    monkeypatch.setenv("STAND_IN_LISTS_NONE", "libvulkan.so.1: cannot open shared object file")
    assert machine.install(ask=lambda question: True) == 1
    assert "libvulkan.so.1" in capsys.readouterr().out


def test_an_embedder_that_hangs_leaves_the_search_to_the_words_within_its_wait(machine, folder_of_notes, monkeypatch):
    from silica_core import embeddings
    from silica_core.ui.mcp import configure_retrieval

    machine.install(ask=lambda question: True)
    configure_retrieval("local-hybrid").join(30)
    _settle(machine)
    _stop(machine)
    monkeypatch.setattr(embeddings, "_QUESTION_WAIT_S", 0.3)
    with monkeypatch.context() as slow:
        slow.setenv("STAND_IN_FIRST_S", "5")
        entry = machine.installed()["embed"]
        machine.start("embed", entry)
        while not machine.ready(entry["port"]):
            time.sleep(0.02)
    started = time.monotonic()
    reply = folder_of_notes.silica_search("how does compaction work")
    assert time.monotonic() - started < 4
    assert reply["dense"]["state"] == "failed" and "timed out" in reply["dense"]["hint"]
    assert reply["hits"][0]["path"] == "lsm.md"


def test_an_unpacking_that_stopped_halfway_is_not_an_installation(machine, monkeypatch):
    real = tarfile.TarFile.extractall

    def stops(self, path, **kw):
        real(self, path, **kw)
        raise OSError("No space left on device")

    monkeypatch.setattr(tarfile.TarFile, "extractall", stops)
    assert machine.install(ask=lambda question: True) == 1
    monkeypatch.setattr(tarfile.TarFile, "extractall", real)
    assert machine.install(ask=lambda question: True) == 0
    assert machine.served.count("runtime.tar.gz") == 2


def test_a_newer_pinned_build_is_downloaded_over_an_older_one(machine):
    assert machine.install(ask=lambda question: True) == 0
    first = machine.installed()["embed"]["binary"]
    machine.files["runtime.tar.gz"] += b"\0"
    system = machine._system()
    machine.RUNTIMES[system] = machine.RUNTIMES[system]._replace(sha256=hashlib.sha256(machine.files["runtime.tar.gz"]).hexdigest())
    assert machine.install(ask=lambda question: True) == 0
    assert machine.installed()["embed"]["binary"] != first and machine.served.count("runtime.tar.gz") == 2


def test_the_first_answer_ever_may_take_longer_than_a_search_waits(machine, monkeypatch, capsys):
    """On a machine that never ran it the driver compiles at the first request: 13.5 s, then 0.2 (2026-12-13)."""
    from silica_core import rerank

    monkeypatch.setattr(rerank, "_TIMEOUT_S", 0.5)
    monkeypatch.setenv("STAND_IN_FIRST_S", "1")
    assert machine.install(ask=lambda question: True) == 0, capsys.readouterr().out
    assert machine.installed()


@pytest.mark.parametrize("kind, most, own", [("embed", 4096, 2), ("rerank", 1024, 4)])
def test_the_trial_asks_one_request_of_every_size_the_driver_compiles_apart(kind, most, own):
    """With the largest alone tried, the first question of 32 tokens waited 15.7 s on the real card (2026-12-13)."""
    from silica_core import models

    model = models.MODELS[kind]
    assert str(most) == model.flags[model.flags.index("-ub") + 1], "up to the server's batch"
    asked = {len(text.split()) + own for body in model.trial[1:] for text in body.get("documents") or body["input"]}
    for edge in (8, 16, 32, 64, 128, 256, 512):
        assert {edge, edge + 1} <= asked
    assert most in asked and max(asked) == most, "one token more is refused"


def test_a_trial_that_fails_leaves_no_server_and_no_record(machine, monkeypatch, capsys):
    from silica_core import rerank

    def refuses(query, documents):
        raise ValueError("the reranker answered no results list")

    monkeypatch.setattr(rerank, "scores", refuses)
    assert machine.install(ask=lambda question: True) == 1
    assert "not installed" in capsys.readouterr().out and machine.installed() is None
    assert not any(machine.ready(model.port) for model in machine.MODELS.values())


def test_a_card_named_by_hand_needs_no_nvidia_driver(machine, monkeypatch):
    """The choice is the user's; the command alone never takes an integrated card."""
    monkeypatch.setattr(machine, "gpu", lambda: None)
    assert machine.install(ask=lambda question: True, device="Vulkan0") == 0
    assert {_arg(args, "--device") for args in _started(machine)} == {"Vulkan0"}


def test_a_card_llama_cpp_does_not_list_is_answered_with_the_list(machine, monkeypatch, capsys):
    assert machine.install(ask=lambda question: True, device="Vulkan7") == 1
    said = capsys.readouterr().out
    assert "Vulkan7" in said and "Vulkan0: Intel" in said and machine.installed() is None
    monkeypatch.setattr(machine, "gpu", lambda: machine.Gpu("NVIDIA Other", 12282, 6700))
    assert machine.install(ask=lambda question: True) == 1
    said = capsys.readouterr().out
    assert "NVIDIA Other" in said and "--device" in said and "Vulkan0: Intel" in said


def test_on_an_apple_silicon_mac_it_takes_the_metal_card(machine, monkeypatch, capsys):
    """With a stand-in for the server: the real build was never run on a Mac (2026-12-13)."""
    monkeypatch.setattr(machine, "_system", lambda: ("darwin", "arm64"))
    monkeypatch.setattr(machine, "gpu", lambda: pytest.fail("a Mac has no nvidia-smi"))
    assert machine.install(ask=lambda question: True) == 0, capsys.readouterr().out
    assert "never" in capsys.readouterr().out
    assert {_arg(args, "--device") for args in _started(machine)} == {"MTL0"}


@pytest.mark.parametrize("system", [("linux", "aarch64"), ("darwin", "x86_64"), ("win32", "AMD64")])
def test_a_system_no_build_is_pinned_for_is_refused_even_with_a_card_named(machine, monkeypatch, capsys, system):
    """An Intel Mac among them: llama.cpp's build for it has no Metal, so the models would run on the processor."""
    monkeypatch.setattr(machine, "_system", lambda: system)
    assert machine.install(ask=lambda question: pytest.fail("asked"), device="Vulkan0") == 1
    assert "x86-64" in capsys.readouterr().out and machine.served == []


@pytest.mark.skipif(not os.environ.get("SILICA_TEST_REAL_RUNTIME"), reason="downloads llama.cpp's build for this system")
def test_the_pinned_build_unpacks_and_lists_its_cards_here(tmp_path, monkeypatch):
    """CI's macOS job runs this one, the only time the Mac build is run by us at all: its checksum, its layout, its server."""
    from silica_core import models
    from silica_core.kernel.recall import paths

    monkeypatch.setattr(paths, "_SILICA_HOME", tmp_path)
    models.folder().mkdir()
    models._unpack()
    print(models._listed(models._binary()))  # it raises when the server does not run; a CI machine may have no card to list
