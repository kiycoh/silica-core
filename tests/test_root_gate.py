# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""A folder is a root only once `silica-core init` adopted it, and the MCP server
serves no other. Opened in a home folder on 2026-09-18, a session indexed
it whole: 65,530 documents, 389,529 vectors, 6.8 GB of RAM per server,
two servers per session, for as long as the session lived."""
from __future__ import annotations

import json

from silica_core.config import CONFIG


def test_the_gate_refuses_until_vault_yaml_appears_then_warms_up_once(tmp_path, monkeypatch):
    from silica_core.ui import mcp
    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    started: list[str] = []
    monkeypatch.setattr(mcp, "configure_retrieval", started.append)  # the real one loads a model
    check = mcp.root_gate("local-hybrid")
    refused = json.loads(check())
    assert refused["error"]["code"] == "not_initialised" and "silica-core init" in refused["error"]["hint"]
    assert refused["root"] == str(tmp_path.resolve()) and started == []
    (tmp_path / "vault.yaml").write_text("# silica-core init\n", encoding="utf-8")
    assert check() is None and check() is None and started == ["local-hybrid"]


def test_a_code_folder_adopted_while_the_server_runs_is_served_as_code(tmp_path, monkeypatch):
    """The plugin's Index button adopts the folder under a server that read no manifest at its start."""
    from silica_core.kernel import vault_manifest
    from silica_core.ui import mcp
    monkeypatch.delenv("SILICA_INDEX_CODE", raising=False)
    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(CONFIG, "index_code", False)
    vault_manifest.apply_manifest_to_config()  # as the server does at its start
    seen: list[bool] = []
    monkeypatch.setattr(mcp, "configure_retrieval", lambda retrieval: seen.append(CONFIG.index_code))
    check = mcp.root_gate("local-hybrid")
    check()
    (tmp_path / "vault.yaml").write_text("sources: [prose, code]\n", encoding="utf-8")
    assert check() is None and seen == [True]


def test_the_first_source_file_written_in_a_session_makes_the_folder_code_in_that_session(tmp_path, monkeypatch):
    """`git init`, a README, and the agent writes main.py: code search must not wait for the next session."""
    import subprocess

    from silica_core import embeddings
    from silica_core.ui import mcp
    monkeypatch.delenv("SILICA_INDEX_CODE", raising=False)
    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(CONFIG, "index_code", False)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "vault.yaml").write_text("# silica-core init\n", encoding="utf-8")
    seen: list[bool] = []
    monkeypatch.setattr(mcp, "configure_retrieval", lambda retrieval: seen.append(CONFIG.index_code))
    check = mcp.root_gate("local-hybrid")
    assert check() is check() is None and seen == [False]
    (tmp_path / "main.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setitem(embeddings._MODE, "state", "warming")
    assert check() is None and seen == [False], "a build running with one model is not handed another"
    monkeypatch.setitem(embeddings._MODE, "state", "ready")
    assert check() is check() is None and seen == [False, True]


def test_over_the_wire_a_folder_without_vault_yaml_gets_not_initialised(tmp_path):
    import os
    import subprocess
    import sys
    env = {k: v for k, v in os.environ.items() if k != "SILICA_VAULT"}  # the root is the cwd
    proc = subprocess.Popen(
        [sys.executable, "-c", "import sys; from silica_core.ui.mcp import run_mcp; sys.exit(run_mcp())"],
        cwd=tmp_path, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        def send(o):
            proc.stdin.write(json.dumps(o).encode() + b"\n")
            proc.stdin.flush()
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                         "clientInfo": {"name": "test", "version": "0"}}})
        assert "not a silica root" in json.loads(proc.stdout.readline())["result"]["instructions"]
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
              "params": {"name": "silica_search", "arguments": {"query": "anything"}}})
        body = json.loads(json.loads(proc.stdout.readline())["result"]["content"][0]["text"])
        assert body["error"]["code"] == "not_initialised" and body["root"] == str(tmp_path.resolve())
    finally:
        proc.kill()
        proc.wait(timeout=10)


def test_init_marks_a_prose_folder_as_a_root(tmp_path):
    from silica_core.cli import main
    from silica_core.kernel.vault_manifest import initialised
    (tmp_path / "a.md").write_text("# a\n\nprose, nothing to declare a write_dir for\n", encoding="utf-8")
    assert not initialised(tmp_path)
    assert main(["--vault", str(tmp_path), "init"]) == 0
    assert initialised(tmp_path)


def test_a_comment_only_vault_yaml_is_an_empty_manifest(tmp_path, caplog):
    from silica_core.kernel.vault_manifest import load_manifest
    (tmp_path / "vault.yaml").write_text("# silica-core init\n", encoding="utf-8")
    with caplog.at_level("WARNING", logger="silica_core.kernel.vault_manifest"):
        m = load_manifest(tmp_path)
    assert m.sources == ("prose",) and m.write_dir == "" and not caplog.records


def test_the_refusal_names_the_plugins_one_step_too(tmp_path, monkeypatch):
    # a plugin-only install has no `silica-core` on PATH: the step it can take
    # is the mod's /silica-init (ADR-0001, lever 5)
    from silica_core.ui import mcp
    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    refused = json.loads(mcp.root_gate("lexical")())
    assert "/silica-init" in refused["error"]["hint"] and "/silica-init" in mcp.NOT_A_ROOT
