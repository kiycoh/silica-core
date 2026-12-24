# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""A client that cancels a call (`notifications/cancelled`), on a real stdio server: the server
answered it twice and ended, mcp 1.28.1 raising "Request already responded to" (2026-12-23)."""
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from silica_core.onboarding.adopt import mark_root
from tests.doc_factory import pdf_bytes

# The server as it is, but for what a test has to time: a tool said to be slow, how each PDF is read, and how
# many calls it counts in flight, itself included.
SERVER = """
import sys, time
from silica_core import core
from silica_core.tools import TOOLS

def slowly(tool, slow):
    real = tool.fn
    def fn(**asked):
        if seconds := slow(asked):
            print("began", file=sys.stderr, flush=True)
            time.sleep(seconds)
        return real(**asked)
    tool.fn = fn
slowly(TOOLS["silica_search"], lambda asked: 0.5 * (asked["query"] == "slow invoice"))
slowly(TOOLS["silica_files"], lambda asked: 0.5 * (asked["limit"] == 7))
TOOLS["silica_read"].fn = lambda **asked: {"in_flight": core._IN_FLIGHT, "padding": "x" * int(asked["path"])}
slowly(TOOLS["silica_read"], lambda asked: 0.5 * (asked["path"] == "1"))
slowly(TOOLS["silica_code_pack"], lambda asked: 0.5)
slowly(TOOLS["silica_write_note"], lambda asked: 0.5)
class Reader:
    name, read = core._PDFIUM.name, core._PDFIUM
    def __call__(self, path):
        print("pdf", path, file=sys.stderr, flush=True)
        time.sleep(0.1)
        return type(self).read(path)
