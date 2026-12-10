#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""code_pack's `callers` and `references` scored against TypeScript's own
findReferences (scripts/ts_refs_oracle.js) on one TS/JS repository.

    NODE_PATH=~/tools/tso/node_modules node scripts/ts_refs_oracle.js ~/src/app /tmp/app.json
    SILICA_HOME=/tmp/sh uv run python scripts/bench_ts_refs.py ~/src/app /tmp/app.json --samples 10

Two numbers per run, both cross-file only, over every top-level function,
const, class, interface, type alias and enum a module exports:
- callers, per file: of the files that call or render a symbol (oracle kinds
  call and jsx), how many `callers` names, and how many of the files it
  names hold no reference at all.
- uses, per line: of the lines that call, render, read or type a symbol
  (call, jsx, value, type), how many `callers` and `references` together
  name, and how many of the lines they name are none of those.
Measured 2026-11-19 on four repositories, one held out of the tuning, uses
scored 0.993 to 0.999 recall at 0.996 to 1.000 precision. The oracle has its own blind spots
(`mod.default`, a name bound to two modules), so a miss sampled with
--samples is worth reading before it is counted against the graph.
SILICA_HOME belongs in a scratch folder: the build is in memory, but the
code lane resolves its index directory on import.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
from pathlib import Path

from silica_core.kernel.code import codegraph, codepack

USE = ("call", "jsx", "value", "type")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo", type=Path)
    ap.add_argument("oracle", type=Path)
    ap.add_argument("--samples", type=int, default=0, help="misses and false hits to print")
    args = ap.parse_args()
    root = args.repo.resolve()
    oracle = json.loads(args.oracle.read_text(encoding="utf-8"))
    graph = codegraph.build_codegraph(root)
    codepack._REF_LINES_SHOWN = 10**9  # score every line, not the display cap

    calls_into: dict[str, set[tuple[str, int, str]]] = collections.defaultdict(set)
    for src, entry in graph.files.items():
        for e in entry.get("calls", []):
            calls_into[e["target"]].add((src, e.get("line", 0), e["callee"]))

    n = collections.Counter()
    misses: list[tuple] = []
    false_hits: list[tuple] = []
    for sym in oracle:
        path, name = sym["file"], sym["name"]
        if path not in graph.files:
            continue
        refs = [r for r in sym["refs"] if r["file"] != path]
        sources = codepack._sources(graph, path, name)
        caller_lines = {(f, ln) for t in sources for f, ln, callee in calls_into[t]
                        if f != path and (callee.rsplit(".", 1)[-1] == name or callee.startswith(name + "."))}
        # callers, per file
        want_files = {r["file"] for r in refs if r["kind"] in ("call", "jsx")}
        any_files = {r["file"] for r in refs}
        got_files = {f for f, _ in caller_lines}
        n["cf_want"] += len(want_files)
        n["cf_hit"] += len(want_files & got_files)
        n["cf_got"] += len(got_files)
        n["cf_stray"] += len(got_files - any_files)
        # uses, per line
        want = {(r["file"], r["line"]) for r in refs if r["kind"] in USE}
        got = set(caller_lines)
        for f, block in codepack._references(graph, root, path, name, caller_lines):
            got |= {(f, int(m)) for m in re.findall(r"(\d+) in ", block.split(": ", 1)[1])}
        n["u_want"] += len(want)
        n["u_hit"] += len(want & got)
        n["u_got"] += len(got)
        misses += [(name, *x) for x in sorted(want - got)]
        false_hits += [(name, *x) for x in sorted(got - want)]

    def ratio(a: str, b: str) -> str:
        return f"{n[a] / n[b]:.3f}" if n[b] else "n/a"

    print(f"callers, files: {n['cf_hit']} of {n['cf_want']} calling files (recall {ratio('cf_hit', 'cf_want')}), "
          f"{n['cf_stray']} of {n['cf_got']} named files hold no reference")
    print(f"uses, lines: {n['u_hit']} of {n['u_want']} (recall {ratio('u_hit', 'u_want')}), "
          f"{n['u_hit']} of {n['u_got']} named lines are uses (precision {ratio('u_hit', 'u_got')})")
    for kind, rows in (("miss", misses), ("false", false_hits)):
        for name, f, line in rows[:args.samples]:
            try:
                text = (root / f).read_text(encoding="utf-8", errors="replace").split("\n")[line - 1].strip()
            except (OSError, IndexError):
                text = "?"
            print(f"  {kind} {name} {f}:{line} {text[:100]}")


if __name__ == "__main__":
    main()
