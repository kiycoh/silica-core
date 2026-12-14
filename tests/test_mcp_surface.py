"""The MCP surface must stay a valid slice of the tool registry."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from silica_core.ui.mcp import CORE_TOOLS, exposed_tools

ROOT = Path(__file__).resolve().parent.parent


def test_core_tools_resolve_and_are_agent_visible():
    core = exposed_tools()
    # Every CORE name resolves: no served tier holds an optional tool.
    assert not set(CORE_TOOLS) - set(core)
    for t in core.values():
        assert not t.internal and not t.sensitive
        # every exposed tool must yield a servable JSON schema
        params = t.json_schema()["function"]["parameters"]
        assert params.get("type") == "object"






def test_write_tools_are_additive_and_reads_are_idempotent():
    from silica_core.ui.mcp import WRITE_TOOLS, tool_annotations

    for name in WRITE_TOOLS:
        hints = tool_annotations(name)
        assert hints["readOnlyHint"] is False, name
        # Re-running a write appends again; only reads are idempotent.
        assert hints["idempotentHint"] is False, name
    for name in set(CORE_TOOLS) - WRITE_TOOLS:
        hints = tool_annotations(name)
        assert hints["readOnlyHint"] is True and hints["idempotentHint"] is True, name


def test_the_hint_dicts_are_not_shared_between_tools():
    """Returned per call, so a caller mutating one tool's hints cannot rewrite
    the advertised contract of every other tool in the process."""
    from silica_core.ui.mcp import tool_annotations

    first = tool_annotations("silica_recall")
    first["openWorldHint"] = True

    assert tool_annotations("silica_recall")["openWorldHint"] is False






def test_plugin_manifest_launches_silica_mcp():
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    servers = json.loads((ROOT / plugin["mcpServers"]).read_text(encoding="utf-8"))["mcpServers"]
    args = servers["silica-core"]["args"]
    assert args[args.index("silica-core"):args.index("silica-core") + 2] == ["silica-core", "mcp"]
    # the official plugin is local-hybrid: the [dense] extra installed, potion
    # in-process, index and vectors warmed up at start; the package stays lexical
    assert "dense" in args[args.index("--extra"):] and args[-2:] == ["--retrieval", "local-hybrid"]


def test_plugin_serves_its_own_tree_not_the_published_wheel():
    """ADR-0025 amendment: `uvx --from silica-core` resolved the PyPI wheel,
    so a tool added to the checkout was unreachable from every client and
    `/plugin marketplace update` did not fix it (three live versions, measured
    2026-08-29). The plugin must run the code it shipped with."""
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    args = json.loads(
        (ROOT / plugin["mcpServers"]).read_text(encoding="utf-8")
    )["mcpServers"]["silica-core"]["args"]
    assert "${CLAUDE_PLUGIN_ROOT}" in args
    # --project selects the environment and leaves the working directory alone;
    # --directory would serve the silica checkout as every project's vault.
    assert "--project" in args and "--directory" not in args
    # the bare word is the script (ADR-0067); any other spelling of the
    # distribution is a requirement, and a requirement resolves the wheel
    assert not any("silica-core" in a for a in args if a != "silica-core"), "back on the PyPI wheel"

    # Codex is not a plugin host: it has no ${CLAUDE_PLUGIN_ROOT} to expand, so
    # its manifest deliberately keeps the published wheel.
    codex = json.loads((ROOT / "mcp.codex.json").read_text(encoding="utf-8"))
    codex_args = codex["mcp_servers"]["silica-core"]["args"]
    assert "${CLAUDE_PLUGIN_ROOT}" not in codex_args
    assert any("silica-core" in a for a in codex_args)
    marketplace = json.loads(
        (ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8")
    )
    assert marketplace["plugins"][0]["name"] == plugin["name"]




def test_one_sigint_stops_the_server():
    # The stdio transport parks a non-daemon worker thread in a blocking
    # readline(), so without run_mcp's own SIGINT handler a graceful shutdown
    # deadlocks and the server needs three Ctrl+C and dies on an abort.
    proc = subprocess.Popen(
        [sys.executable, "-c", "import sys; from silica_core.ui.mcp import run_mcp; sys.exit(run_mcp())"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        # Handshake first: a reply on stdout is the only proof the loop is up
        # and parked on the next stdin read. The stderr banner prints before
        # anyio.run, so signalling on it races the event loop's own setup.
        proc.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "test", "version": "0"}},
        }).encode() + b"\n")
        proc.stdin.flush()
        assert proc.stdout.readline(), f"no initialize reply, rc={proc.poll()}"
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            pipe.close()


def test_a_sigint_that_does_not_wake_the_main_thread_stops_the_server_too():
    # Python runs a signal's handler in the main thread, at its next bytecode.
    # A server waiting for a client has none coming: a signal that lands just
    # before the wait, or on another thread, as here, left it up until the next
    # message (CI on 3.14, 2026-12-14).
    go, start = os.pipe()
    proc = subprocess.Popen(
        [sys.executable, "-c", f"""
import os, signal, sys, threading
def on_this_thread():
    os.read({go}, 1)
    signal.pthread_kill(threading.get_ident(), signal.SIGINT)
threading.Thread(target=on_this_thread, daemon=True).start()
from silica_core.ui.mcp import run_mcp
sys.exit(run_mcp())"""],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=[go],
    )
    try:
        proc.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "test", "version": "0"}},
        }).encode() + b"\n")
        proc.stdin.flush()
        assert proc.stdout.readline(), f"no initialize reply, rc={proc.poll()}"
        time.sleep(0.5)  # the reply is out before the loop is back to waiting
        os.write(start, b"x")
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            pipe.close()
        os.close(go)
        os.close(start)



def test_search_and_read_are_marked_always_loaded_on_the_wire():
    """Claude Code defers MCP tools behind its tool search unless a tool's
    `_meta` carries `anthropic/alwaysLoad`; the SDK spells the field `meta`
    and only the alias reaches the wire. In the 2026-09-09 baseline Opus
    reached for a deferred silica_search once in 24 tasks."""
    proc = subprocess.Popen(
        [sys.executable, "-c", "import sys; from silica_core.ui.mcp import run_mcp; sys.exit(run_mcp())"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        def send(o):
            proc.stdin.write(json.dumps(o).encode() + b"\n")
            proc.stdin.flush()
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                         "clientInfo": {"name": "test", "version": "0"}}})
        assert proc.stdout.readline()
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = {t["name"]: t for t in json.loads(proc.stdout.readline())["result"]["tools"]}
        assert tools["silica_search"]["_meta"] == {"anthropic/alwaysLoad": True}
        assert tools["silica_read"]["_meta"] == {"anthropic/alwaysLoad": True}
        assert "_meta" not in tools["silica_files"] and "meta" not in tools["silica_search"]
    finally:
        proc.kill()
        proc.wait(timeout=10)
