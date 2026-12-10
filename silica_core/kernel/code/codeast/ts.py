# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""codeast.ts — TypeScript / JavaScript skeleton walker.

Parity with the Python and Java lanes: JSDoc, module comments, call sites,
import aliases and the exported-name set. Without them a TS repo got
signatures and nothing else — no prose to ground the wiki on, no call edges,
so no flow sketches, no collaborator call weights and no entry points.
"""
from __future__ import annotations

import re

from silica_core.kernel.code.codeast.base import (
    _CALL_NAME, Call, ModuleSkeleton, Symbol, _block_comment_text, _signature,
    _text, clean_comment_block,
)

_COMMENT_CAP_LINES = 40  # per file, mirrors the Python lane


def _doc(node, src: bytes) -> str:
    """JSDoc/block comment immediately above `node`, "" when absent. Comments
    are siblings in this grammar, so adjacency is the only attachment rule."""
    prev = node.prev_named_sibling
    if prev is None or prev.type != "comment":
        return ""
    text = _text(prev, src)
    if text.startswith("/*"):
        return _block_comment_text(prev, src)
    return clean_comment_block(text.lstrip("/").strip())


def _first_line(doc: str) -> str:
    return doc.splitlines()[0].strip() if doc else ""


def _import_names(node, src: bytes, aliases: dict[str, str], module: str,
                  names: dict[str, str]) -> None:
    """Local name -> module specifier for every binding an import introduces,
    and local name -> the name it imports in `names`: "*" for a namespace,
    "default" for a default import. A renamed import (`{a as b}`) is called as
    `b` and is a use of `a`; without `names` the graph filed its calls under
    `b`, a name the target does not have."""
    for i in range(node.named_child_count):
        clause = node.named_child(i)
        if clause.type != "import_clause":
            continue
        for j in range(clause.named_child_count):
            spec = clause.named_child(j)
            if spec.type == "identifier":                      # default import
                aliases[_text(spec, src)] = module
                names[_text(spec, src)] = "default"
            elif spec.type == "namespace_import":              # * as ns
                for k in range(spec.named_child_count):
                    if spec.named_child(k).type == "identifier":
                        aliases[_text(spec.named_child(k), src)] = module
                        names[_text(spec.named_child(k), src)] = "*"
            elif spec.type == "named_imports":
                for k in range(spec.named_child_count):
                    item = spec.named_child(k)
                    if item.type != "import_specifier":
                        continue
                    name = item.child_by_field_name("name")
                    local = item.child_by_field_name("alias") or name
                    if local is not None and name is not None:
                        aliases[_text(local, src)] = module
                        names[_text(local, src)] = _text(name, src)


def _export_names(node, src: bytes, aliases: dict[str, str] | None,
                  exported: list[str] | None, module: str) -> None:
    """Names that `export {a} from './m'` puts on this module's surface. They
    have no definition here, so the alias table is the only thing that can tell
    codegraph where they live; `export * from` names nothing and stays a plain
    import edge."""
    for i in range(node.named_child_count):
        clause = node.named_child(i)
        locals_: list = []
        if clause.type == "namespace_export":                   # * as ns
            locals_ = [c for k in range(clause.named_child_count)
                       if (c := clause.named_child(k)).type == "identifier"]
        elif clause.type == "export_clause":
            for k in range(clause.named_child_count):
                spec = clause.named_child(k)
                if spec.type == "export_specifier":
                    local = spec.child_by_field_name("alias") or \
                        spec.child_by_field_name("name")
                    if local is not None:
                        locals_.append(local)
        for n in locals_:
            name = _text(n, src)
            if exported is not None:
                exported.append(name)
            if aliases is not None:
                aliases.setdefault(name, module)


def _calls(root, src: bytes) -> list[Call]:
    """Every call site's spelled name, tagged with its top-level container."""
    out: dict[tuple[str, str], int] = {}

    def walk(node, parent: str) -> None:
        if node.type in ("call_expression", "new_expression"):
            fn = node.child_by_field_name("function") or \
                node.child_by_field_name("constructor")
            if fn is not None:
                text = _text(fn, src)
                if _CALL_NAME.match(text):
                    out.setdefault((text, parent), node.start_point[0] + 1)
        elif node.type in ("jsx_opening_element", "jsx_self_closing_element"):
            # `<Panel />` is how a component is called: without it a React
            # component had no caller at all. Lowercase tags are DOM elements.
            tag = node.child_by_field_name("name")
            text = _text(tag, src) if tag is not None else ""
            if text[:1].isupper() and _CALL_NAME.match(text):
                out.setdefault((text, parent), node.start_point[0] + 1)
        for i in range(node.named_child_count):
            walk(node.named_child(i), parent)

    for i in range(root.named_child_count):
        node = root.named_child(i)
        target = node
        if node.type == "export_statement":
            target = node.child_by_field_name("declaration") or node
        name = ""
        if target.type in ("function_declaration", "class_declaration",
                           "abstract_class_declaration"):
            n = target.child_by_field_name("name")
            name = _text(n, src) if n is not None else ""
        elif target.type == "lexical_declaration":
            for j in range(target.named_child_count):
                dec = target.named_child(j)
                if dec.type == "variable_declarator":
                    n = dec.child_by_field_name("name")
                    name = _text(n, src) if n is not None else ""
                    break
        walk(node, name)
    return [Call(name=k[0], parent=k[1], line=v) for k, v in out.items()]


