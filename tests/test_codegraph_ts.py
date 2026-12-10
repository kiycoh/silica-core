# tests/test_codegraph_ts.py
"""TypeScript resolution on a synthetic repo whose ground truth is written
down next to it: tsconfig aliases through `extends` and `references`, the
`.js` spelling of a `.ts` file, and the misses that must stay misses."""
import os
import subprocess
from pathlib import Path

from silica_core.kernel.code import codegraph, codepack

BASE_CONFIG = """\
// shared options: comments and trailing commas, as tsc allows
{
  "compilerOptions": {
    /* the alias key holds a block-comment opener twice */
    "paths": {
      "@/*": ["./src/*"],
      "#lib": ["./src/lib/index.ts"],
    },
  },
}
"""

FILES = {
    "tsconfig.base.json": BASE_CONFIG,
    "tsconfig.json": '{ "extends": "./tsconfig.base.json", "include": ["src"] }\n',
    "src/lib/util.ts": "export function helper() {}\nexport const LIST = [1, 2];\n",
    "src/lib/index.ts": 'export { helper } from "./util";\n',
    "src/app.ts": (
        'import { helper } from "@/lib/util";\n'
        'import { LIST } from "./lib/util.js";\n'
        'import * as lib from "#lib";\n'
        'import { ghost } from "@/missing";\n'
        "export function main() {\n  helper();\n  return LIST;\n}\n"
    ),
    "src/jobs/run.ts": (
        "export async function nightly(name: string) {\n"
        '  const { helper, LIST: items } = await import("@/lib/util");\n'
        "  const lib = await import(`../lib/index`);\n"
        "  helper();\n"
        "  lib.helper();\n"
        "  await import(\"@/gone\");\n"
        "  await import(`./${name}`);\n"
        "  return items;\n"
        "}\n"
    ),
    "src/ui/card.tsx": (
        "export function Card({ title }: { title: string }) {\n"
        "  return <div>{title}</div>;\n"
        "}\n"
        "export const Parts = { Body: () => <p /> };\n"
    ),
    "src/ui/page.tsx": (
        'import { Card, Parts } from "@/ui/card";\n'
        "export function Page() {\n"
        "  return (\n"
        '    <section className="page">\n'
        '      <Card title="a" />\n'
        "      <Parts.Body />\n"
        "    </section>\n"
        "  );\n"
        "}\n"
    ),
    "src/lib/facade.ts": 'export { LIST } from "./util";\n',
    "src/report.ts": (
        'import { LIST as rows } from "@/lib/util";\n'
        'import * as util from "./lib/util";\n'
        'import { LIST } from "@/lib/facade";\n'
        "export function total(): number {\n"
        "  return rows.length + util.LIST.length;\n"
        "}\n"
        "export const copy = [...LIST];\n"
        "export function helper() {\n"
        "  return { LIST: 1, other: obj.LIST };\n"
        "}\n"
    ),
    "web/tsconfig.json": '{ "files": [], "references": [{ "path": "./tsconfig.app.json" }] }\n',
    "web/tsconfig.app.json": '{ "compilerOptions": { "baseUrl": ".", "paths": { "~/*": ["src/*"] } } }\n',
    "web/src/shared.ts": "export function share() {}\n",
    "web/src/view.ts": (
        'import { share } from "~/shared";\n'
        'import { share as again } from "src/shared";\n'
        "export function show() {\n  share();\n}\n"
    ),
}


def _repo(root: Path, files: dict[str, str] = FILES) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def test_aliases_resolve_through_extends_and_jsonc(tmp_path):
    g = codegraph.build_codegraph(_repo(tmp_path))
    app = g.files["src/app.ts"]
    assert sorted(app["imports"]) == ["src/lib/index.ts", "src/lib/util.ts"]
    assert app["unresolved"] == ["@/missing"]  # an alias with no file is a miss, not an external
    assert [(c["target"], c["callee"], c["caller"]) for c in app["calls"]] == [
        ("src/lib/util.ts", "helper", "main")]
    assert g.importers("src/lib/util.ts") == [
        "src/app.ts", "src/jobs/run.ts", "src/lib/facade.ts", "src/lib/index.ts", "src/report.ts"]
    assert g.configs == ["tsconfig.base.json", "tsconfig.json",
                         "web/tsconfig.app.json", "web/tsconfig.json"]


