# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""The definitions of a source file in the languages with no walker of their
own: which nodes of the tree-sitter grammar define something, and the few
places where a language keeps the name or the owner elsewhere. Names and lines
only: imports and calls, which the code graph needs, are the walkers'."""
from __future__ import annotations

import os
import re

from silica_core.kernel.code.codeast.base import DEFINITION_LANGUAGES, Symbol

# What holds other definitions; its name goes in front of theirs.
_SCOPES: dict[str, frozenset[str]] = {
    "go": frozenset({"type_spec", "type_alias"}),
    "rust": frozenset({"struct_item", "enum_item", "union_item", "trait_item", "impl_item", "mod_item"}),
    "ruby": frozenset({"module", "class"}),
    "php": frozenset({"class_declaration", "interface_declaration", "trait_declaration", "enum_declaration"}),
    "kotlin": frozenset({"class_declaration", "object_declaration"}),
    "swift": frozenset({"class_declaration", "protocol_declaration"}),
    "scala": frozenset({"class_definition", "object_definition", "trait_definition", "enum_definition"}),
    "csharp": frozenset({"class_declaration", "interface_declaration", "struct_declaration", "record_declaration",
                         "enum_declaration"}),
}
# What is read whole: a function defined inside another stays the outer one's.
_LEAVES: dict[str, frozenset[str]] = {
    "go": frozenset({"function_declaration", "method_declaration"}),
    "rust": frozenset({"function_item", "function_signature_item", "macro_definition"}),
    "ruby": frozenset({"method", "singleton_method"}),
    "php": frozenset({"method_declaration", "function_definition"}),
    "kotlin": frozenset({"function_declaration", "type_alias"}),
    "swift": frozenset({"function_declaration", "protocol_function_declaration", "init_declaration"}),
    "scala": frozenset({"function_definition", "function_declaration"}),
    "bash": frozenset({"function_definition"}),
    "lua": frozenset({"function_declaration", "assignment_statement"}),
    "csharp": frozenset({"method_declaration", "constructor_declaration", "property_declaration",
                         "delegate_declaration"}),
    "haskell": frozenset({"data_type", "newtype", "type_synomym", "class", "instance", "signature", "function", "bind"}),
}
_NAME_NODES = frozenset({"simple_identifier", "type_identifier", "identifier", "IDENTIFIER"})
_ELIXIR_SCOPES = frozenset({"defmodule", "defprotocol", "defimpl"})
_ELIXIR_LEAVES = frozenset({"def", "defp", "defmacro", "defmacrop", "defguard", "defguardp", "defdelegate"})
# Several clauses in a row, the signature above them included, are one function.
_CLAUSES = frozenset({"haskell", "elixir"})


# The parsers come from the network once: where it does not answer (over 70 s,
# 2026-12-25), one wait is enough for this process, not one a file. Kept with
# whether the disk held the parser then: once another process has downloaded it,
# it is tried again, and one that does not load is not.
_UNAVAILABLE: dict[str, bool] = {}


def on_disk(grammar: str) -> bool:
    """Whether its parser can be had with no network: 0.01 ms, a listing of the pack's folder."""
    try:
        from tree_sitter_language_pack import downloaded_languages
        return grammar in downloaded_languages()
    except Exception:  # no pack, or its folder cannot be read: then it has no parser to give either
        return False


def has_parser(grammar: str) -> bool:
    """Whether its parser can be had, downloaded now if need be."""
    if grammar in _UNAVAILABLE and _UNAVAILABLE[grammar] == on_disk(grammar):
        return False
    try:
        from tree_sitter_language_pack import get_parser
        get_parser(grammar)
    except Exception:
        _UNAVAILABLE[grammar] = on_disk(grammar)
        return False
    return True


def definitions(rel: str, source: str) -> list[Symbol]:
    """Every definition in document order, `parent` the dotted names around
    it. [] when no grammar applies or it cannot be had: the caller cuts the
    file in windows, as it does for a language nothing here knows."""
    language = DEFINITION_LANGUAGES.get(os.path.splitext(rel)[1].lower())
    if language is None:
        return []
    if not has_parser(language):
        return []
    try:
        from tree_sitter_language_pack import get_parser
        parser = get_parser(language)
        # The tree stays named while its nodes are read
        tree = parser.parse(source.encode("utf-8"))
        return _walk(tree.root_node, language)
    except Exception:
        return []