def _import_call(node, src: bytes) -> str | None:
    """The specifier of `import("x")`, or of a template with no `${}`; None for
    any other node or a computed specifier, which names no file."""
    if node is None or node.type != "call_expression":
        return None
    fn = node.child_by_field_name("function")
    args = node.child_by_field_name("arguments")
    if fn is None or fn.type != "import" or args is None or args.named_child_count != 1:
        return None
    arg = args.named_child(0)
    if arg.type == "string" or (arg.type == "template_string" and not any(
            arg.named_child(i).type == "template_substitution" for i in range(arg.named_child_count))):
        return _text(arg, src)[1:-1]
    return None


def _bind_pattern(pattern, src: bytes, module: str, aliases: dict[str, str],
                  names: dict[str, str]) -> None:
    """Bind what a pattern receives from a dynamically imported module: an
    identifier takes the whole module (a namespace), `{ a, b: c, d = 1 }` takes
    a as a, b as c and d as d. setdefault, because a static import of the same
    name is the binding that holds for the whole file; a name rebound in two
    functions keeps its first."""
    if pattern is None:
        return
    if pattern.type == "required_parameter":
        pattern = pattern.child_by_field_name("pattern")
    if pattern is None:
        return
    if pattern.type == "identifier":
        local = _text(pattern, src)
        if local not in aliases:
            aliases[local], names[local] = module, "*"
        return
    if pattern.type != "object_pattern":
        return
    for i in range(pattern.named_child_count):
        item = pattern.named_child(i)
        if item.type == "shorthand_property_identifier_pattern":
            key = local_node = item
        elif item.type == "pair_pattern":
            key, local_node = item.child_by_field_name("key"), item.child_by_field_name("value")
        elif item.type == "object_assignment_pattern":
            key = local_node = item.child_by_field_name("left")
        else:
            continue
        if key is None or local_node is None or local_node.type not in (
                "identifier", "shorthand_property_identifier_pattern"):
            continue
        local = _text(local_node, src)
        if local not in aliases:
            aliases[local], names[local] = module, _text(key, src)


_DYNAMIC_IMPORT = re.compile(rb"\bimport\s*\(")


