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

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the command installs on Linux only")

# Answers as llama-server does where this module asks: the card list (b13171's own words, 2026-12-13), /health, /v1/rerank.
_SERVER = f"""#!{sys.executable}
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
if "--list-devices" in sys.argv:
    print("Available devices:\\n  Vulkan0: Intel(R) Graphics (RPL-S) (23471 MiB, 18887 MiB free)\\n  Vulkan1: NVIDIA GeForce RTX 4080 Laptop GPU (12282 MiB, 6326 MiB free)")
    sys.exit()
open(os.path.join(os.path.dirname(__file__), "started"), "a").write(json.dumps(sys.argv[1:]) + "\\n")
class H(BaseHTTPRequestHandler):
    first_s = float(os.environ.get("STAND_IN_FIRST_S", 0))
    def send(self, body):
        data = json.dumps(body).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self): self.send({{"status": "ok"}})
    def do_POST(self):
        docs = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["documents"]
        time.sleep(H.first_s); H.first_s = 0
        self.send({{"results": [{{"index": i, "relevance_score": float(i)}} for i in range(len(docs))]}})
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
    """A machine with one NVIDIA card, and the two files on a host that counts what it served."""
    from silica_core import models
    from silica_core.config import CONFIG

    files = {"runtime.tar.gz": _runtime(), "reranker.gguf": b"GGUF weights"}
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

    host = ThreadingHTTPServer(("127.0.0.1", 0), Host)
    threading.Thread(target=host.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{host.server_address[1]}"

    def download(real, name):
        return real._replace(url=f"{base}/{name}", sha256=hashlib.sha256(files[name]).hexdigest(), size=len(files[name]))

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setattr(models, "RUNTIME", download(models.RUNTIME, "runtime.tar.gz"))
    monkeypatch.setattr(models, "RERANKER", download(models.RERANKER, "reranker.gguf"))
    monkeypatch.setattr(models, "PORT", port)
    monkeypatch.setattr(models, "gpu", lambda: models.Gpu("NVIDIA GeForce RTX 4080 Laptop GPU", 12282, 6326))
    monkeypatch.setattr(models, "_spawned_at", None)
    monkeypatch.setattr(CONFIG, "rerank_base_url", "")
    monkeypatch.setattr(CONFIG, "index_code", False)
    models.files, models.served = files, served
    yield models
    host.shutdown()
    if models._PROCESS is not None:
        models._PROCESS.kill()
        models._PROCESS.wait()
        models._PROCESS = None
    del models.files, models.served


def _started(models) -> list[list[str]]:
    return [json.loads(x) for log in models.folder().glob("*/llama-b1/started") for x in log.read_text().splitlines()]


def test_install_downloads_checks_starts_and_tries_it(machine, capsys):
    assert machine.install(ask=lambda question: True) == 0
    said = capsys.readouterr().out
    assert "NVIDIA GeForce RTX 4080" in said and "Apache 2.0" in said and "Ready" in said
    assert machine.served == ["runtime.tar.gz", "reranker.gguf"]
    [args] = _started(machine)
    assert args[args.index("--device") + 1] == "Vulkan1", "the NVIDIA card, not the one listed first"
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert int(args[args.index("--sleep-idle-seconds") + 1]) > 0, "the card is given back when nobody searches"

    # again: nothing to download, the server already up
    assert machine.install(ask=lambda question: True) == 0
    assert len(machine.served) == 2 and len(_started(machine)) == 1


def test_a_no_downloads_nothing(machine):
    assert machine.install(ask=lambda question: False) == 1
    assert machine.served == [] and not machine.folder().exists() and machine.installed() is None


@pytest.mark.parametrize("card, says", [(None, "no NVIDIA GPU found"), (("Small", 2048, 300), "300 MiB free")])
def test_a_machine_that_cannot_run_it_is_told_before_any_question(machine, monkeypatch, capsys, card, says):
    monkeypatch.setattr(machine, "gpu", lambda: card and machine.Gpu(*card))
    assert machine.install(ask=lambda question: pytest.fail("asked")) == 1
    said = capsys.readouterr().out
    assert says in said and "nothing was installed" in said and machine.served == []


def test_a_file_that_is_not_the_one_we_measured_is_deleted(machine, capsys):
    machine.files["reranker.gguf"] = b"GGUF other  "
    assert machine.install(ask=lambda question: True) == 1
    assert "checksum" in capsys.readouterr().out and machine.installed() is None
    assert not [p for p in machine.folder().rglob("*") if "gguf" in p.name]


def test_the_plugin_uses_what_was_installed_and_starts_it(machine, monkeypatch):
    from silica_core.config import CONFIG

    machine.use_installed()
    assert CONFIG.rerank_base_url == "", "nothing installed, nothing changed"
    machine.install(ask=lambda question: True)
    machine._PROCESS.kill()
    machine._PROCESS.wait()
    monkeypatch.setattr(machine, "_spawned_at", None)
    thread = machine.use_installed()
    assert CONFIG.rerank_base_url == f"http://127.0.0.1:{machine.PORT}/v1"
    thread.join(20)
    machine._wait_ready(machine.installed())
    assert len(_started(machine)) == 2


@pytest.mark.parametrize("field, value", [("rerank_base_url", "http://127.0.0.1:9/v1"), ("index_code", True)])
def test_the_users_own_reranker_and_a_code_folder_are_left_alone(machine, monkeypatch, field, value):
    from silica_core.config import CONFIG

    machine.install(ask=lambda question: True)
    monkeypatch.setattr(CONFIG, field, value)
    before = CONFIG.rerank_base_url
    assert machine.use_installed() is None and CONFIG.rerank_base_url == before


def test_a_server_that_died_is_started_again_once_a_minute(machine, monkeypatch):
    from silica_core import rerank

    machine.install(ask=lambda question: True)
    machine.use_installed().join(20)
    machine._PROCESS.kill()
    machine._PROCESS.wait()
    monkeypatch.setattr(machine, "_spawned_at", None)
    for _ in range(3):
        with pytest.raises(Exception):
            rerank.scores("q", ["a", "b"])
        if machine.ready():
            break
    deadline = time.monotonic() + 20
    while not machine.ready() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert rerank.scores("q", ["a", "b"]) == [0.0, 1.0] and len(_started(machine)) == 2


def test_a_reranker_that_times_out_is_off_until_restart(machine, monkeypatch):
    import httpx

    from silica_core import rerank
    from silica_core.config import CONFIG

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


def test_doctor_names_the_command_and_what_it_installed(machine):
    from silica_core.config import CONFIG
    from silica_core.onboarding import checks

    row = checks.check_reranker(CONFIG)
    assert row.status == "ok" and "silica-core models install" in row.detail
    machine.install(ask=lambda question: True)
    assert "answering" in checks.check_reranker(CONFIG).detail


def test_the_command_asks_and_a_pipe_is_not_a_yes(machine, monkeypatch, capsys):
    from silica_core.cli import main

    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert main(["models", "install"]) == 1
    assert "--yes" in capsys.readouterr().out and machine.served == []
    assert main(["models", "install", "--yes"]) == 0
    assert os.access(machine.installed()["binary"], os.X_OK)


def test_a_reranker_the_user_named_is_not_replaced_by_an_install(machine, monkeypatch, capsys):
    from silica_core.config import CONFIG

    monkeypatch.setattr(CONFIG, "rerank_base_url", "http://127.0.0.1:9/v1")
    assert machine.install(ask=lambda question: pytest.fail("asked")) == 1
    assert "SILICA_RERANK_BASE_URL" in capsys.readouterr().out and machine.served == []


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
    first = machine.installed()["binary"]
    machine.files["runtime.tar.gz"] += b"\0"
    machine.RUNTIME = machine.RUNTIME._replace(sha256=hashlib.sha256(machine.files["runtime.tar.gz"]).hexdigest())
    assert machine.install(ask=lambda question: True) == 0
    assert machine.installed()["binary"] != first and machine.served.count("runtime.tar.gz") == 2


def test_the_first_answer_ever_may_take_longer_than_a_search_waits(machine, monkeypatch, capsys):
    """On a machine that never ran it the driver compiles at the first request: 13.5 s, then 0.2 (2026-12-13)."""
    from silica_core import rerank

    monkeypatch.setattr(rerank, "_TIMEOUT_S", 0.5)
    monkeypatch.setenv("STAND_IN_FIRST_S", "1")
    assert machine.install(ask=lambda question: True) == 0, capsys.readouterr().out
    assert machine.installed()


def test_a_trial_that_fails_leaves_no_server_and_no_record(machine, monkeypatch, capsys):
    from silica_core import rerank

    def refuses(query, documents):
        raise ValueError("the reranker answered no results list")

    monkeypatch.setattr(rerank, "scores", refuses)
    assert machine.install(ask=lambda question: True) == 1
    assert "not installed" in capsys.readouterr().out and machine.installed() is None and not machine.ready()


def test_a_card_named_by_hand_needs_no_nvidia_driver(machine, monkeypatch):
    """The choice is the user's; the command alone never takes an integrated card."""
    monkeypatch.setattr(machine, "gpu", lambda: None)
    assert machine.install(ask=lambda question: True, device="Vulkan0") == 0
    [args] = _started(machine)
    assert args[args.index("--device") + 1] == "Vulkan0"


def test_a_card_llama_cpp_does_not_list_is_answered_with_the_list(machine, monkeypatch, capsys):
    assert machine.install(ask=lambda question: True, device="Vulkan7") == 1
    said = capsys.readouterr().out
    assert "Vulkan7" in said and "Vulkan0: Intel" in said and machine.installed() is None
    monkeypatch.setattr(machine, "gpu", lambda: machine.Gpu("NVIDIA Other", 12282, 6700))
    assert machine.install(ask=lambda question: True) == 1
    said = capsys.readouterr().out
    assert "NVIDIA Other" in said and "--device" in said and "Vulkan0: Intel" in said


def test_a_system_the_build_is_not_for_is_refused_even_with_a_card_named(machine, monkeypatch, capsys):
    monkeypatch.setattr(machine.platform, "machine", lambda: "aarch64")
    assert machine.install(ask=lambda question: pytest.fail("asked"), device="Vulkan0") == 1
    assert "x86-64" in capsys.readouterr().out and machine.served == []
