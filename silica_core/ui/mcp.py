# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""`silica-core mcp` — stdio MCP server over the tool registry.

The default list is exactly the five tools of TOOLS.md. `--extended` adds
the wikilink tools. stdout is the protocol channel:
nothing here may print to it. Only stdlib at import time; the `mcp` SDK is
imported inside run_mcp so the module loads without the [mcp] extra.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import signal
import sys
from typing import Any, cast

CORE_TOOLS = (
    "silica_files",
    "silica_search",
    "silica_read",
    "silica_code_pack",
    "silica_write_note",
)

EXTENDED_TOOLS = (
    "silica_links",
    "silica_backlinks",
    "silica_orphans",
    "silica_unresolved",
)

WRITE_TOOLS = frozenset({"silica_write_note"})
ALWAYS_LOAD = frozenset({"silica_search", "silica_read"})

_READ_ONLY = dict(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
_ADDITIVE = dict(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)


def tool_annotations(name: str) -> dict:
    return dict(_ADDITIVE if name in WRITE_TOOLS else _READ_ONLY)


def exposed_tools(extended: bool = False) -> dict[str, Any]:
    """The registry slice served over MCP, keyed by name. default ⊂ --extended."""
    import silica_core.core  # noqa: F401 — registration side effect
    import silica_core.tools.atomic  # noqa: F401
    from silica_core.tools import TOOLS

    out: dict[str, Any] = {}
    for n in CORE_TOOLS + (EXTENDED_TOOLS if extended else ()):
        if n not in TOOLS:
            raise KeyError(f"{n}: named in a served tier but not registered — registry drift")
        out[n] = TOOLS[n]
    return out


INSTRUCTIONS = (
    "Silica indexes the folder this server was started in and returns located "
    "evidence, never answers. Use silica_search first for a question about what "
    "the files here say when the location is unknown. In a source tree the "
    "index holds the code too, one unit per function, method, class or "
    "constant, so the search locates symbols by a question's words; the "
    "reply's `index` and `dense` say what the index holds and whether the "
    "vectors ran (`warming` while they build at start: search lexically). "
    "Use grep for an exact string or symbol name; read directly when the "
    "relevant path and section are known. A concise question or description "
    "goes in query; optional identifier groups go in queries, one call. silica_search "
    "gives ranked passages with path, "
    "section, line, matched_terms, coverage and terms_absent. These lexical "
    "signals do not prove relevance or absence: a dense hit can answer with "
    "coverage 0. Inspect the passages. If they provide no useful evidence, "
    "rephrase once, preserving names and identifiers; if still insufficient, "
    "report what remains unfound. The dense leg runs when the server has section "
    "vectors; dense in the reply says whether it ran and on how many documents, "
    "or why not, and that is the user's to fix: search lexically and say so. "
    "Cite sufficient search passages directly by path and line; use silica_read "
    "for missing context with the hit's version as expect_version. Use "
    "silica_code_pack for a known target when its relationships matter. "
    "Stop retrieving when the question is supported. silica_files says what "
    "the index skipped or could not read; an empty result under "
    "index.state=cold is not a miss. Nothing is "
    "summarised or remembered for you."
)


def parse_cli_args(args: list[str]) -> dict[str, Any]:
    opts: dict[str, Any] = {"extended": False, "vault": "", "error": ""}
    it = iter(args)
    for a in it:
        if a == "--extended":
            opts["extended"] = True
        elif a == "--vault":
            opts["vault"] = next(it, "")
            if not opts["vault"]:
                opts["error"] = "--vault needs a directory"
        elif a.startswith("--vault="):
            opts["vault"] = a.split("=", 1)[1]
        else:
            opts["error"] = f"unknown flag for silica-core mcp: {a}"
    return opts


def root_gate(retrieval: str):
    """The check every call runs first: the folder is a root only once
    `silica-core init` left vault.yaml in it. Until then every tool replies
    `not_initialised` and nothing is indexed. The first call that passes
    starts the retrieval warm-up, once, so a folder adopted mid-session
    serves from then on."""
    from pathlib import Path

    from silica_core.config import CONFIG
    from silica_core.kernel.vault_manifest import apply_manifest_to_config, initialised, reset_manifest_cache

    root = Path(CONFIG.vault_path or os.getcwd()).resolve()
    started = False

    def check() -> str | None:
        nonlocal started
        if not initialised(root):
            return json.dumps({"error": {"code": "not_initialised", "hint": (
                f"{root} is not a silica root: run `silica-core init` there once (in Claude Code with the "
                "plugin: /silica-init), or start the "
                "session in a folder that has vault.yaml")}, "root": str(root)})
        if not started:
            started = True
            # A folder adopted since this server started had no manifest to read then, and what it declares was
            # ignored until the next session.
            reset_manifest_cache()
            apply_manifest_to_config()
            configure_retrieval(retrieval)  # here and not at import: a folder that is not a root starts no GPU server
        return None

    return check


NOT_A_ROOT = (" This folder is not a silica root: every tool replies not_initialised until "
              "`silica-core init` runs in it (in Claude Code with the plugin: /silica-init).")


def make_server(extended: bool = False, retrieval: str = "lexical"):
    import anyio
    import anyio.lowlevel
    import mcp.types as types
    from mcp.server.lowlevel import Server

    from silica_core import core
    from silica_core.config import CONFIG

    tools = exposed_tools(extended)
    vault = str(getattr(CONFIG, "vault_path", "") or "").strip()
    gate = root_gate(retrieval)
    server = Server("silica-core", instructions=INSTRUCTIONS + (f" Root: {vault}" if vault else "")
                    + (NOT_A_ROOT if gate() else ""))  # gate() at start warms an adopted root up, as before

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        # The search-then-read loop stays loaded: Claude Code defers MCP tools
        # behind its tool search, and in the 2026-09-09 baseline Opus reached
        # for a deferred silica_search once in 24 tasks. The other three ride
        # behind the two (https://code.claude.com/docs/en/mcp#exempt-a-server-from-deferral).
        return [types.Tool(name=t.name, description=t.description,
                           inputSchema=t.json_schema()["function"]["parameters"],
                           annotations=types.ToolAnnotations(**tool_annotations(t.name)),
                           _meta={"anthropic/alwaysLoad": True} if t.name in ALWAYS_LOAD else None)  # `_meta` on the wire
                for t in tools.values()]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict[str, Any] | None) -> list[types.TextContent]:
        t = tools.get(name)
        if t is None:
            raise ValueError(f"Unknown tool: {name}")
        if (refused := gate()) is not None:
            return [types.TextContent(type="text", text=refused)]
        with core.answering():
            out = await anyio.to_thread.run_sync(lambda: t.run(**(arguments or {})))
        # A cancelled call runs to its end in its thread, and what it put in the index stays. The library has answered
        # it by then, and up to mcp 1.30.0 a second answer ended the server: this raises, and it sends none.
        await anyio.lowlevel.checkpoint_if_cancelled()
        return [types.TextContent(type="text", text=out)]

    return server


