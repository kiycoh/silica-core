# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""`silica` — the five tools of TOOLS.md as subcommands, plus the server and
the maintenance commands. Every tool subcommand prints the tool's JSON reply
and exits 1 when the reply carries `error`."""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
from pathlib import Path


def _bind_root(vault: str) -> Path:
    """The root is the folder Silica runs in unless --vault or SILICA_VAULT
    (exported) says otherwise. Bound before any module reads CONFIG."""
    from silica_core.config import CONFIG

    root = Path(vault or os.environ.get("SILICA_VAULT", "") or os.getcwd()).resolve()
    if not root.is_dir():
        sys.exit(f"silica: {root} is not a folder")
    os.environ["SILICA_VAULT"] = str(root)
    CONFIG.vault_path = str(root)
    from silica_core.kernel.vault_manifest import apply_manifest_to_config
    apply_manifest_to_config()
    return root


def _emit(result: dict) -> int:
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 1 if isinstance(result, dict) and "error" in result else 0


def _size(n: int | None) -> str:
    if n is None:
        return "size unknown"
    for unit, scale in (("GiB", 1 << 30), ("MiB", 1 << 20), ("KiB", 1 << 10)):
        if n >= scale:
            return f"{n / scale:.2f} {unit}"
    return f"{n} B"


def _print_prune(plan: dict, removing: bool) -> None:
    """`index --prune` for a person: every folder it removes one a line,
    the folders it leaves as counts and why, then what it frees."""
    def total(rows: list[dict]) -> str:
        unknown = sum(r["bytes"] is None for r in rows)
        return _size(sum(r["bytes"] or 0 for r in rows)) + (f", {unknown} of unknown size" if unknown else "")

    def line(r: dict) -> str:
        days = "age unknown" if r["days"] is None else f"{r['days']:.1f} days"
        return f"{r['name']}  {r['root'] or '(no marker)'}  {_size(r['bytes'])}  {days}"

    def rows(title: str, key: str, why: str) -> None:
        print(f"  {title}: {len(plan[key])} folders ({total(plan[key])}), {why}")

    by_root = sorted(plan["remove"], key=lambda r: r["root"] or "")
    print(f"index home: {plan['home']}")
    print(f"kept: {len(plan['kept'])} folders whose root is there ({total(plan['kept'])})")
    print(f"{'removing' if removing else 'would remove'}: {len(by_root)} folders ({total(by_root)})")
    for r in by_root:
        print(f"  {line(r)}")
    print("left alone:")
    rows("unreachable", "unreachable", "the root may be on a disk that is away: the nearest thing there "
         "is a mount base, an empty folder or a dangling link")
    for r in sorted(plan["unreachable"], key=lambda r: r["root"]):
        print(f"    {line(r)}")
    rows("unmarked", "unmarked", "no marker names this folder's own root: they gain one the next time "
         "their root is built")
    rows("busy", "busy", "a process holds a lock in it")
    rows("this root", "this_root", "the folder of the root this runs in")
    print(f"  not an index folder: {plan['other']} entries, untouched")
    if not removing:
        print(f"would free: {total(by_root)}")
        print("nothing was removed: --yes removes the folders listed under 'would remove'")
        return
    print(f"removed: {len(plan['removed'])} folders, freed {total(plan['removed'])}")
    for r in plan["failed"]:
        print(f"could not remove: {r['name']}  {r['root'] or '(no marker)'}  {r['error']}")


def _asked(question: str) -> bool:
    if not sys.stdin.isatty():
        print("not a terminal, so nobody can answer: --yes downloads without asking")
        return False
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _parser() -> argparse.ArgumentParser:
    from silica_core._version import __version__

    p = argparse.ArgumentParser(prog="silica-core", description="Non-LLM retrieval tools for agent harnesses (see TOOLS.md).")
    p.add_argument("--vault", default="", metavar="DIR", help="root folder (default: the folder you run in)")
    # %(prog)s, not a literal: the ADR-0067 rename changed prog above and left
    # this line printing "silica", the harness's command.
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("files", help="inventory and index state")
    s.add_argument("--folder", default="")
    s.add_argument("--status", default="", choices=["", "indexed", "changed", "excluded", "failed", "unconverted"])
    s.add_argument("--limit", type=int, default=200)
    s.add_argument("--cursor", default="")
    s.add_argument("--since", default="", metavar="ISO", help="only files modified after this time")

    s = sub.add_parser("search", help="ranked passages")
    s.add_argument("query")
    s.add_argument("--folder", default="")
    s.add_argument("-k", type=int, default=5)
    s.add_argument("--per-doc", type=int, help="max sections per document (default 2, and half of -k for a PDF)")
    s.add_argument("--width", type=int, default=600)
    s.add_argument("--exclude", action="append", default=[], metavar="PATH",
                   help="a path already read; its document leaves the ranking (repeatable)")
    s.add_argument("--also", action="append", default=[], metavar="QUERY",
                   help="another query group, ranked on its own and fused with the first by rank")

    s = sub.add_parser("read", help="a located slice of one file")
    s.add_argument("path")
    s.add_argument("--start", type=int, default=1)
    s.add_argument("--end", type=int, default=0)
    s.add_argument("--section", default="")
    s.add_argument("--max-chars", type=int, default=16000)
    s.add_argument("--expect-version", default="")

    s = sub.add_parser("code-pack", help="AST context pack for one source file")
    s.add_argument("target")
    s.add_argument("--budget", type=int, default=24000)
    s.add_argument("--sections", default="", help="comma-separated: hierarchy,callers,references,neighborhood,external,importers")

    s = sub.add_parser("write-note", help="write one note atomically and lint it")
    s.add_argument("path")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--body", default=None)
    g.add_argument("--body-file", default=None, help="read the body from this file ('-' = stdin)")
    s.add_argument("--frontmatter", default="", help="JSON object")
    s.add_argument("--expect-version", default="")
    s.add_argument("--create-only", action="store_true")

    s = sub.add_parser("index", help="build or refresh the index")
    s.add_argument("--rebuild", action="store_true")
    s.add_argument("--embed", action="store_true", help="also embed the sections (embeddings extension)")
    s.add_argument("--allow-remote", action="store_true",
                   help="let the sections leave this machine for the endpoint's host, once and remembered")
    s.add_argument("--prune", action="store_true",
                   help="list the index folders whose root folder is gone; builds nothing, deletes nothing")
    s.add_argument("--yes", action="store_true", help="with --prune: remove the folders the listing shows")
    s.add_argument("--json", action="store_true", help="with --prune: the listing as JSON")

    sub.add_parser("repl", help="the optional agent loop over the same tools (needs SILICA_MODEL)")

    s = sub.add_parser("mcp", help="serve the tools over stdio MCP")
    s.add_argument("--extended", action="store_true", help="also serve the wikilink tools")
    s.add_argument("--retrieval", choices=("lexical", "local-hybrid"), default="lexical",
                   help="local-hybrid: index and vectors built in the background at start, with the models of `models install` "
                        "in a folder of documents and a static one in a folder of code (needs [dense]); "
                        "lexical: BM25 plus whatever SILICA_EMBEDDING_* names")

    s = sub.add_parser("doctor", help="check this install and this root")
    s.add_argument("--json", action="store_true")

    sub.add_parser("init", help="adopt this folder: ignore file, write_dir, first index")

    s = sub.add_parser("models", help="install the local embedder and reranker (an NVIDIA GPU, or an Apple Silicon Mac)")
    s.add_argument("action", choices=("install",))
    s.add_argument("--yes", action="store_true", help="download without asking")
    s.add_argument("--device", default="", metavar="NAME", help="the card by llama.cpp's name, e.g. Vulkan0 (default: the NVIDIA one, or the Mac's)")

    s = sub.add_parser("setup", help="register the MCP server in a client")
    s.add_argument("client", nargs="?", default="", metavar="CLIENT",
                   help="claude, codex, cursor, zed, goose, … — `silica-core setup --list` names them all")
    s.add_argument("--list", dest="list_clients", action="store_true", help="every harness this knows how to wire up")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--from", dest="from_spec", default="", metavar="SPEC", help="what uvx installs instead of the release, e.g. '/path/to/checkout[mcp,dense]'")
    s.add_argument("--config", default="", help="client config file to write instead of the default")

    sub.add_parser("connect", help="bridge to the Obsidian desktop app")

    s = sub.add_parser("import", help="extract text from a PDF or office file into a .md beside it")
    s.add_argument("path")

    s = sub.add_parser("update", help="self-update")
    s.add_argument("--check", action="store_true")
    return p


CUTTING_PROCESSES = 4  # eight cut laravel-framework in 1.9 s, four in 2.4, and hold half the memory (2026-12-22)


def main(argv: list[str] | None = None) -> int:
    # Windows hands a piped stdout the console code page, and the first note
    # with an arrow or a CJK character then dies inside print. Every reply
    # here is UTF-8; the MCP transport writes its own bytes and is unaffected.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    p = _parser()
    a = p.parse_args(argv)
    if not a.cmd:
        p.print_help()
        return 0
    if a.cmd == "update":
        from silica_core.update import update as run_update
        return run_update(check_only=a.check)
    if a.cmd == "models":
        from silica_core import models
        return models.install(ask=(lambda question: True) if a.yes else _asked, device=a.device)
    root = _bind_root(a.vault)
    import silica_core.core as core
    if argv is None:  # the process is this command's own; a caller that passes the words has a file of its own, which each new process would run
        core.cutting_processes = CUTTING_PROCESSES

    if a.cmd == "files":
        return _emit(core.files(folder=a.folder, status=a.status, limit=a.limit, cursor=a.cursor, since=a.since))
    if a.cmd == "search":
        return _emit(core.search(a.query, folder=a.folder, k=a.k, per_doc=a.per_doc, width=a.width,
                                 queries=a.also, exclude=a.exclude or None))
    if a.cmd == "read":
        return _emit(core.read(a.path, start=a.start, end=a.end, section=a.section,
                               max_chars=a.max_chars, expect_version=a.expect_version))
    if a.cmd == "code-pack":
        secs = [x.strip() for x in a.sections.split(",") if x.strip()] or None
        return _emit(core.code_pack(a.target, budget_chars=a.budget, sections=secs))
    if a.cmd == "write-note":
        if a.body_file is not None:
            body = sys.stdin.read() if a.body_file == "-" else Path(a.body_file).read_text(encoding="utf-8")
        else:
            body = a.body
        fm = json.loads(a.frontmatter) if a.frontmatter else None
        return _emit(core.write_note(a.path, body, frontmatter=fm, expect_version=a.expect_version,
                                     create_only=a.create_only))
    if a.cmd == "index" and a.prune:
        if a.rebuild or a.embed or a.allow_remote:
            p.error("--prune goes alone: it removes index folders and builds none")
        plan = core.prune_index(remove=a.yes)
        if a.json:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        else:
            _print_prune(plan, a.yes)
        return 1 if plan["failed"] else 0
    if a.cmd == "index":
        if a.yes or a.json:
            p.error("--yes and --json go with --prune")
        built = core.build_index(rebuild=a.rebuild, embed=a.embed, allow_remote=a.allow_remote)
        if a.embed and "error" not in built:
            from silica_core import embeddings
            embeddings.fetch_code_words()
        return _emit(built)
    if a.cmd == "repl":
        from silica_core.repl import main as repl_main
        return repl_main()
    if a.cmd == "mcp":
        import logging

        from silica_core.ui.mcp import run_mcp
        logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
        return run_mcp(extended=a.extended, retrieval=a.retrieval)
    if a.cmd == "doctor":
        from silica_core.config import CONFIG
        from silica_core.onboarding import checks
        results = checks.run_checks(CONFIG)
        if a.json:
            print(json.dumps(checks.report_payload(results), ensure_ascii=False, indent=2))
        else:
            checks.render_report(results)
        return checks.exit_code(results)
    if a.cmd == "init":
        from silica_core.onboarding.adopt import declare_write_dir, mark_root, seed_silicaignore
        ignore = seed_silicaignore(root)
        declared = declare_write_dir(root)
        mark_root(root)  # a root from here on: the MCP server serves only those
        built = core.build_index(rebuild=True)
        if "error" in built:
            return _emit(built)
        return _emit({"root": str(root), "silicaignore": str(ignore) if ignore else None,
                      "write_dir": declared, "index": built["index"], "docs": built["docs"],
                      "next": "silica-core setup <client> registers the MCP server; silica-core setup --list names every harness"})
    if a.cmd == "setup":
        from silica_core.onboarding.setup_client import run_setup
        return run_setup(([a.client] if a.client else []) + (["--list"] if a.list_clients else []) + (["--dry-run"] if a.dry_run else []) + (["--from", a.from_spec] if a.from_spec else []) + (["--config", a.config] if a.config else []))
    if a.cmd == "connect":
        from silica_core.ui.connect import run_connect
        return run_connect()
    if a.cmd == "import":
        from silica_core.sources.convert import convert
        try:
            rel = core._rel(a.path)
        except ValueError as e:
            return _emit(core._error("out_of_root", str(e)))
        try:
            notes = convert(str(root / rel), str((root / rel).parent), beside=True)
        except Exception as e:  # converter errors are the reply, not a traceback
            return _emit(core._error("bad_argument", str(e)))
        done = {"root": str(root), "source": rel, "notes": notes,
                "next": f"silica_read({rel!r}) now serves {notes[0]} and reports source_state"}
        if unread := core._noted_unread((root / notes[0]).read_text(encoding="utf-8")):
            done |= {"unread_pages": unread,
                     "next": f"p. {unread}: a scan or a drawing with no text, not in {notes[0]}; with mineru installed, "
                             f"`SILICA_PDF_PROVIDER=mineru silica-core import {rel}` reads them"}
        return _emit(done)
    p.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