def _walk(root, language: str) -> list[Symbol]:
    out: list[Symbol] = []
    stack = [(root, "")]  # not recursion: a long chain of operators is a level each
    while stack:
        node, around = stack.pop()
        found = _definition(node, language) if node.is_named else None
        if found:
            name, scope = found
            if "." in name and language != "elixir":  # written with its owner: `function M.go()`, `func (r *R) Get()`
                around, name = ".".join(filter(None, (around, name.rpartition(".")[0]))), name.rpartition(".")[2]
            line = node.start_point.row + 1
            # by its text: a grammar that ends on indentation ends a node on the line of the next
            end_line = line + node.text.rstrip().count(b"\n")
            last = out[-1] if out else None
            if language in _CLAUSES and last and (last.parent, last.name) == (around, name):
                out[-1] = Symbol(last.kind, name, "", parent=around, line=last.line, end_line=end_line)
            else:
                out.append(Symbol("class" if scope else "method" if around else "function", name, "",
                                  parent=around, line=line, end_line=end_line))
            if not scope:
                continue
            around = f"{around}.{name}" if around else name
        stack.extend((child, around) for child in reversed(node.children))
    return out


def _definition(node, language: str) -> tuple[str, bool] | None:
    """(name, whether it holds definitions of its own) of a node that defines something."""
    if language == "elixir":
        return _elixir(node)
    if language == "zig":
        return _zig(node)
    scope = node.type in _SCOPES.get(language, ())
    if not scope and node.type not in _LEAVES.get(language, ()):
        return None
    named = node.child_by_field_name("type" if node.type == "impl_item" else "name")
    name = _text(named) if named is not None else _first_name(node)
    if language == "go" and (receiver := node.child_by_field_name("receiver")) is not None:
        if owner := re.search(r"\*?\s*(\w+)\s*(?:\[[^\]]*\])?\s*\)$", _text(receiver)):
            name = f"{owner[1]}.{name}"
    elif language == "rust":
        name = re.sub(r"^&(?:'\w+\s+)?(?:mut\s+)?", "", name).partition("<")[0].rpartition("::")[2]
    elif language == "lua":
        if node.type == "assignment_statement":  # `M.go = function() … end` is one, any other assignment none
            values = next((c for c in node.children if c.type == "expression_list"), None)
            targets = next((c for c in node.children if c.type == "variable_list"), None)
            if values is None or targets is None or [c.type for c in values.named_children] != ["function_definition"]:
                return None
            name = _text(targets)
        name = name.replace(":", ".")
    elif language == "swift" and node.type == "init_declaration":
        name = "init"
    elif node.type == "instance" and (types := node.child_by_field_name("patterns")) is not None:
        name = f"{name} {_text(types)}"
    return (name, scope) if name else None


def _elixir(node) -> tuple[str, bool] | None:
    target = node.child_by_field_name("target") if node.type == "call" else None
    if target is None or _text(target) not in _ELIXIR_SCOPES | _ELIXIR_LEAVES:
        return None
    arguments = next((c for c in node.children if c.type == "arguments"), None)
    # `go(x) when x > 0`, `go(x)`, `go`: the name is what comes first
    name = re.match(r"[\w.]+[?!]?", _text(arguments)) if arguments is not None else None
    return (name[0], _text(target) in _ELIXIR_SCOPES) if name else None


def _zig(node) -> tuple[str, bool] | None:
    """A function, or a constant that is a type. A generic type is a function
    returning one, so what a function holds is looked into as well."""
    if node.type != "Decl":
        return None
    for child in node.children:
        if child.type == "FnProto" or (child.type == "VarDecl" and re.search(
                r"=\s*(?:extern\s+|packed\s+)?(?:struct|enum|union|opaque)\b", _text(child))):
            return (name, True) if (name := _first_name(child)) else None
    return None


def _first_name(node) -> str:
    return next((_text(c) for c in node.children if c.type in _NAME_NODES), "")


def _text(node) -> str:
    return node.text.decode("utf-8", errors="replace")