def _dynamic_imports(root, src: bytes, aliases: dict[str, str], names: dict[str, str]) -> list[str]:
    """Literal `import()` specifiers anywhere in the file, the TS form of the
    Python lane's deferred imports, and the names they bind:
    `const { a, b: c } = await import("x")` binds a and c, `const m = await
    import("x")` binds m, so `a()` and `m.f()` resolve like a static import.
    `import("x").then(({ a }) => a())` binds the callback's parameter the same
    way. Measured 2026-11-19: one app imported its server-only modules this
    way in 49 files, and every call through them was missing from the graph."""
    out: list[str] = []
    # The walk visits every node in Python, and the repo's tracked minified
    # bundles made it 4.4 of a 22 s profiled build (2026-11-19); a file with
    # no `import(` in its bytes has nothing for it to find.
    if not _DYNAMIC_IMPORT.search(src):
        return out

    def walk(node) -> None:
        module = _import_call(node, src)
        if module is not None:
            out.append(module)
        elif node.type == "variable_declarator":
            value = node.child_by_field_name("value")
            if value is not None and value.type == "await_expression" and value.named_child_count:
                value = value.named_child(0)
            module = _import_call(value, src)
            if module is not None:
                _bind_pattern(node.child_by_field_name("name"), src, module, aliases, names)
        elif node.type == "call_expression":
            fn = node.child_by_field_name("function")
            args = node.child_by_field_name("arguments")
            module = (_import_call(fn.child_by_field_name("object"), src)
                      if fn is not None and fn.type == "member_expression" else None)
            prop = fn.child_by_field_name("property") if module is not None else None
            if (module is not None and prop is not None and _text(prop, src) == "then"
                    and args is not None and args.named_child_count):
                cb = args.named_child(0)
                if cb.type in ("arrow_function", "function_expression", "function"):
                    param = cb.child_by_field_name("parameter")
                    params = cb.child_by_field_name("parameters")
                    if param is None and params is not None and params.named_child_count:
                        param = params.named_child(0)
                    _bind_pattern(param, src, module, aliases, names)
        for i in range(node.named_child_count):
            walk(node.named_child(i))

    walk(root)
    return out


def _module_docs(root, src: bytes) -> tuple[str, list[str]]:
    """Leading block comment as the module doc, remaining top-level comment
    blocks as commentary — the shape the Python lane already produces."""
    module_doc = ""
    blocks: list[str] = []
    total = 0
    for i in range(root.named_child_count):
        node = root.named_child(i)
        if node.type != "comment":
            continue
        text = _text(node, src)
        cleaned = (_block_comment_text(node, src) if text.startswith("/*")
                   else clean_comment_block(text.lstrip("/").strip()))
        if not cleaned:
            continue
        if not module_doc and i == 0 and text.startswith("/*"):
            module_doc = cleaned
            continue
        if total < _COMMENT_CAP_LINES:
            blocks.append(cleaned)
            total += len(cleaned.splitlines())
    return module_doc, blocks


def _class_members(node, src: bytes, cls_name: str, symbols: list[Symbol]) -> None:
    body = node.child_by_field_name("body")
    for i in range(body.named_child_count if body is not None else 0):
        child = body.named_child(i)
        if child.type != "method_definition":
            continue
        mname = child.child_by_field_name("name")
        doc = _doc(child, src)
        symbols.append(Symbol(
            kind="method",
            name=_text(mname, src) if mname is not None else "?",
            signature=_signature(child, src),
            doc=_first_line(doc), doc_full=doc, parent=cls_name,
            line=child.start_point[0] + 1, end_line=child.end_point[0] + 1,
        ))