def configure_retrieval(retrieval: str):
    """`lexical` serves whatever the environment configured; `local-hybrid`
    binds a model of this machine's and starts the warm-up, so the first question
    of a session usually lands on a built index. Returns the warm-up thread.
    The notes' properties, for the hint a search carries, are gathered apart: at once
    without a warm-up, or by it once the vectors are loaded, which they would hold back
    (0.5 s became 1.3 on 5,451 notes, 2026-12-23)."""
    from silica_core import core, embeddings, models

    embeddings.set_retrieval(retrieval)
    models.use_installed(embedder=retrieval == "local-hybrid")  # before the warm-up, which waits for the embedder it finds
    if retrieval == "local-hybrid":
        return embeddings.warm_up()
    core.gather_properties_apart()
    return None


def run_mcp(extended: bool = False, retrieval: str = "lexical") -> int:
    """Serve the tools over MCP stdio. Blocks until the client hangs up."""
    try:
        import anyio
        from mcp.server.stdio import stdio_server
    except ImportError:
        print("silica-core mcp needs the [mcp] extra: uv pip install 'silica-core[mcp]'", file=sys.stderr)
        return 1
    server = make_server(extended, retrieval)
    n = len(exposed_tools(extended))

    def stop(*_: object) -> None:
        sys.stderr.flush()
        os._exit(0)

    async def _serve() -> None:
        # Python runs a signal's handler in the main thread, at its next bytecode. A loop waiting on a client that says
        # nothing has none coming, and a signal that did not interrupt that very wait was seen at the next message:
        # asyncio's own handler wakes the loop. Windows' loop refuses one, and wakes by itself.
        with contextlib.suppress(NotImplementedError):
            asyncio.get_running_loop().add_signal_handler(signal.SIGINT, stop)
        # A reply waits for a slow client here and not in its call, where a cancellation would interrupt it and, up to
        # mcp 1.30.0, end the server. No limit: there are as many as calls, and each is made already.
        replies, made = anyio.create_memory_object_stream[Any](math.inf)

        class Replies:
            """The stream's own `send` lets the loop turn once before it writes, and a cancellation in that turn ends the server too."""
            async def send(self, reply: Any) -> None:
                replies.send_nowait(reply)

            async def __aenter__(self) -> Replies:
                return self

            async def __aexit__(self, *_: object) -> None:
                replies.close()

        async def write_replies() -> None:
            async with made, write:
                async for reply in made:
                    await write.send(reply)

        async with stdio_server() as (read, write), anyio.create_task_group() as writing:
            writing.start_soon(write_replies)
            await server.run(read, cast(Any, Replies()), server.create_initialization_options())

    print(f"silica-core mcp: serving {n} tools on stdio, waiting for a client (Ctrl+C to stop)", file=sys.stderr)
    signal.signal(signal.SIGINT, stop)  # until the loop runs
    anyio.run(_serve)
    return 0
