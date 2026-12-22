# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""codeast.base — dataclasses, extension map, dispatch, shared helpers.

Deterministic, in-process, LLM-free. Extracts ONLY the skeleton: imports,
classes, function/method signatures, first docstring line. The parsimony
line is hard: no call-graph, no scope resolution, no MRO — that is deep
structural machinery (see ADR-0011's dormant external seam).

Grammars come from tree-sitter-language-pack (one package, no postinstall
compilation). Language detection is extension-based, but
limited to languages this extractor actually supports.

NOTE: tree-sitter >= 0.23 uses a method-call API — node.type, node.start_byte,
etc. are methods, not properties. All internal helpers use that calling convention.
"""
from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field
from pathlib import Path

_CALL_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")

EXTENSION_MAP: dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".java": "java",
    ".c": "c",
    ".h": "cpp",   # pragmatic superset for skeleton purposes
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".hxx": "cpp",
    ".toml": "toml",
    ".html": "html",
    ".css": "css",
}

# Presence-only languages: files enter the graph (co-change edges, folder
# structure) with zero extraction. "No structure" is true, not a failure.
BARE_LANGUAGES: frozenset[str] = frozenset({"toml", "html", "css"})


@dataclass(frozen=True)
class Symbol:
    kind: str        # "class" | "function" | "method"
    name: str
    signature: str   # declaration line, whitespace-collapsed
    doc: str = ""    # first docstring line ("" when absent)
    parent: str = "" # enclosing class name for methods
    doc_full: str = ""  # whole docstring, per-line stripped ("" when absent)
    decorators: list[str] = field(default_factory=list)  # names, '@' and call args stripped
    line: int = 0      # first line of the declaration, decorators included (1-based; 0 = unknown)
    end_line: int = 0  # last line of the declaration, inclusive


@dataclass(frozen=True)
class Call:
    name: str    # called name as written, dotted allowed ("x.f")
    parent: str  # enclosing top-level symbol ("" at module level)
    line: int = 0  # the call site's line (1-based; 0 = unknown); the first one when deduped


@dataclass(frozen=True)
class ModuleSkeleton:
    path: str                  # repo-relative source path
    language: str              # EXTENSION_MAP value
    imports: list[str] = field(default_factory=list)   # module strings, duplicates possible
    deferred_imports: list[str] = field(default_factory=list)  # nested (function-local, guarded)
    symbols: list[Symbol] = field(default_factory=list)  # document order
    parse_error: bool = False  # tree-sitter setup failed — consumers must not read "empty" as "no structure"
    module_doc: str = ""                                   # module-level docstring, whole
    module_comments: list[str] = field(default_factory=list)  # top-level comment blocks
    dunder_all: list[str] | None = None  # literal __all__, or None (absent / dynamic)
    calls: list[Call] = field(default_factory=list)  # call sites, deduped by (name, parent)
    import_aliases: dict[str, str] = field(default_factory=dict)  # alias -> real dotted name
    # TS/JS: local name -> the name it imports ("*" a namespace, "default"),
    # same keys as import_aliases; what makes a renamed import a use of its source
    import_names: dict[str, str] = field(default_factory=dict)
    # TS/JS: the specifiers of `export * from`, a facade that names nothing
    star_exports: list[str] = field(default_factory=list)
    has_main_guard: bool = False  # `if __name__ == "__main__"` present


def language_for(path: str | Path) -> str | None:
    """Map a file path to a supported language, or None."""
    return EXTENSION_MAP.get(Path(path).suffix.lower())


# Source whose definitions are named and located (codeast.definitions) with no
# walker of its own: units and outlines, no imports and no calls, so no graph.
DEFINITION_LANGUAGES: dict[str, str] = {
    ".go": "go", ".rs": "rust", ".rb": "ruby", ".php": "php", ".kt": "kotlin", ".kts": "kotlin",
    ".swift": "swift", ".scala": "scala", ".sh": "bash", ".bash": "bash", ".lua": "lua", ".cs": "csharp",
    ".ex": "elixir", ".exs": "elixir", ".hs": "haskell", ".zig": "zig",
}
# What the code lane reads beside them, in 80-line windows: source no parser
# here applies to, and the config and data files that only mean something
# beside code.
_WINDOWED_SOURCE = frozenset({".sql", ".dart", ".jl", ".r", ".pl", ".pm", ".clj", ".cljs", ".cljc", ".erl", ".ml",
                              ".mli", ".fs", ".m", ".groovy", ".vue", ".svelte"})
_CONFIG_AND_DATA = frozenset({".cfg", ".ini", ".yaml", ".yml", ".toml", ".json"})
CODE_MAX_BYTES = 512 * 1024  # a lockfile, a minified bundle, a fixture dump: not read


def _suffix(rel: str) -> str:
    name = rel.rsplit("/", 1)[-1]
    return name[name.rfind("."):].lower() if "." in name else ""


def is_source(rel: str) -> bool:
    """A file of this name is somebody's program, in a language the code lane reads."""
    suffix = _suffix(rel)
    return (suffix in _WINDOWED_SOURCE or suffix in DEFINITION_LANGUAGES
            or EXTENSION_MAP.get(suffix) not in (None, *BARE_LANGUAGES))


@functools.lru_cache(maxsize=65_536)  # a search asks once a unit: 110,000 times on 35,000 of them
def read_as_code(rel: str) -> bool:
    """Whether the code lane, when it is on, reads a file of this name."""
    return is_source(rel) or _suffix(rel) in _CONFIG_AND_DATA


def grammar_for(language: str, path: str) -> str:
    """The tree-sitter grammar for a file. `.tsx` keeps the language name
    "typescript" (one walker, one family) but needs the tsx grammar: the plain
    one reads JSX as syntax errors, and measured 2026-11-19 on two React repos
    it broke 218 of 227 .tsx files: 1,942 phantom constants and 176 phantom
    functions in the skeleton, while 434 real functions (and 96 constants, 25
    types) declared after the first JSX went missing."""
    return "tsx" if language == "typescript" and path.lower().endswith(".tsx") else language


def extract_skeleton(source: str, language: str, path: str = "") -> ModuleSkeleton:
    """Parse `source` and return its shallow skeleton. Never raises: any
    parser failure degrades to an empty skeleton (tree-sitter itself is
    error-tolerant, so partial sources still yield partial skeletons)."""
    if language in BARE_LANGUAGES:
        return ModuleSkeleton(path=path, language=language)
    # The walk belongs INSIDE the guard, not just the parser setup: every
    # walker recurses once per AST level with no depth cap, so one deep tree
    # (a left-nested chain, e.g. the tracked minified bundles under
    # silica_core/ui/web/static/) raises RecursionError. Escaping here takes the
    # whole code lane down (build_codegraph, /wiki, /impact, /stale) instead
    # of marking one file, since _file_entry only catches OSError.
    try:
        from tree_sitter_language_pack import get_parser
        # One encode, and the parser stays named while the nodes are read.
        src = source.encode("utf-8")
        parser = get_parser(grammar_for(language, path))
        tree = parser.parse(src)
        imports: list[str] = []
        symbols: list[Symbol] = []
        root = tree.root_node
        module_doc: str = ""
        module_comments: list[str] = []
        dunder_all: list[str] | None = None
        calls: list[Call] = []
        aliases: dict[str, str] = {}
        deferred: list[str] = []
        has_main_guard = False
        if language == "java":
            from silica_core.kernel.code.codeast import java as _java
            return _java.extract(root, src, path=path, language=language)
        if language in ("c", "cpp"):
            from silica_core.kernel.code.codeast import c as _c
            return _c.extract(root, src, path=path, language=language)
        if language == "python":
            from silica_core.kernel.code.codeast import python as _py
            for i in range(root.named_child_count):
                _py._py_extract(root.named_child(i), src, imports, symbols, aliases=aliases)
            module_doc, module_comments = _py._py_module_docs(root, src)
            dunder_all = _py._py_dunder_all(root, src)
            calls = _py._py_calls(root, src)
            deferred = _py._py_deferred_imports(root, src, aliases)
            has_main_guard = _py._py_has_main_guard(root, src)
        else:
            from silica_core.kernel.code.codeast import ts as _ts
            return _ts.extract(root, src, path=path, language=language)
    except Exception:
        return ModuleSkeleton(path=path, language=language, parse_error=True)
    return ModuleSkeleton(path=path, language=language, imports=imports,
                          deferred_imports=deferred,
                          symbols=symbols, module_doc=module_doc,
                          module_comments=module_comments, dunder_all=dunder_all,
                          calls=calls, import_aliases=aliases,
                          has_main_guard=has_main_guard)


# ---------------------------------------------------------------------------
# helpers shared by the per-language walkers
# ---------------------------------------------------------------------------

def _text(node, src: bytes) -> str:
    return src[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _signature(node, src: bytes) -> str:
    """Declaration text up to (excluding) the body, whitespace-collapsed."""
    body = node.child_by_field_name("body")
    end = body.start_byte if body is not None else node.end_byte
    sig = src[node.start_byte:end].decode("utf-8", errors="replace")
    return " ".join(sig.split()).rstrip(":")


_LICENCE_LINE = re.compile(r"^(SPDX-[\w-]+:|Copyright\b|All rights reserved)", re.I)
_RULE_CHARS = set("-=_*#~+ ")


def clean_comment_block(block: str) -> str:
    """Comment block with licence headers and rule-only lines removed; "" when
    nothing survives. The header repeats once per file and the rules frame a
    title without adding to it, so both are pure cost in a digest."""
    kept = [line for line in block.splitlines()
            if (s := line.strip())
            and not _LICENCE_LINE.match(s)
            and (set(s) - _RULE_CHARS)]
    return "\n".join(kept).strip()


def _block_comment_text(node, src: bytes) -> str:
    """Block comment body: /** */ (or /*! */) delimiters and per-line '*'
    gutters stripped — shared by the Java and C/C++ doc-comment paths."""
    text = _text(node, src).strip()
    if text.startswith("/*"):
        text = text[2:]
        if text.endswith("*/"):
            text = text[:-2]
        text = text.lstrip("*!")
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("*"):
            line = line[1:].strip()
        lines.append(line)
    return "\n".join(lines).strip()


# ---------------------------------------------------------------------------
# structural diff (COSMETIC vs STRUCTURAL, spec-code-lane §2)
# ---------------------------------------------------------------------------

def diff_skeletons(old: ModuleSkeleton, new: ModuleSkeleton) -> list[str]:
    """Structural differences old→new, one human-readable line each; empty
    list = same shape. Compares import sets, symbol sets (kind, name, parent)
    and whitespace-collapsed signatures — the COSMETIC/STRUCTURAL verdict
    for git-native staleness classification."""
    out: list[str] = []
    # deferred imports count: a cycle-break refactor changes the dependency
    # graph the wiki narrates, so it is structural, not cosmetic
    old_imp = set(old.imports) | set(old.deferred_imports)
    new_imp = set(new.imports) | set(new.deferred_imports)
    out.extend(f"+ import {m}" for m in sorted(new_imp - old_imp))
    out.extend(f"- import {m}" for m in sorted(old_imp - new_imp))

    def _key(s: Symbol) -> tuple[str, str, str]:
        return (s.kind, s.name, s.parent)

    def _label(k: tuple[str, str, str]) -> str:
        kind, name, parent = k
        return f"{kind} {parent + '.' if parent else ''}{name}"

    def _qual(k: tuple[str, str, str]) -> str:
        _, name, parent = k
        return f"{parent + '.' if parent else ''}{name}"

    old_syms = {_key(s): s for s in old.symbols}
    new_syms = {_key(s): s for s in new.symbols}
    out.extend(f"+ {_label(k)}" for k in sorted(new_syms.keys() - old_syms.keys()))
    out.extend(f"- {_label(k)}" for k in sorted(old_syms.keys() - new_syms.keys()))
    for k in sorted(old_syms.keys() & new_syms.keys()):
        if old_syms[k].signature != new_syms[k].signature:
            out.append(f"signature changed: {_qual(k)}")
    return out