def _ts_extract(node, src: bytes, imports: list[str], symbols: list[Symbol],
                aliases: dict[str, str] | None = None,
                exported: list[str] | None = None,
                doc_node=None, names: dict[str, str] | None = None,
                stars: list[str] | None = None) -> None:
    """One top-level node. `exported` collects the module's public names, the
    TS answer to `__all__`: not exported means module-private, which is the
    distinction the digest's doc budget runs on."""
    if node.type == "export_statement":
        source = node.child_by_field_name("source")
        if source is not None:      # `export { a } from './m'` — a re-export
            module = _text(source, src).strip("\"'")
            imports.append(module)
            _export_names(node, src, aliases, exported, module)
            if stars is not None and not any(node.named_child(i).type in ("export_clause", "namespace_export")
                                             for i in range(node.named_child_count)):
                stars.append(module)  # `export * from`: every name of the module, none spelled
            return
        decl = node.child_by_field_name("declaration")
        if decl is not None:
            before = len(symbols)
            _ts_extract(decl, src, imports, symbols, aliases, exported, names=names,
                        doc_node=node)
            if exported is not None:
                exported.extend(s.name for s in symbols[before:] if not s.parent)
        return
    if node.type == "import_statement":
        source = node.child_by_field_name("source")
        if source is not None:
            module = _text(source, src).strip("\"'")
            imports.append(module)
            if aliases is not None:
                _import_names(node, src, aliases, module, {} if names is None else names)
        return
    doc = _doc(doc_node if doc_node is not None else node, src)
    # an `export` statement wraps the declaration: the symbol starts there
    first = (doc_node if doc_node is not None else node).start_point[0] + 1
    last = node.end_point[0] + 1
    if node.type == "function_declaration":
        name = node.child_by_field_name("name")
        symbols.append(Symbol(
            kind="function",
            name=_text(name, src) if name is not None else "?",
            signature=_signature(node, src),
            doc=_first_line(doc), doc_full=doc,
            line=first, end_line=last,
        ))
        return
    if node.type == "lexical_declaration":
        # `const f = () => {}` is the dominant TS idiom: without it the walker
        # sees an empty module wherever arrow functions replace declarations
        for i in range(node.named_child_count):
            dec = node.named_child(i)
            if dec.type != "variable_declarator":
                continue
            name = dec.child_by_field_name("name")
            value = dec.child_by_field_name("value")
            if name is None:
                continue
            is_fn = value is not None and value.type in (
                "arrow_function", "function_expression", "function")
            symbols.append(Symbol(
                kind="function" if is_fn else "constant",
                name=_text(name, src),
                signature=_signature(dec, src) if is_fn else _text(name, src),
                doc=_first_line(doc), doc_full=doc,
                line=first, end_line=last,
            ))
        return
    if node.type in ("class_declaration", "abstract_class_declaration"):
        name_node = node.child_by_field_name("name")
        cls_name = _text(name_node, src) if name_node is not None else "?"
        symbols.append(Symbol(kind="class", name=cls_name,
                              signature=_signature(node, src),
                              doc=_first_line(doc), doc_full=doc,
                              line=first, end_line=last))
        _class_members(node, src, cls_name, symbols)
        return
    if node.type in ("interface_declaration", "type_alias_declaration",
                     "enum_declaration"):
        name_node = node.child_by_field_name("name")
        symbols.append(Symbol(
            kind="type",
            name=_text(name_node, src) if name_node is not None else "?",
            signature=_signature(node, src).split("=")[0].strip(),
            doc=_first_line(doc), doc_full=doc,
            line=first, end_line=last,
        ))
        return


def extract(root, src: bytes, path: str, language: str) -> ModuleSkeleton:
    imports: list[str] = []
    symbols: list[Symbol] = []
    aliases: dict[str, str] = {}
    names: dict[str, str] = {}
    stars: list[str] = []
    exported: list[str] = []
    for i in range(root.named_child_count):
        _ts_extract(root.named_child(i), src, imports, symbols, aliases, exported, names=names, stars=stars)
    module_doc, module_comments = _module_docs(root, src)
    deferred = _dynamic_imports(root, src, aliases, names)
    return ModuleSkeleton(
        path=path, language=language, imports=imports, symbols=symbols,
        deferred_imports=deferred,
        module_doc=module_doc, module_comments=module_comments,
        dunder_all=exported or None, calls=_calls(root, src),
        import_aliases=aliases, import_names=names, star_exports=stars,
    )