core._PDFIUM = Reader()
from silica_core.ui.mcp import run_mcp
sys.exit(run_mcp())
"""


class Client:
    def __init__(self, root, home):
        self.proc = subprocess.Popen([sys.executable, "-c", SERVER], cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     env={**os.environ, "SILICA_VAULT": str(root), "SILICA_HOME": str(home), "PYTHONPATH": os.pathsep.join(sys.path)})
        self.said, self.last = [], 0
        threading.Thread(target=lambda: self.said.extend(iter(self.proc.stderr.readline, b"")), daemon=True).start()
        self.stuck = threading.Timer(60, self.proc.kill)
        self.stuck.start()
        self.send(id=0, method="initialize", params={"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}})
        self.reply()
        self.send(method="notifications/initialized")

    def send(self, **message):
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        self.proc.stdin.flush()

    def ask(self, name, **arguments) -> int:
        self.last += 1
        self.send(id=self.last, method="tools/call", params={"name": name, "arguments": arguments})
        return self.last

    def cancel(self, request):
        self.send(method="notifications/cancelled", params={"requestId": request, "reason": "the person pressed Esc"})

    def reply(self) -> dict:
        line = self.proc.stdout.readline()
        assert line, "the server ended: " + b"".join(self.said)[-400:].decode()
        return json.loads(line)

    def call(self, name, **arguments) -> dict:
        """The answer to a call made now; what is left of a cancelled one is passed over, as a client does."""
        request = self.ask(name, **arguments)
        while (message := self.reply())["id"] != request:
            pass
        return json.loads(message["result"]["content"][0]["text"])

    def until_said(self, what, times=1):
        while sum(line.startswith(what) for line in list(self.said)) < times:
            assert self.proc.poll() is None
            time.sleep(0.01)


@pytest.fixture
def client(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    for i in range(3):
        (root / f"n{i}.md").write_text(f"# N{i}\n\nAn invoice.\n")
    (root / "door.py").write_text("def opened():\n    return True\n")
    mark_root(root)
    clients = []

    def start() -> Client:
        clients.append(Client(root, tmp_path / "home"))
        return clients[-1]
    start.root = root
    yield start
    for one in clients:
        one.stuck.cancel()
        one.proc.kill()
        one.proc.wait()


@pytest.mark.parametrize("name, slow", [
    ("silica_search", {"query": "slow invoice"}), ("silica_files", {"limit": 7}), ("silica_read", {"path": "1"}),
    ("silica_code_pack", {"target": "door.py"}), ("silica_write_note", {"path": "written", "body": "An invoice."})])
def test_the_server_answers_after_a_call_that_was_cancelled(client, name, slow):
    server = client()
    for at in range(1, 3):
        request = server.ask(name, **slow)
        server.until_said(b"began", at)
        server.cancel(request)
        assert server.reply()["error"]["message"] == "Request cancelled"
        assert server.call("silica_read", path="0")["in_flight"] == 2  # the cancelled one still runs
        assert server.call("silica_search", query="invoice")["hits"]
        time.sleep(0.6)  # and once it has ended
        assert server.call("silica_read", path="0")["in_flight"] == 1
    assert server.call("silica_files")["total"] == 5 + (name == "silica_write_note")  # a note cancelled is written all the same


def test_a_cancel_sent_together_with_its_call_changes_nothing(client):
    """It lands at any step of a call this short: before it is taken up, where the library passes over it, in the
    tool, or as the reply is handed over, which ended the server within 70 calls."""
    server = client()
    for request in range(1, 301):
        call = {"id": request, "method": "tools/call", "params": {"name": "silica_read", "arguments": {"path": "0"}}}
        cancel = {"method": "notifications/cancelled", "params": {"requestId": request}}
        server.proc.stdin.write(b"".join(json.dumps({"jsonrpc": "2.0", **one}).encode() + b"\n" for one in (call, cancel)))
        server.proc.stdin.flush()
        assert server.reply()["id"] == request
    server.last = 300
    assert server.call("silica_search", query="invoice")["hits"]
    assert server.call("silica_read", path="0")["in_flight"] == 1


def test_a_call_cancelled_before_its_tool_starts_is_never_run(monkeypatch, tmp_path):
    """It waits for a thread, as it does with as many calls in flight as there are threads for them."""
    import anyio
    from mcp.shared.message import SessionMessage
    from mcp.types import JSONRPCMessage

    from silica_core import core
    from silica_core.config import CONFIG
    from silica_core.tools import TOOLS
    from silica_core.ui.mcp import make_server
    mark_root(tmp_path)
    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    ran = []
    server = make_server()
    monkeypatch.setattr(TOOLS["silica_read"], "fn", lambda **asked: ran.append(asked["path"]) or {})

    def message(**fields):
        return SessionMessage(JSONRPCMessage.model_validate({"jsonrpc": "2.0", **fields}))

    def call(request, path):
        return message(id=request, method="tools/call", params={"name": "silica_read", "arguments": {"path": path}})

    async def talk():
        asked, read = anyio.create_memory_object_stream(10)
        write, replies = anyio.create_memory_object_stream(10)
        threads, taken = anyio.to_thread.current_default_thread_limiter(), object()
        threads.total_tokens = 1
        threads.acquire_on_behalf_of_nowait(taken)
        asked.send_nowait(call(1, "cancelled"))
        with anyio.fail_after(20):
            async with anyio.create_task_group() as serving:
                serving.start_soon(lambda: server.run(read, write, server.create_initialization_options(), stateless=True))
                while not core._IN_FLIGHT:
                    await anyio.sleep(0)
                asked.send_nowait(message(method="notifications/cancelled", params={"requestId": 1}))
                first = (await replies.receive()).message.root
                threads.release_on_behalf_of(taken)
                asked.send_nowait(call(2, "asked after"))
                second = (await replies.receive()).message.root
                asked.close()
        return first, second
    first, second = anyio.run(talk)
    assert (first.id, first.error.message) == (1, "Request cancelled")
    assert second.id == 2 and second.result
    assert ran == ["asked after"] and core._IN_FLIGHT == 0


def test_the_replies_still_waiting_when_the_client_closes_its_end_are_sent(client):
    server = client()
    requests = [server.ask("silica_read", path="300000") for _ in range(4)]
    time.sleep(1)  # each is made, and the first fills the pipe
    server.proc.stdin.close()
    time.sleep(0.3)
    assert sorted(server.reply()["id"] for _ in requests) == requests
    assert server.proc.wait(10) == 0


def test_a_cancelled_search_keeps_the_pdfs_it_put_in_the_index(client):
    for i in range(12):
        (client.root / f"p{i}.pdf").write_bytes(pdf_bytes([f"Clause {i} about walnuts and other nuts."]))
    server = client()
    request = server.ask("silica_search", query="walnuts")
    server.until_said(b"pdf", 3)
    server.cancel(request)
    assert server.reply()["error"]["message"] == "Request cancelled"
    assert server.call("silica_search", query="walnuts", k=20, per_doc=1)["scope"]["docs"] == 15
    read = [line for line in server.said if line.startswith(b"pdf")]
    assert len(read) == len(set(read)) == 12  # each once: what the cancelled search did is not done again
    assert server.call("silica_read", path="0")["in_flight"] == 1


def test_a_cancel_after_the_reply_changes_nothing(client):
    server = client()
    request = server.ask("silica_search", query="invoice")
    assert server.reply()["result"]
    server.cancel(request)
    server.cancel(99)  # and of a call never made
    assert server.call("silica_search", query="invoice")["hits"]


def test_a_cancel_while_the_reply_waits_to_be_written_changes_nothing(client):
    """A client that is slow to read: the pipe is full, and the replies of calls that ended wait behind it."""
    server = client()
    requests = [server.ask("silica_read", path="300000") for _ in range(4)]
    time.sleep(1)
    for request in requests:
        server.cancel(request)
    time.sleep(0.3)
    assert server.call("silica_read", path="0")["in_flight"] == 1