def test_references_layout_and_base_url(tmp_path):
    # tsconfig.json lists only `references`; the options sit in the app config
    g = codegraph.build_codegraph(_repo(tmp_path))
    view = g.files["web/src/view.ts"]
    assert view["imports"] == ["web/src/shared.ts"]  # `~/shared` and bare `src/shared` alike
    assert view["unresolved"] == [] and view["external"] == []
    assert [c["callee"] for c in view["calls"]] == ["share"]


def test_without_a_config_an_alias_stays_unresolved(tmp_path):
    files = {k: v for k, v in FILES.items() if not k.endswith(".json")}
    g = codegraph.build_codegraph(_repo(tmp_path, files))
    assert sorted(g.files["src/app.ts"]["unresolved"]) == ["@/lib/util", "@/missing"]
    assert g.files["src/app.ts"]["imports"] == ["src/lib/util.ts"]  # the relative one still resolves
    assert g.configs == []


def test_an_edited_tsconfig_invalidates_the_store(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(codegraph, "store_path", lambda: tmp_path / "cg.json")
    assert "src/lib/util.ts" in codegraph.load_codegraph(repo).files["src/app.ts"]["imports"]
    base = repo / "tsconfig.base.json"
    base.write_text("{}\n", encoding="utf-8")
    later = (tmp_path / "cg.json").stat().st_mtime + 5
    os.utime(base, (later, later))
    assert "@/lib/util" in codegraph.load_codegraph(repo).files["src/app.ts"]["unresolved"]


def test_dynamic_imports_are_edges_and_bind_their_names(tmp_path):
    g = codegraph.build_codegraph(_repo(tmp_path))
    run = g.files["src/jobs/run.ts"]
    assert sorted(run["imports"]) == ["src/lib/index.ts", "src/lib/util.ts"]
    assert sorted(run["deferred"]) == sorted(run["imports"])
    # a literal alias with no file is reported; a computed specifier names nothing
    assert run["unresolved"] == ["@/gone"]
    assert [(c["target"], c["callee"], c["caller"], c["line"]) for c in run["calls"]] == [
        ("src/lib/index.ts", "helper", "nightly", 5),
        ("src/lib/util.ts", "helper", "nightly", 4),
    ]


def test_a_jsx_element_is_a_call_of_its_component(tmp_path):
    g = codegraph.build_codegraph(_repo(tmp_path))
    page = g.files["src/ui/page.tsx"]
    # `<section>` is a DOM element; `<Parts.Body />` is a use of Parts, the
    # name the target exports
    assert [(c["target"], c["callee"], c["caller"], c["line"]) for c in page["calls"]] == [
        ("src/ui/card.tsx", "Card", "Page", 5),
        ("src/ui/card.tsx", "Parts.Body", "Page", 6),
    ]


def test_a_const_selector_serves_the_declaration_and_its_callers(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(codegraph, "store_path", lambda: tmp_path / "cg.json")
    value = codepack.code_pack(repo, "src/lib/util.ts#LIST")
    assert value["target_mode"] == "symbol" and value["selector"] == "LIST", value["dropped"]
    assert value["text"].splitlines()[1] == "export const LIST = [1, 2];"
    # an arrow-function component, addressed by a line inside it
    arrow = codepack.code_pack(repo, "src/ui/card.tsx#L4")
    assert arrow["selector"] == "Parts" and arrow["target_mode"] == "symbol"
    comp = codepack.code_pack(repo, "src/ui/card.tsx#Card", sections=["callers"])
    assert comp["sections"]["callers"] == ["src/ui/page.tsx:5"]


def test_references_list_the_uses_a_call_edge_cannot_be(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(codegraph, "store_path", lambda: tmp_path / "cg.json")
    pack = codepack.code_pack(repo, "src/lib/util.ts#LIST", sections=["callers", "references"])
    # renamed, namespace and facade bindings all reach the constant; the
    # object key and `obj.LIST` are not uses, and a file that binds nothing
    # (src/lib/index.ts) is never searched
    assert pack["sections"].get("references") == ["src/app.ts", "src/jobs/run.ts", "src/report.ts"]
    text = pack["text"]
    assert "src/report.ts: 5 in total, 7 in copy\n" in text + "\n", text  # not the key on 9
    assert "src/app.ts: 7 in main" in text
    assert "src/jobs/run.ts: 8 in nightly" in text
    # a call through a re-export facade is a caller; one already listed is not repeated
    fn = codepack.code_pack(repo, "src/lib/util.ts#helper", sections=["callers", "references"])
    assert fn["sections"]["callers"] == ["src/app.ts:6", "src/jobs/run.ts:4", "src/jobs/run.ts:5"]
    assert "references" not in fn["sections"], fn["text"]
    alone = codepack.code_pack(repo, "src/lib/util.ts#helper", sections=["references"])
    assert "src/app.ts: 6 in main" in alone["text"], alone["text"]


def test_references_say_when_the_language_has_none(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"pkg/mod.py": "def f():\n    return 1\n"})
    monkeypatch.setattr(codegraph, "store_path", lambda: tmp_path / "cg.json")
    pack = codepack.code_pack(repo, "pkg/mod.py#f", sections=["references"])
    assert any(d.startswith("note: references are read from TS/JS") for d in pack["dropped"])


def test_outside_git_the_pack_says_how_to_get_a_graph(tmp_path):
    (tmp_path / "a.ts").write_text("export const A = 1;\n", encoding="utf-8")
    pack = codepack.code_pack(tmp_path, "a.ts")
    assert any("git init" in d for d in pack["dropped"]), pack["dropped"]


def test_a_caller_in_a_method_names_the_method(tmp_path, monkeypatch):
    files = {"src/util.ts": "export function f() {}\n",
             "src/k.ts": 'import { f } from "./util";\nexport class K {\n  a() {\n    f();\n  }\n}\n'}
    repo = _repo(tmp_path, files)
    monkeypatch.setattr(codegraph, "store_path", lambda: tmp_path / "cg.json")
    pack = codepack.code_pack(repo, "src/util.ts#f", sections=["callers"])
    assert "src/k.ts:4 in K.a" in pack["text"], pack["text"]


def test_a_type_use_is_a_reference_and_a_declaration_is_not(tmp_path, monkeypatch):
    files = {"src/box.ts": "export interface Box<T> { v: T }\nexport type Id = string;\n",
             "src/use.ts": ('import { Box, Id } from "./box";\n'
                            "const b: Box<number> = { v: 1 };\n"
                            "export function f(x: Id): Box<Id> {\n"
                            "  const Box = 2;\n"
                            '  return { v: x } as Box<Id>;\n'
                            "}\n")}
    repo = _repo(tmp_path, files)
    monkeypatch.setattr(codegraph, "store_path", lambda: tmp_path / "cg.json")
    box = codepack.code_pack(repo, "src/box.ts#Box", sections=["references"])
    # the generic type on 2, 3 and 5 is a use; the local `const Box` on 4 declares
    assert "src/use.ts: 2 in b, 3 in f, 5 in f" in box["text"], box["text"]
    ident = codepack.code_pack(repo, "src/box.ts#Id", sections=["references"])
    assert "src/use.ts: 3 in f, 5 in f" in ident["text"], ident["text"]


def test_a_star_facade_chain_reaches_the_symbol(tmp_path, monkeypatch):
    files = {"src/core/types.ts": "export interface Row { id: string }\nexport function make(): Row { return { id: '' }; }\n",
             "src/core/index.ts": 'export * from "./types";\n',
             "src/api.ts": 'export * from "./core";\nexport const VERSION = 1;\n',
             "src/use.ts": ('import { make, type Row } from "./api";\n'
                            "export function first(): Row {\n  return make();\n}\n")}
    repo = _repo(tmp_path, files)
    monkeypatch.setattr(codegraph, "store_path", lambda: tmp_path / "cg.json")
    assert codegraph.build_codegraph(repo).files["src/api.ts"]["reexports"] == [
        {"name": "*", "from": "src/core/index.ts"}]
    made = codepack.code_pack(repo, "src/core/types.ts#make", sections=["callers"])
    assert made["sections"].get("callers") == ["src/use.ts:3"], made["text"]
    row = codepack.code_pack(repo, "src/core/types.ts#Row", sections=["references"])
    assert "src/use.ts: 2 in first" in row["text"], row["text"]


def test_a_python_package_facade_is_followed_too(tmp_path, monkeypatch):
    files = {"pkg/util.py": "def helper():\n    return 1\n",
             "pkg/__init__.py": 'from pkg.util import helper\n\n__all__ = ["helper"]\n',
             "app.py": "from pkg import helper\n\n\ndef main():\n    return helper()\n"}
    repo = _repo(tmp_path, files)
    monkeypatch.setattr(codegraph, "store_path", lambda: tmp_path / "cg.json")
    pack = codepack.code_pack(repo, "pkg/util.py#helper", sections=["callers"])
    assert pack["sections"].get("callers") == ["app.py:5"], pack["text"]
