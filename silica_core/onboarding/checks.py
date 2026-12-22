# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""`silica-core doctor` — the state of this install and this root, as data.
No model, no endpoint: the core needs neither. Each check is (name, status,
detail, hint) with status ok | warn | fail."""
from __future__ import annotations

import importlib.util
import os
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal


@dataclass
class CheckResult:
    name: str
    status: Literal["ok", "warn", "fail"]
    detail: str
    hint: str = ""


def check_root(config: Any) -> CheckResult:
    root = Path(getattr(config, "vault_path", "") or "")
    if not root.is_dir():
        return CheckResult("root", "fail", f"{root or '(unset)'} is not a folder", "run inside the folder to serve, or pass --vault DIR")
    return CheckResult("root", "ok", str(root))


def check_index(config: Any) -> CheckResult:
    from silica_core.core import index_state
    try:
        st = index_state()
    except Exception as e:  # a broken index dir is a finding, not a crash
        return CheckResult("index", "fail", f"unreadable ({e})", "run `silica-core index --rebuild`")
    if st["state"] == "cold":
        return CheckResult("index", "warn", "never built", "run `silica-core index`; searches build it on first use")
    if st["state"] == "stale":
        return CheckResult("index", "warn", f"{st['docs']} docs, files changed since", "the next search refreshes it; `silica-core index` does it now")
    return CheckResult("index", "ok", f"{st['docs']} docs, current")


def check_extras(config: Any) -> CheckResult:
    missing = [name for name, mod in (("mcp", "mcp"), ("connect", "websockets")) if importlib.util.find_spec(mod) is None]
    if missing:
        return CheckResult("extras", "warn", "not installed: " + ", ".join(missing),
                           "pip install 'silica-core[" + ",".join(missing) + "]'")
    return CheckResult("extras", "ok", "mcp, connect")


def check_converters(config: Any) -> CheckResult:
    lanes = ["pdf (pdfium)", "docx", "epub", "rtf", "xls", "odf"]
    if shutil.which("mineru"):
        lanes.append("mineru (OCR, images, pptx/xlsx)")
    if shutil.which("ffmpeg"):
        lanes.append("ffmpeg (audio/video)")
    return CheckResult("converters", "ok", ", ".join(lanes),
                       "" if shutil.which("mineru") else "optional: install mineru for scanned PDFs and images")


def check_parsers(config: Any) -> CheckResult:
    """Read off the index: built with no network, it holds windows and not
    functions, and once the parsers are there it goes on so until a rebuild."""
    from silica_core.core import _index_name, _load_meta
    from silica_core.kernel.code import codeunits
    from silica_core.kernel.code.codeast.base import BARE_LANGUAGES, DEFINITION_LANGUAGES, grammar_for, language_for
    from silica_core.kernel.recall.lexical import get_store
    if not config.index_code:
        return CheckResult("parsers", "ok", "none needed, this folder is not searched as code")
    from tree_sitter_language_pack import downloaded_languages
    titles, named = get_store(_index_name())._name, set()
    files: dict[str, list[str]] = {}
    for rel, keys in _load_meta().get("units", {}).items():
        language = language_for(rel) or DEFINITION_LANGUAGES.get(Path(rel).suffix.lower())
        if language and language not in BARE_LANGUAGES:
            files.setdefault(grammar_for(language, rel), []).append(rel)
            if any(titles.get(key) for key in keys):
                named.add(grammar_for(language, rel))
    here = set(downloaded_languages())

    def nameless(grammar: str) -> bool:
        """No parser, or one that names what the index does not; a language whose few files hold no function is neither."""
        return grammar not in here or any(
            title for rel in files[grammar][:5]
            for _off, _text, title in codeunits.units(rel, (Path(config.vault_path) / rel).read_text(encoding="utf-8", errors="replace")))

    if without := sorted(grammar for grammar in files.keys() - named if nameless(grammar)):
        return CheckResult("parsers", "warn", f"indexed with no parser, so no function is named: {', '.join(without)}",
                           "with a network, run `silica-core index --rebuild`: it downloads them from GitHub")
    return CheckResult("parsers", "ok", f"{len(files)} languages")


def check_quarantine(config: Any) -> CheckResult:
    from silica_core.kernel.recall.paths import index_dir
    q = index_dir() / "quarantine"
    n = sum(1 for _ in q.glob("*")) if q.is_dir() else 0
    if n:
        return CheckResult("quarantine", "warn", f"{n} unreadable index file(s) set aside", "run `silica-core index --rebuild`")
    return CheckResult("quarantine", "ok", "none")


def check_embeddings(config: Any) -> CheckResult:
    from silica_core import embeddings
    if not embeddings.enabled():
        return CheckResult("embeddings", "ok", "off (no SILICA_EMBEDDING_BASE_URL, no model2vec/ model); search is lexical")
    loaded = embeddings.load()
    n = loaded[0]["rows"] if loaded else 0
    where = config.embedding_model if embeddings._local_model() else f"{config.embedding_model} @ {config.embedding_base_url}"
    host = embeddings.consent_needed()
    if host:
        return CheckResult("embeddings", "warn", f"{where}, {n} section vectors; {host} is not on this machine and was never allowed",
                           "run `silica-core index --embed --allow-remote` once, or point at a local endpoint")
    if without := embeddings.no_vector_hint():
        return CheckResult("embeddings", "warn", f"{where}, {n} section vectors; {without}",
                           "serve the model in another precision, then run `silica-core index --embed --rebuild`")
    return CheckResult("embeddings", "ok" if n else "warn", f"{where}, {n} section vectors", "" if n else "run `silica-core index --embed`")


def check_models(config: Any) -> CheckResult:
    from silica_core import models
    entries = models.installed()
    if (own := config.rerank_base_url.strip()) and not models.is_ours(own):
        return CheckResult("models", "ok", f"{config.rerank_model} @ {own}, the reranker SILICA_RERANK_BASE_URL names")
    if entries is None:
        return CheckResult("models", "ok", "off; `silica-core models install` adds an embedder and a reranker on a machine with "
                                           "an NVIDIA GPU, or on an Apple Silicon Mac")
    states = [f"{models.MODELS[kind].weights.what}, " + (f"running on port {entry['port']}" if models.ready(entry["port"])
              else "not running") for kind, entry in entries.items()]
    from silica_core.kernel.vault_manifest import searched_as_code
    why = searched_as_code()
    # A set SILICA_INDEX_CODE is read before vault.yaml, so there the advice would do nothing.
    advice = "" if os.getenv("SILICA_INDEX_CODE") is not None else ". `sources: [prose]` in its vault.yaml says it holds documents"
    where = (f"Not used in this folder, which is searched as code: {why}{advice}" if why
             else "The plugin starts them and uses them in this folder")
    return CheckResult("models", "ok", "; ".join(states) + f". {where}")


def check_model(config: Any) -> CheckResult:
    from silica_core.repl import endpoint
    model, base, key = endpoint()
    if not model:
        return CheckResult("model", "ok", "none (SILICA_MODEL unset); only `silica-core repl` needs one")
    return CheckResult("model", "ok" if (key or "localhost" in base) else "warn", f"{model} @ {base}",
                       "" if (key or "localhost" in base) else "no API key found for this provider")


CHECKS = (check_root, check_index, check_embeddings, check_models, check_model, check_extras, check_converters, check_parsers, check_quarantine)


def run_checks(config: Any) -> list[CheckResult]:
    out = []
    for check in CHECKS:
        try:
            out.append(check(config))
        except Exception as e:
            out.append(CheckResult(check.__name__.removeprefix("check_"), "fail", f"check crashed: {e}"))
    return out


def verdict(results: list[CheckResult]) -> Literal["ok", "hold", "fail"]:
    if any(r.status == "fail" for r in results):
        return "fail"
    return "hold" if any(r.status == "warn" for r in results) else "ok"


def exit_code(results: list[CheckResult]) -> int:
    return 1 if verdict(results) == "fail" else 0


def report_payload(results: list[CheckResult]) -> dict:
    return {"results": [asdict(r) for r in results], "verdict": verdict(results)}


def render_report(results: list[CheckResult]) -> None:
    glyph = {"ok": "ok  ", "warn": "warn", "fail": "FAIL"}
    for r in results:
        line = f"  {glyph[r.status]}  {r.name:12s} {r.detail}"
        if r.hint:
            line += f"\n                      -> {r.hint}"
        print(line)
    print(f"\n  verdict: {verdict(results)}")
