#!/usr/bin/env node
// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Alessandro Carosia

// Ground truth for scripts/bench_ts_refs.py: TypeScript's own findReferences
// on every top-level function, const, class, interface, type alias and enum
// a module exports, however the export is spelled,
// each reference tagged call / jsx / jsx-close / value / type / import / export.
// The tsconfig the repo has drives resolution (a references-only root takes
// its first referenced config); a `const { f } = await import()` binding is
// followed one hop, since TS files its uses under the local, not the export.
//
//   npm i --prefix ~/tools/tso typescript@5.6.3
//   NODE_PATH=~/tools/tso/node_modules node scripts/ts_refs_oracle.js <repo> <out.json>

const ts = require("typescript");
const path = require("path");
const fs = require("fs");
const { execFileSync } = require("child_process");

const root = path.resolve(process.argv[2]);
const files = execFileSync("git", ["-C", root, "ls-files", "-co", "--exclude-standard", "*.ts", "*.tsx", "*.js", "*.jsx", "*.mjs"], { encoding: "utf8" })
  .split("\n").filter(Boolean).filter(f => !f.endsWith(".d.ts")).map(f => path.join(root, f));
const cfgPath = ts.findConfigFile(root, ts.sys.fileExists, "tsconfig.json");
let options = { allowJs: true, jsx: ts.JsxEmit.ReactJSX, moduleResolution: ts.ModuleResolutionKind.Bundler, module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 };
if (cfgPath) {
  const parsed = ts.getParsedCommandLineOfConfigFile(cfgPath, {}, { ...ts.sys, onUnRecoverableConfigFileDiagnostic: () => {} });
  if (parsed) options = { ...parsed.options, noEmit: true, allowJs: true };
  // a references-only root config: take the first referenced config's options
  if (parsed && !parsed.options.paths && parsed.projectReferences && parsed.projectReferences.length) {
    const sub = ts.getParsedCommandLineOfConfigFile(ts.resolveProjectReferencePath(parsed.projectReferences[0]), {}, { ...ts.sys, onUnRecoverableConfigFileDiagnostic: () => {} });
    if (sub) options = { ...sub.options, noEmit: true, allowJs: true };
  }
}
const fileSet = new Set(files);
const versions = new Map(files.map(f => [f, "1"]));
const host = {
  getScriptFileNames: () => files,
  getScriptVersion: f => versions.get(f) || "1",
  getScriptSnapshot: f => fs.existsSync(f) ? ts.ScriptSnapshot.fromString(fs.readFileSync(f, "utf8")) : undefined,
  getCurrentDirectory: () => root,
  getCompilationSettings: () => options,
  getDefaultLibFileName: o => ts.getDefaultLibFilePath(o),
  fileExists: ts.sys.fileExists, readFile: ts.sys.readFile, readDirectory: ts.sys.readDirectory,
  directoryExists: ts.sys.directoryExists, getDirectories: ts.sys.getDirectories,
};
const ls = ts.createLanguageService(host, ts.createDocumentRegistry());
const program = ls.getProgram();
const rel = f => path.relative(root, f).split(path.sep).join("/");

function kindOf(sf, pos) {
  let node = ts.getTokenAtPosition ? ts.getTokenAtPosition(sf, pos) : null;
  if (!node) return "value";
  const p = node.parent;
  if (!p) return "value";
  if (ts.isImportSpecifier(p) || ts.isImportClause(p) || ts.isNamespaceImport(p)) return "import";
  if (ts.isExportSpecifier(p)) return "export";
  if ((ts.isJsxOpeningElement(p) || ts.isJsxSelfClosingElement(p)) && p.tagName === node) return "jsx";
  if (ts.isJsxClosingElement(p)) return "jsx-close";
  if (ts.isCallExpression(p) && p.expression === node) return "call";
  if (ts.isNewExpression(p) && p.expression === node) return "call";
  if (ts.isPropertyAccessExpression(p) && p.name === node && p.parent && (ts.isCallExpression(p.parent) && p.parent.expression === p)) return "call";
  if ((ts.isJsxOpeningElement(p.parent || {}) || ts.isJsxSelfClosingElement(p.parent || {})) && ts.isPropertyAccessExpression(p)) return "jsx";
  if (ts.isTypeReferenceNode(p) || ts.isTypeQueryNode(p) || ts.isExpressionWithTypeArguments(p) || ts.isQualifiedName(p)) return "type";
  if (ts.isBindingElement(p)) return "import"; // const { f } = await import(...)
  return "value";
}

const checker = program.getTypeChecker();
const kindOfDecl = (d) => ts.isClassDeclaration(d) ? "class"
  : ts.isFunctionDeclaration(d) ? "function"
  : ts.isInterfaceDeclaration(d) || ts.isTypeAliasDeclaration(d) || ts.isEnumDeclaration(d) ? "type"
  : ts.isVariableDeclaration(d) ? (d.initializer && (ts.isArrowFunction(d.initializer) || ts.isFunctionExpression(d.initializer)) ? "function" : "constant")
  : null;
const out = [];
for (const f of files) {
  const sf = program.getSourceFile(f);
  const mod = sf && checker.getSymbolAtLocation(sf);
  if (!mod) continue;
  // the module's exports, however they are spelled: inline `export`, a
  // trailing `export { A, B }`, `export default Name`; a name re-exported
  // from another file is scored there, where it is declared
  const seenDecl = new Set();
  for (let sym of checker.getExportsOfModule(mod)) {
    if (sym.flags & ts.SymbolFlags.Alias) sym = checker.getAliasedSymbol(sym);
    for (const d of sym.declarations || []) {
      if (d.getSourceFile() !== sf || !d.name || !ts.isIdentifier(d.name)) continue;
      const stmt = ts.isVariableDeclaration(d) ? d.parent && d.parent.parent : d;
      if (!stmt || !stmt.parent || !ts.isSourceFile(stmt.parent)) continue;  // top level only
      const kind = kindOfDecl(d);
      const id = d.name;
      if (!kind || seenDecl.has(id.getStart(sf))) continue;
      seenDecl.add(id.getStart(sf));
      const refs = [];
      const seen = new Set();
      const add = (r) => {
        const rsf = program.getSourceFile(r.fileName);
        if (!rsf || !fileSet.has(r.fileName)) return;
        const key = r.fileName + ":" + r.textSpan.start;
        if (seen.has(key)) return;
        seen.add(key);
        const line = rsf.getLineAndCharacterOfPosition(r.textSpan.start).line + 1;
        const k = kindOf(rsf, r.textSpan.start);
        refs.push({ file: rel(r.fileName), line, kind: k });
        // `const { f } = await import(...)` binds a new local: TS does not
        // count its uses as uses of the export, so follow it one hop
        if (k === "import" && ts.isBindingElement((ts.getTokenAtPosition(rsf, r.textSpan.start) || {}).parent || {})) {
          for (const g2 of ls.findReferences(r.fileName, r.textSpan.start) || [])
            for (const r2 of g2.references) if (!r2.isDefinition && r2.fileName === r.fileName) add(r2);
        }
      };
      for (const group of ls.findReferences(f, id.getStart(sf)) || []) {
        for (const r of group.references) if (!r.isDefinition) add(r);
      }
      out.push({ file: rel(f), name: id.text, kind, line: sf.getLineAndCharacterOfPosition(id.getStart(sf)).line + 1, refs });
    }
  }
}
fs.writeFileSync(process.argv[3], JSON.stringify(out));
console.log(`${out.length} exported symbols, ${out.reduce((a, s) => a + s.refs.length, 0)} references`);
