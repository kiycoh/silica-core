# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""The five tools of TOOLS.md as plain functions: files, search, read,
code_pack, write_note. The CLI and the MCP server wrap these. Nothing here
calls a model; the root is the folder Silica was started in (or --vault)."""
from __future__ import annotations

import contextlib
import functools
import hashlib
import itertools
import logging
import math
import operator
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import zlib
from collections import Counter, OrderedDict
from pathlib import Path
from typing import Annotated, Any, Callable, Iterator, NamedTuple, Protocol, TypeVar

import orjson
import yaml
from pydantic import Field

from silica_core import properties
from silica_core.config import CONFIG
from silica_core.kernel.code.codeast.base import CODE_MAX_BYTES, read_as_code
from silica_core.kernel.code.codeorder import ordered as _code_ordered
from silica_core.kernel.code.codeunits import outline as _code_outline
from silica_core.kernel.code.codeunits import absent_parser, has_parser, missing_parser, on_disk
from silica_core.kernel.code.codeunits import units as _code_units
from silica_core.kernel.link.ast import parse_headings
from silica_core.kernel.recall import paths as _paths
from silica_core.kernel.recall.lexical import TOKENIZER_VERSION, LexicalStore, ScopedStore, _tokens, get_store
from silica_core.kernel.recall.rerank import _WINDOW_CHARS, _query_terms, best_window_spans
from silica_core.tools import tool

K1, B = 1.5, 0.75
# candidates the section stage scores: k hits from k*POOL_FACTOR documents
# (never fewer than 10). scripts/bench_beir.py --pool-factor measures it.
POOL_FACTOR = 3
# Documents a search refreshes inline before answering. Past it the index is
# served as it is and `index.pending` says how far behind, so a bulk drop of
# files never turns one search into a rebuild: `silica-core index` catches up.
# ~13 ms a document on the 254-paper corpus (2026-09-08), so 50 stays under
# a second. ponytail: a count, not bytes; one 40 MB PDF still blocks.
STALE_BUDGET = 50
# The lexical store's mutators are not thread-safe (lexical.py): one thread
# in them or in a search at a time, so the warm-up thread never fills the
# store under a search. ponytail: searches serialise too; a reader-writer
# lock if a client ever fans them out.
_STORE_RW = threading.RLock()
# Seconds between partial saves during a build, so Ctrl+C at 90% of a cold
# build keeps the 90% and the next run does the rest (save() is hundreds of
# ms on a big index, so not per document).
_FLUSH_S = 5.0
# And no sooner than this many times what the last save took. A save writes the
# whole store, so every 5 s alone meant 79 MB each time on an index of 12,046
# documents, 0.3 to 0.5 s (measured 2026-12-14), and more the bigger the index or
# the slower its disk. 50 keeps the saves at a fiftieth of the build on any of
# them, against at most that much work lost to an interruption.
_FLUSH_SPACING = 50
# How long a build waits for another process's on the same folder. The longest
# first build measured is 2 h (131 books on a laptop CPU, 2026-11-08), so past 3
# the other one hangs, and the lock of a process that hangs is never released.
_LOCK_WAIT_S = 3 * 3600.0
_NO_EMBEDDER = ("needs SILICA_EMBEDDING_BASE_URL (an OpenAI-compatible /v1/embeddings endpoint) "
                "or SILICA_EMBEDDING_MODEL=model2vec/<id> with the [dense] extra")
# The index this engine owns. The one line silica-internal changes when it
# vendors this file: build_index() drops every path its own walk did not
# produce, so sharing a store with a lane that indexes a different set would
# have each build prune the other's entries.
INDEX = "lexical"
_HEADING = re.compile(r"(?m)^(?=#{1,4} )")
# ADR-0108's page marker, alone on its line: a part note cut from a PDF opens
# each page's text with one, and ADR-0181 makes it start a section, so a part
# is searched page by page as the PDF itself is. The second form also finds
# fence lines, because a marker quoted in a fenced block is not the note's page.
_MARK = re.compile(r"(?m)^<!-- p\. (\d+) -->\r?$\n?")
_MARK_OR_FENCE = re.compile(r"(?m)^(?:<!-- p\. (\d+) -->\r?$| {0,3}(`{3,}|~{3,}))")
_PAGE = re.compile(r"p\.?\s*(\d+)", re.I)
_WIKILINK = re.compile(r"\[\[([^\]|#]+)")
_TEXT_SUFFIXES = frozenset({".md", ".txt", ".rst", ".csv", ".json", ".yaml", ".yml", ".toml", ".xml", ".html"})
# prose is always indexed, a heading section at a time; in a source tree the
# code lane adds the files `read_as_code` names, one unit per symbol or window
_PROSE_SUFFIXES = frozenset({".md", ".txt", ".rst"})


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _pool(k: int) -> int:
    return max(k * POOL_FACTOR, 10)


def _rrf(rankings: list[list[Any]], k: int = 60) -> dict[Any, float]:
    """Reciprocal-rank fusion (Cormack 2009, k=60): one score per key over
    several rankings, each best first. Rank is what fuses; the raw scores
    stay what they were, in the reply."""
    if len(rankings) == 2:  # a sum of two is the same either way, so the long one, the vectors', is not added up key by key
        rankings = sorted(rankings, key=len, reverse=True)
    fused: dict[Any, float] = dict(zip(rankings[0], (1.0 / (k + rank) for rank in itertools.count(1)))) if rankings else {}
    for ranking in rankings[1:]:
        for rank, key in enumerate(ranking):
            fused[key] = fused.get(key, 0.0) + 1.0 / (k + rank + 1)
    return fused


_ROOT: tuple[str, Path] | None = None


def _root() -> Path:
    """The configured root, resolved once per value: `resolve()` on every
    call was 2.3 s of a 3 s search over 5k files (profiled 2026-09-09).
    ponytail: a root that is a symlink re-resolves only when the setting
    changes."""
    global _ROOT
    pinned = _paths.pinned_vault()  # a build's own, while it runs (paths.pinned)
    key = (pinned if pinned is not None else CONFIG.vault_path) or os.getcwd()
    root = _ROOT  # read once: a thread pinned to another root may replace the slot meanwhile
    if root is None or root[0] != key:
        root = _ROOT = (key, Path(key).resolve())
    return root[1]


def _version(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "surrogateescape")).hexdigest()[:12]


def _error(code: str, hint: str, **extra: Any) -> dict:
    return {"error": {"code": code, "hint": hint}, **extra}


class _Pin(NamedTuple):
    index_code: bool
    index_name: str  # not `index`: a NamedTuple field of that name replaces tuple.index
    pdf_reader: PdfReader | None  # None is PDFium


# The code lane, index name and PDF reader per thread while an Engine call runs,
# as `paths.pinned` holds the root: a vault switch mid-call (a search's inline
# refresh is a build) would otherwise finish the call on the next Engine's
# store, reader and cutting rule. Unset, the module globals and CONFIG decide.
_ENGINE_PIN = threading.local()


@contextlib.contextmanager
def _pinned_engine(pin: _Pin):
    before = getattr(_ENGINE_PIN, "pin", None)
    _ENGINE_PIN.pin = pin
    try:
        yield
    finally:
        _ENGINE_PIN.pin = before


def _index_name() -> str:
    pin = getattr(_ENGINE_PIN, "pin", None)
    return INDEX if pin is None else pin.index_name


_UNIT_NAMES: tuple[dict, bool, dict[tuple[str, int], str]] | None = None


def _unit_names(is_code: Callable[[str], bool]) -> dict[tuple[str, int], str]:
    """The index's name of every unit of code that has a vector, `path#offset`,
    kept while the vectors on disk are the same."""
    global _UNIT_NAMES
    from silica_core import embeddings
    vectors = (embeddings.load() or ({},))[0]
    kept, lane = _UNIT_NAMES, is_code("a.py")
    if kept is None or kept[0] is not vectors or kept[1] != lane:
        kept = _UNIT_NAMES = (vectors, lane, {(rel, off): f"{rel}#{off}" for rel, d in vectors.get("docs", {}).items()
                                              if is_code(rel) for off in d["offsets"]})
    return kept[2]


def _is_code(rel: str) -> bool:
    pin = getattr(_ENGINE_PIN, "pin", None)
    if not (CONFIG.index_code if pin is None else pin.index_code):
        return False
    return read_as_code(rel)


def _split_key(key: str) -> tuple[str, int | None]:
    """A unit key `path#offset` -> (path, offset); a document key -> (path, None).
    A code file is indexed one unit per symbol, each its own document to
    the store, so BM25 ranks units directly and idf is over units."""
    rel, sep, off = key.rpartition("#")
    # ASCII only: str.isdigit also accepts "²" and "①", which int() refuses, and a
    # file named `a/odd#²` would raise ValueError, the signal of a bad `within` entry
    return (rel, int(off)) if sep and rel and off.isascii() and off.isdigit() else (key, None)


def _admission(within: list[str] | None, units: bool = False) -> Callable[[str], bool] | None:
    """The predicate every reading function tests a path with, None for no
    allow-list. A path is admitted only when both its own root-relative form
    and the one its symlinks resolve to are, and a link that leaves the root
    is admitted by nothing: `a/link.md` inside the list pointing at `b/x.md`
    would otherwise serve, list and rank a file the list does not name.
    `units` is for the store's keys, where `file#120` is a code unit of `file`
    only when the code indexer splits that file; a filesystem path is matched
    as it is. Built once per call, so an entry that means the whole root
    raises before any work."""
    if within is None:
        return None
    lexical = _paths.within_matcher(within, unit_files=_is_code if units else None)
    root = _root()
    root_real = os.path.realpath(root)

    def admitted(key: str) -> bool:
        if not lexical(key):
            return False
        path = key.rstrip("/")
        stem, offset = _split_key(path)
        if units and offset is not None and _is_code(stem):
            path = stem
        real = os.path.realpath(root / path)
        if not real.startswith(root_real + os.sep):
            return False
        return lexical(real[len(root_real) + 1:].replace(os.sep, "/"))

    return admitted


def _lexical_rel_in_root(path: str) -> str | None:
    """`path` normalised without resolving links, when it stays inside the
    root: what a path that `_rel` refused only because a link leaves the root
    is called under an allow-list, where it must read as a file that is not
    there rather than as one that is somewhere else."""
    root = _root()
    candidate = Path(path.replace("\\", "/"))
    try:
        rel = Path(os.path.normpath(candidate if candidate.is_absolute() else root / candidate)).relative_to(root)
    except ValueError:
        return None
    return rel.as_posix() if str(rel) != "." else None


def _escape_error(path: str, refused: ValueError, allowed: Callable[[str], bool] | None, noun: str) -> dict:
    """The reply to a path `_rel` refused. Under an allow-list a path that
    stays inside the root and is refused only because a link leaves it reads
    as `not_found`, in a missing path's words: `out_of_root` would tell a
    link out of the root from a name that is not there, and the list may not
    admit the folder the link sits in. A path that escapes by its own `..`
    names nothing of the root and keeps its error."""
    if allowed is not None and (inside := _lexical_rel_in_root(path)):
        return _error("not_found", f"{inside} is not {noun} under {_root()}")
    return _error("out_of_root", str(refused))


def _missing_name(asked: str, rel: str, allowed: Callable[[str], bool] | None) -> str:
    """What a `not_found` hint calls a file. Under an allow-list, the path as
    asked, normalised without resolving links, as `_escape_error` names it:
    `rel` is what `_rel` resolved, and `a/linkdir/../x.md` with `a/linkdir`
    a link to `b/deep` resolves to `b/x.md`, a name in a folder the list
    does not admit. Unscoped, `rel`, as before the list existed."""
    return (_lexical_rel_in_root(asked) or rel) if allowed is not None else rel


def _sidecar_of(full: Path, allowed: Callable[[str], bool] | None = None) -> Path | None:
    """The `.md` beside a binary document, when it is a file and the allow-list
    admits it. One rule for every site: a sidecar outside the list is not
    beside the file, as in a root without it, so it can neither serve the
    file's text nor change the status or the count of the file."""
    sidecar = full.with_suffix(".md")
    # Not `sidecar.is_file()`: before Python 3.14 it raises in a folder whose files cannot be asked, and one such PDF
    # failed every search
    if os.path.isfile(sidecar) and (allowed is None or allowed(sidecar.relative_to(_root()).as_posix())):
        return sidecar
    return None


# How much of a PDF a note with no hash must hold to stand for it: this share of the PDF's distinct runs of three
# words. Of 97 pairs labelled blind (2026-12-23), the 56 notes about a PDF hold 0.07 at most. A note with three of a
# PDF's ten pages in it holds 0.3 and must not hide the other seven, so the cut is above that and not at the lowest
# conversion, 0.20: a conversion under it, one that reads far from the text layer, is indexed twice (3 of the 46
# conversions of one vault, 15 at 0.5). Of a PDF with fewer runs the share says nothing: a title page is all in any
# note that quotes the title.
_HELD_SHARE = 0.4
_FEWEST_RUNS = 10


def _holds_text(note: str, text: str) -> bool:
    def runs(t: str) -> set[tuple[str, str, str]]:
        words = _tokens(t)
        return set(zip(words, words[1:], words[2:]))

    own = runs(text)
    return len(own) >= _FEWEST_RUNS and len(own & runs(note)) >= _HELD_SHARE * len(own)


def _kept_verdict(rel: str, full: Path, sidecar: Path, beside: dict[str, list],
                  allowed: Callable[[str], bool] | None = None) -> bool | None:
    """Whether the `.md` beside a file stands for it: read and indexed in its
    place. For a PDF, what the build found and keeps (`beside` in the stamps
    file: the two mtimes it judged, and `_judge`'s verdict), None when either
    moved or it never looked. Any other file has no text the core can read, so
    what is beside it is all there is."""
    if full.suffix.lower() != ".pdf":
        return True
    pdf, note = _stat(full), _stat(sidecar)
    kept = beside.get(rel)
    return _stands(kept[2:], allowed) if kept and len(kept) == 4 and pdf and note \
        and kept[:2] == [pdf.st_mtime, note.st_mtime] else None


def _stands(verdict: list | None, allowed: Callable[[str], bool] | None = None) -> bool | None:
    """A verdict is [whether the note stands by itself, where the parts it
    lists would be]. A list of parts stands while one of them is there and the
    allow-list admits it, asked at each call: a part deleted or moved touches
    neither the PDF nor the list."""
    if verdict is None:
        return None
    own, parts = verdict
    return own or any((allowed is None or allowed(part)) and os.path.isfile(_root() / part) for part in parts)


def _judge(rel: str, full: Path, sidecar: Path) -> list | None:
    """The verdict on a PDF's note, from the two files: what the note says of
    itself, else whether it holds the PDF's text, or the PDF has none a search
    could miss. None when the note cannot be read."""
    try:
        note = _read(sidecar)
    except OSError:
        return None
    if said := _note_says(rel, full, note):
        return said
    text = _pdf_text(rel, full)[0]
    return [not text or _holds_text(note, text), []]


def _note_says(rel: str, full: Path, note: str) -> list | None:
    """The verdict a note gives of itself: it carries a conversion's hash, or
    it is the list of the PDF's parts, which silica-agent leaves beside a long
    PDF, with no hash on a laptop (`document: true` and the PDF's name). None
    when it says neither. Not `source_file` alone: a summary can name the PDF
    it is about."""
    from silica_core.kernel.write.frontmatter import split

    if "source_sha256" not in note and "document" not in note:  # before the YAML, as `_conversion_of` does
        return None
    data = split(note)[0]
    if not isinstance(data, dict):
        return None
    named, hashed = data.get("source_file"), bool(data.get("source_sha256"))
    if data.get("document") is True and (hashed or (
            isinstance(named, str) and Path(named).name == full.name
            and _original_of(full.with_suffix(".md"), named) == rel)):
        # In the folder named as the list alone, where a cut writes them: any other link may be to a note that is no
        # part, and one that climbs out with `..` would tell whether a file the reader may not see is there
        stem = rel[:-len(full.suffix)]
        if parts := [part for part in _linked_parts(stem + ".md", note)
                     if part.startswith(stem + "/") and ".." not in part.split("/")]:
            return [False, parts]
    return [True, []] if hashed else None


def _left_out(meta: dict, live: dict[str, float]) -> bool:
    """Whether the index misses PDFs because of the note beside them: judged
    since and not read yet, or not judged though the note is indexed, as an
    older version leaves them and an upgrade cut short a part of them."""
    beside, stamps = meta.get("beside", {}), meta.get("stamps", {})
    return any(rel.lower().endswith(".pdf") and rel not in stamps
               and (not beside[rel][2] if rel in beside else rel[:-4] + ".md" in stamps) for rel in live)


def _rel(path: str) -> str:
    """Root-relative posix path. ValueError when `path` escapes the root
    through `..` or a symlink (contain_in_vault resolves both)."""
    return _paths.contain_in_vault(path, _root())


def _read(full: Path) -> str:
    return full.read_text(encoding="utf-8", errors="replace")


def _source_state(original: Path, sidecar_text: str) -> str:
    """Whether a sidecar `.md` still describes the bytes beside it: `current`
    when the original hashes to the `source_sha256` the conversion recorded,
    `stale` when it does not (the original was replaced, the sidecar kept),
    `unverifiable` when the sidecar records no hash (a conversion older than
    the field, or a `.md` someone wrote by hand). The text's `version` says
    nothing about this: a stale sidecar is textually stable. The hash is
    kept in this process per (path, mtime, size) since search hits carry
    the verdict too (2026-11-04); a listing's first call still hashes every
    original once.
    """
    from silica_core.kernel.write.frontmatter import split

    data, _raw, _body = split(sidecar_text)
    want = data.get("source_sha256") if isinstance(data, dict) else None
    if not isinstance(want, str) or not want:
        return "unverifiable"
    try:
        return "current" if _sha256_of(original) == want else "stale"
    except OSError:
        return "unverifiable"


_sha_cache: dict[tuple[str, int, int], str] = {}


def _sha256_of(full: Path) -> str:
    """The file's sha256, kept per (path, mtime, size): every search hit on
    a converted note asks for its original's, and a 40 MB PDF is a 40 MB
    read plus 16 ms of hashing (measured 2026-11-04) per hit. A replaced
    file moves its mtime or size, so a stale verdict is never served from
    here."""
    st = full.stat()
    key = (str(full), st.st_mtime_ns, st.st_size)
    if key not in _sha_cache:
        if len(_sha_cache) > 512:
            _sha_cache.clear()
        _sha_cache[key] = hashlib.sha256(full.read_bytes()).hexdigest()
    return _sha_cache[key]


def _conversion_of(md_full: Path, text: str,
                   allowed: Callable[[str], bool] | None = None) -> tuple[str | None, str | None]:
    """(root-relative original, source_state) for a `.md` a conversion wrote,
    (None, None) for any other note. Search returns the note's path, not the
    PDF's, so the freshness check has to start from the note: the original is
    the `source_file` its frontmatter names when that is a file under the
    root, else a sibling with the same stem and a convertible suffix (a vault
    moved since the conversion); neither found is `unverifiable`."""
    from silica_core.kernel.write.frontmatter import split

    # Only a conversion writes the key, and a key is in the text before it is
    # in the YAML: parsing every note's frontmatter was 0.45 of the 0.50 s a
    # listing of 2,259 notes took (cProfile, alex_second_brain, 2026-11-04).
    if "source_sha256" not in text:
        return None, None
    data, _raw, _body = split(text)
    if not isinstance(data, dict) or not data.get("source_sha256"):
        return None, None
    rel = _original_of(md_full, data.get("source_file"), allowed)
    return (rel, _source_state(_root() / rel, text)) if rel else (None, "unverifiable")


def _original_of(md_full: Path, named: object, allowed: Callable[[str], bool] | None = None) -> str | None:
    """The file `named`, a note's `source_file`, when it is under the root,
    else the note's sibling (`_conversion_of`)."""
    from silica_core.sources.convert import DOC_EXTS

    root = _root()
    for cand in ([Path(named)] if isinstance(named, str) and named else []) + [md_full.with_suffix(e) for e in DOC_EXTS]:
        try:
            rel = _rel(str(cand))
        except ValueError:
            continue
        if allowed is not None and not allowed(rel):
            continue  # outside an allow-list: never stat or hash it, as if absent
        if (root / rel).is_file():
            return rel
    return None


def _head(full: Path, limit: int = 65536) -> str:
    """The first `limit` characters: enough for any frontmatter, and a listing
    must not read every note whole to ask whether it is a conversion."""
    try:
        with full.open(encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return ""


def _extract_cache(rel: str) -> Path:
    return _paths.index_dir() / "extract" / f"{hashlib.sha1(rel.encode()).hexdigest()}.txt"


class PdfReaderError(Exception):
    """What a PDF reader raises for a file it refuses (encrypted, damaged, not
    a PDF), with a message safe to show: it reaches a reply as `unreadable:
    <message>`. Any other exception reaches it by its type's name only."""


class PdfReader(Protocol):
    """Turns a PDF into one text body per page. `name` (e.g. `ocr/2`)
    tags the extraction cache: change it whenever the reader's output
    changes, so text an earlier reader extracted is read again, never served."""
    name: str

    def __call__(self, full: Path) -> list[str]: ...


class _Pdfium:
    """The text layer as PDFium hands it over: the reader when none is installed.

    ponytail: no OCR, no column reordering, no table reconstruction. A scan
    carries no text layer, stays `unconverted`, and `silica-core import`
    (mineru, docling) is the upgrade path."""
    name = "pdfium/1"

    def __call__(self, full: Path) -> list[str]:
        try:
            import pypdfium2 as pdfium
            pdf = pdfium.PdfDocument(str(full))
            try:
                bodies = []
                for i in range(len(pdf)):
                    page = pdf[i]
                    textpage = page.get_textpage()
                    try:
                        bodies.append(textpage.get_text_range().strip())
                    finally:
                        textpage.close()
                        page.close()
            finally:
                pdf.close()
        except Exception as e:
            # Every failure is shown in PDFium's own words, as silica-core 0.14 showed them (a
            # golden pins one); a file that vanishes before the read is the one whose words carry its path.
            raise PdfReaderError(str(e)) from e
        return bodies


_PDFIUM = _Pdfium()
# The live Engine's reader, for a call that carries no pin of its own (_ENGINE_PIN); None is PDFium.
_PDF_READER: PdfReader | None = None


def _pdf_text(rel: str, full: Path) -> tuple[str, list[dict], str]:
    """A PDF's own text layer, the page map, and the reason the layer is empty
    when it is. Cached beside the index (`.txt` with the text, `.json` with the
    map) and re-extracted whenever the PDF is newer than the cache, another
    reader wrote the map, or the text beside it is not the text it maps.

    PDFium's map is the bare page list, the shape silica-core 0.13 and 0.14
    read as theirs: those versions run beside this one on the same root and
    SILICA_HOME (the plugin next to a host), and a map in any other shape
    fails their read of the PDF and every search ranking it until the PDF
    changes. A host's reader writes `{"reader", "pages", "sha256"}`, its name
    and the SHA-256 of the text it maps. The two files are replaced one at a
    time and processes with different readers share the folder
    (`_sections_of`), so a crash between the two writes or a race between two
    readers can pair one reader's map with another's text: the hash refuses
    such a pair under a host reader's map. A bare list carries no hash, so
    PDFium's map over a host reader's text is served as PDFium's, the
    exposure 0.14 has.

    The page is the section: search ranks pages, `silica_read` serves one by
    `p. N`, `page_map` carries a slice back to its pages. The map is kept
    beside the text rather than marked inside it — a `## p. N` marker splits
    the pages of any paper that prints markdown (olmOCR does), and a form feed
    is a line boundary to `str.splitlines`, which would shift every line
    number the tool reports.
    """
    pin = getattr(_ENGINE_PIN, "pin", None)
    reader = (_PDF_READER if pin is None else pin.pdf_reader) or _PDFIUM
    cache = _extract_cache(rel)
    pages_file = cache.with_suffix(".json")
    try:
        if cache.stat().st_mtime >= full.stat().st_mtime:
            saved = orjson.loads(pages_file.read_bytes())
            raw = cache.read_bytes()
            if isinstance(saved, list):
                # PDFium's, which has no hash to check (the docstring says why it is written bare)
                saved = {"reader": _PDFIUM.name, "pages": saved, "sha256": hashlib.sha256(raw).hexdigest()}
            elif isinstance(saved, dict) and "sha256" not in saved:
                # a map tagged with its reader before the hash existed (a host's reader wrote
                # {"reader", "pages"}): served for that reader as the bare list is for
                # PDFium's, so an upgrade does not re-extract; a map that carries a hash must match
                saved = {**saved, "sha256": hashlib.sha256(raw).hexdigest()}
            if (isinstance(saved, dict) and saved.get("reader") == reader.name
                    and isinstance(saved.get("pages"), list)
                    and saved.get("sha256") == hashlib.sha256(raw).hexdigest()):
                text = raw.decode("utf-8", errors="replace")
                return text, saved["pages"], "" if text else "no text layer"
    except (OSError, ValueError):
        pass  # no extraction yet: the read below writes it
    try:
        bodies = reader(full)
    except PdfReaderError as e:
        return "", [], f"unreadable: {e}"
    except Exception as e:  # one file a reader fails on is listed `unconverted`, not a build that stops
        # by type only: an installed reader's message can carry a path
        return "", [], f"unreadable: {type(e).__name__}"
    parts: list[str] = []
    pages: list[dict] = []
    line, offset = 1, 0
    for n, body in enumerate(bodies, 1):
        chunk = body + "\n\n"
        pages.append({"page": n, "line": line, "offset": offset})
        parts.append(chunk)
        line += chunk.count("\n")
        offset += len(chunk)
    text = "".join(parts) if any(bodies) else ""
    cache.parent.mkdir(parents=True, exist_ok=True)
    raw = text.encode("utf-8")
    _paths.atomic_write_bytes(cache, raw)
    mapped = pages if text else []
    _paths.atomic_write_bytes(pages_file, orjson.dumps(
        mapped if reader is _PDFIUM else {"reader": reader.name, "pages": mapped,
                                          "sha256": hashlib.sha256(raw).hexdigest()}))
    return text, (pages if text else []), "" if text else "no text layer"


# What counts as an unread page, 2 since a title over a figure does. With it goes
# whatever an earlier version kept: an answer in `.unread.json`, a count in the index's meta.
_UNREAD_RULE = 2


def _unread_pages(rel: str, full: Path) -> list[int]:
    """The pages of an indexed PDF that hold something nobody read: a scan bound
    into a typed act, as a notice of service is, or a figure under a title. The
    index never ranks the first and ranks the second by its title alone, and
    until 2026-12-12 nothing said so: `unconverted` is a PDF with no text at all.

    Kept in a file of its own beside the extraction, not in the page map, whose
    shape earlier versions on the same folder read (`_pdf_text`). So an index
    built before this answers too, and a listing opens a PDF once."""
    from silica_core.sources.convert import drawn_pages, pictured_pages

    kept = _extract_cache(rel).with_suffix(".unread.json")
    reader = getattr(_ENGINE_PIN, "pin", None)
    name = ((_PDF_READER if reader is None else reader.pdf_reader) or _PDFIUM).name
    try:
        if kept.stat().st_mtime >= full.stat().st_mtime:
            saved = orjson.loads(kept.read_bytes())
            if saved["reader"] == name and saved["rule"] == _UNREAD_RULE:
                return saved["pages"]
    except (OSError, ValueError, KeyError, TypeError):
        pass  # never looked at, or by a version with another shape: looked at below
    text, pages, _reason = _pdf_text(rel, full)
    ends = [p["offset"] for p in pages[1:]] + [len(text)]
    silent, titled = [], []
    for p, end in zip(pages, ends):
        body = text[p["offset"]:end]
        if not body.strip():
            silent.append(p["page"])
        elif 1 <= sum(1 for _ in itertools.islice(re.finditer(r"\w+", body), 3)) <= 2:
            titled.append(p["page"])
    unread = sorted((drawn_pages(full, silent) if silent else []) + (pictured_pages(full, titled) if titled else []))
    _paths.atomic_write_bytes(kept, orjson.dumps({"reader": name, "rule": _UNREAD_RULE, "pages": unread}))
    return unread


def _unread_recounted(meta: dict) -> bool:
    """Whether every PDF's count in the meta is by this rule. An older version sharing
    the folder keeps the key as it was and moves `built_at`, so its build shows."""
    return "unread_pages" in meta and meta.get("unread_by") == [_UNREAD_RULE, meta.get("built_at")]


def _noted_unread(text: str) -> str:
    """The pages a conversion says its reader left out (`_provenance_fm`), "" for any other note."""
    if "unread_pages" not in text:  # before the YAML, as `_conversion_of` does
        return ""
    from silica_core.kernel.write.frontmatter import split

    data = split(text)[0]
    said = data.get("unread_pages") if isinstance(data, dict) and data.get("source_sha256") else None
    return said if isinstance(said, str) else ""


def _unread_count(rel: str, text: str) -> int:
    """How many pages of a document the index read, given its `text`, hold something nobody read."""
    from silica_core.sources.convert import page_list

    return len(_unread_pages(rel, _root() / rel) if rel.lower().endswith(".pdf") else page_list(_noted_unread(text)))


def _unread_error(page: int, rel: str) -> dict:
    return _error("unconverted", f"p. {page} of {rel} is a scan or a drawing with no text; "
                                 f"run `SILICA_PDF_PROVIDER=mineru silica-core import {rel}`")


class DocumentText(NamedTuple):
    text: str
    pages: list[dict]  # a PDF's page map, [] for a note
    reason: str  # why `text` is empty, "" when it is not


def _document_text(rel: str, within: list[str] | None = None) -> DocumentText:
    """What the index reads for one file, with a PDF's page map: its text
    layer from the extraction cache, or a note's text with no pages. Outside
    the allow-list `within` it raises the `FileNotFoundError` a missing file
    raises, in the same words, so a caller cannot tell the two apart."""
    allowed = _admission(within)
    root = _root()
    asked = rel
    try:
        rel = _rel(rel)
    except ValueError:
        # a link out of the root, under a list, is a file that is not there (_escape_error)
        if allowed is None or not (inside := _lexical_rel_in_root(rel)):
            raise
        raise FileNotFoundError(f"{inside} is not a file under {root}") from None
    full = root / rel
    if (allowed is not None and not allowed(rel)) or not full.is_file():
        raise FileNotFoundError(f"{_missing_name(asked, rel, allowed)} is not a file under {root}")
    if full.suffix.lower() == ".pdf":
        return DocumentText(*_pdf_text(rel, full))
    return DocumentText(_read(full), [], "")


def _doc_text(rel: str) -> str:
    """What the index reads for one document: a note's bytes, a PDF's text layer."""
    full = _root() / rel
    return _pdf_text(rel, full)[0] if full.suffix.lower() == ".pdf" else _read(full)


def _is_text(full: Path) -> bool:
    if full.suffix.lower() in _TEXT_SUFFIXES:
        return True
    try:
        with full.open("rb") as fh:
            return b"\0" not in fh.read(4096)
    except OSError:
        return False


def _split(text: str):
    """(offset, section text) per heading-delimited section; the preamble
    before the first heading is a section too. A page marker starts one as
    well (ADR-0181). A heading inside a fence still cuts, as it always has:
    making headings fence-aware would move the sections, and so the vectors,
    of every note already indexed."""
    cuts = sorted({0, *(m.start() for m in _HEADING.finditer(text)), *(off for off, _n in _page_marks(text))})
    for start, end in zip(cuts, cuts[1:] + [len(text)]):
        if (part := text[start:end]).strip():
            yield start, part


def _page_marks(text: str) -> list[tuple[int, int]]:
    """(offset, page) of each page marker that opens a section: alone on its
    line and outside a fenced block (ADR-0181). A block counts only once a
    line of its own character, at least as long and with nothing after it,
    closes it: CommonMark runs an unclosed one to the end, but a text layer's
    stray `~~~E~~` (OCR, 1 note of 275 in the G2 bench, 2026-11-28) would
    then have hidden 7 of that note's 15 pages."""
    if "<!-- p. " not in text:  # nearly every note: one substring scan, no regex
        return []
    marks: list[tuple[int, int]] = []
    inside = 0  # where the fenced block being skipped ends
    for m in _MARK_OR_FENCE.finditer(text):
        if m.start() < inside:
            continue
        if (run := m.group(2)) is None:
            marks.append((m.start(), int(m.group(1))))
        elif close := re.compile(rf"(?m)^ {{0,3}}{run[0]}{{{len(run)},}}[ \t]*\r?$").search(text, m.end()):
            inside = close.end()
    return marks


def _unmarked(text: str) -> str:
    """`text` without the lines of its page markers: what the document-level
    index reads (ADR-0181). Indexed as words they made "article 104" rank a
    part for holding page 104, and every page number a term of every book."""
    out, at = [], 0
    for off, _n in _page_marks(text):
        m = _MARK.match(text, off)
        out.append(text[at:off])
        at = m.end() if m else off
    return "".join(out) + text[at:] if out else text


def _source_of(rel: str, text: str) -> str:
    """The file `rel` is a part of, which the search counts as one document
    with it (ADR-0181): the `source_file` named by a `.md` that a conversion
    or a cut wrote (it carries `source_sha256`); else `rel` itself. The name
    is the key whether or not the file is there now, so parts synced before
    their PDF, or kept after it, still group (review of 2026-11-28); only a
    `documents` row asks whether it exists (`_listed`). A `.md` is never a
    source: two notes naming each other, or one naming a plain note, would
    have made `exclude` of one take out the other. Unlike `_conversion_of`, no
    same-stem sibling stands in and nothing is hashed, because a build runs
    this on every note it reads and a 40 MB PDF is 16 ms of hashing (2026-11-04)."""
    if not rel.lower().endswith(".md") or "source_sha256" not in text:
        return rel
    from silica_core.kernel.write.frontmatter import split

    data, _raw, _body = split(text)
    named = data.get("source_file") if isinstance(data, dict) and data.get("source_sha256") else None
    if not isinstance(named, str) or not named.strip() or named.strip().lower().endswith(".md"):
        return rel
    try:
        return _rel(named)
    except ValueError:
        # Outside the root (a conversion on another machine writes its absolute
        # path): keyed by that absolute path, which starts with "/" as no
        # root-relative path the index holds ever does, so it cannot collide.
        key = os.path.normpath(os.path.join(str(_root()), named.strip())).replace("\\", "/")
        return key if key.startswith("/") else "/" + key


def _lists_parts(rel: str, text: str) -> bool:
    """Whether `rel` is its document's list of parts, the note a cut (or a
    split conversion) leaves beside the file: `document: true` in a note that
    names a source (`_source_of`). A pointer and not evidence (ADR-0181): on
    a question in a chapter title's words the list ranked fifth and the page
    that answers sixth (review's probe, 2026-11-28), and freeing its slot of
    the book's two hits left the page sixth all the same. Keyed on the flag,
    not on "a note with a source and no heading", because a converted note
    with no heading is all text. A `document: true` note naming no source (a
    deep research's parent) holds its own prose, so it stays."""
    if "document" not in text or _source_of(rel, text) == rel:
        return False
    from silica_core.kernel.write.frontmatter import split

    data = split(text)[0]
    return isinstance(data, dict) and bool(data.get("document"))


# ---------------------------------------------------------------------------
# index: whole-document BM25, mtime stamps, cold/stale/ready
# ---------------------------------------------------------------------------

def _meta_path() -> Path:
    return _paths.index_dir() / "stamps.json"


def _load_meta() -> dict:
    """The stamps file; an index built by another tokenizer reads as never
    built. A code file cut by other rules than these has `_RECUT` for its
    stamp, which no file on disk has, so it is read again and no document is.
    What its units were cut at is kept per file (`code_at`), like the notes'
    `source_at`: an older version sharing the folder stamps what it reads and
    leaves that as it was."""
    try:
        meta = orjson.loads(_meta_path().read_bytes())
    except (OSError, ValueError):
        meta = {}
    if meta.get("tokenizer") != TOKENIZER_VERSION:
        return {"built_at": None, "stamps": {}, "tokenizer": TOKENIZER_VERSION, "code_rules": _CODE_RULES}
    if meta.get("code_rules") != _CODE_RULES:
        meta.update(code_rules=_CODE_RULES, code_at={})
    stamps, code_at = meta["stamps"], meta.get("code_at", {})
    for rel in meta.get("units", {}):
        if rel in stamps and code_at.get(rel) != stamps[rel]:
            stamps[rel] = _RECUT
    _mark_parsers_had(meta)
    return meta


def _mark_parsers_had(meta: dict) -> None:
    """`_RECUT` for each file cut in nameless windows for want of a parser the disk
    holds now. One that is not there is not asked for: a search comes through here,
    and a network that does not answer is over 70 s of waiting (2026-12-25)."""
    without = meta.get("no_parser", {})
    if had := {grammar for grammar in set(without.values()) if on_disk(grammar) and has_parser(grammar)}:
        for rel, grammar in without.items():
            if grammar in had and rel in meta["stamps"]:
                meta["stamps"][rel] = _RECUT


_KEPT_STAMPS: tuple[tuple, dict] | None = None


def _kept_meta() -> dict:
    """`_load_meta()` for a caller that changes nothing in it: read again only
    once the file is another. Three reads of 2.7 MB were 18 ms of a search's
    161 in laravel-framework (2026-12-22)."""
    global _KEPT_STAMPS
    path = _meta_path()
    try:
        st = path.stat()
    except OSError:
        return _load_meta()
    # A build replaces the file, so another one has another inode, however coarse the disk's clock
    which = (str(path), st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size)
    kept = _KEPT_STAMPS  # read once: another thread may put another root's here meanwhile
    if kept is None or kept[0] != which:
        kept = (which, _load_meta())
        if kept[1].get("built_at"):  # never built, or a reading that failed, which the next one may not
            _KEPT_STAMPS = kept
    _mark_parsers_had(kept[1])  # a parser comes without the file moving
    return kept[1]


_RECUT = -1.0


def _to_recut(meta: dict, live: dict[str, float]) -> set[str]:
    """The code files to cut again that can be read now: one the system refuses is in `live` at the stamp it has."""
    return {rel for rel, mtime in meta["stamps"].items() if mtime == _RECUT != live.get(rel, _RECUT)}


def _failures() -> dict[str, str]:
    try:
        return orjson.loads((_paths.index_dir() / "failures.json").read_bytes())
    except (OSError, ValueError):
        return {}


def _walk_strings(base: Path | None = None, allowed: Callable[[str], bool] | None = None,
                  unlisted: dict[str, str] | None = None):
    """(rel, full path) for every regular file under the root, plus what the walk
    did not enter or list as (rel + "/", None) for a directory and (rel, None)
    for a file: hidden names, NOISE_DIRS, and `.silicaignore`, on files and
    directories alike. String paths and one relpath per directory: pathlib
    per file was 5 s of a 3 s search over 5k files (profiled 2026-09-09).

    Under an allow-list nothing outside it is yielded, so no caller can name,
    count or stat it. The walk still enters every folder: pruning needs the
    list's entries, which the matcher does not expose, and the walk is the
    cost every search already pays (0.032 s on 3,202 files, 2026-11-04).
    shortcut: reopen at a list of a few files over a root of 100k documents,
    by pruning the folders no entry can reach.

    `unlisted` is filled with each folder the system would not list and why,
    "./" for the root: `os.walk` alone passes one over as if it were empty.
    And with each file and folder whose name is not text, which is not yielded:
    one such name stopped the whole build until 2026-12-24."""
    root = _root()
    root_s = str(root)
    skip = _paths.ignore_path_matcher(root)

    def failed(e: OSError) -> None:
        rel = os.path.relpath(e.filename, root_s).replace(os.sep, "/") + "/"
        # Deleted since its parent was listed: gone, as it seems. Not the root, whose disk may be away.
        if unlisted is None or (isinstance(e, _GONE) and rel != "./"):
            return
        if allowed is None or rel == "./" or allowed(rel):
            unlisted[rel] = e.strerror or str(e)

    def left_out(rel: str) -> bool:
        if _paths.is_text(rel):
            return False
        name = rel.rstrip("/")
        # Nothing is said of a hidden or an ignored one, which was not going to be read.
        hidden = name.rsplit("/", 1)[-1].startswith(".") or skip(name)
        if unlisted is not None and not hidden and (allowed is None or allowed(rel)):
            # Its odd bytes as \xe9 and not one sign for them all, which would give two files one name.
            unlisted[os.fsencode(rel).decode(errors="backslashreplace")] = "its name is not valid UTF-8: rename it"
        return True

    for dirpath, dirnames, filenames in os.walk(base or root, onerror=failed):
        here = os.path.join(dirpath, "")
        rel_dir = os.path.relpath(dirpath, root_s).replace(os.sep, "/")
        prefix = "" if rel_dir == "." else rel_dir + "/"
        keep = []
        for d in sorted(dirnames):
            rel = prefix + d
            if left_out(rel + "/"):
                continue
            if d.startswith(".") or skip(rel):
                if allowed is None or allowed(rel + "/"):
                    yield rel + "/", None
            else:
                keep.append(d)
        dirnames[:] = keep
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            rel = prefix + name
            if left_out(rel):
                continue
            if allowed is None or allowed(rel):
                yield rel, (None if skip(rel) else here + name)


def _walk(base: Path | None = None, allowed: Callable[[str], bool] | None = None, unlisted: dict[str, str] | None = None):
    """`_walk_strings` with a Path for each file, for a caller that opens it."""
    for rel, full in _walk_strings(base, allowed, unlisted):
        yield rel, None if full is None else Path(full)


def _notes() -> dict[str, float]:
    """rel -> mtime for every document the index reads: notes, and PDFs no
    `.md` beside them stands for (`_kept_verdict`; one not judged yet is here
    for the build to judge) — that sidecar is the note, and indexing both
    would double it. The one stat per file happens here, so
    `index_state` and `build_index` given this dict never walk again."""
    return _inventory()[0]


def _inventory(base: Path | None = None, allowed: Callable[[str], bool] | None = None,
               walked: list[properties.Walked] | None = None,
               unlisted: dict[str, str] | None = None) -> tuple[dict[str, float], list[str]]:
    """`_notes()` and, from the same walk, the documents the index holds no
    text for because nothing extracted it: an office file, an e-book, a
    recording with no `.md` beside it, which `silica_files` calls
    `unconverted`. A search needs both, and a second walk for the count was
    paid on every call (0.032 s on 3,202 files, silica-agent's own walk on
    alex_second_brain, 2026-11-04). `walked` is filled with each document and
    its stat, for a filter by property, and `unlisted` with each folder or
    file the system refused and why.

    What the index holds in one of those is in the answer, at the stamp it
    has: so it is neither read again nor taken for deleted. It was, until
    2026-12-14: one search under a folder with its permissions off, or a disk
    that failed, dropped the documents there and their vectors."""
    from silica_core.sources.convert import DOC_EXTS, IMG_EXTS

    unlisted = {} if unlisted is None else unlisted
    out: dict[str, float] = {}
    unextracted: list[str] = []
    beside: dict[str, list] | None = None  # read at the first PDF with a note beside it: most folders have none
    for rel, path in _walk_strings(base, allowed, unlisted):
        if path is None:
            continue
        suffix = os.path.splitext(path)[1].lower()
        sidecar = _sidecar_of(Path(path), allowed) if suffix == ".pdf" else None
        if sidecar and beside is None:
            beside = _kept_meta().get("beside", {})
        if suffix in _PROSE_SUFFIXES or (suffix == ".pdf" and not (
                sidecar and _kept_verdict(rel, Path(path), sidecar, beside or {}, allowed))):
            if (st := _stat(path, rel, unlisted)) is None:
                continue
            out[rel] = st.st_mtime
            if walked is not None:
                walked.append((rel, path, st))
            if allowed is not None and suffix == ".pdf" and Path(path).with_suffix(".md").is_file() \
                    and (sidecar is None or _kept_verdict(rel, Path(path), sidecar, beside or {})) \
                    and not _pdf_text(rel, Path(path))[0]:
                unextracted.append(rel)  # its sidecar, or the parts that lists, are outside the list: its own text layer is all it has
        elif _is_code(rel):
            if (st := _stat(path, rel, unlisted)) is None:
                continue
            if st.st_size <= CODE_MAX_BYTES:
                out[rel] = st.st_mtime
        elif suffix in DOC_EXTS and suffix not in IMG_EXTS and suffix != ".pdf" \
                and _sidecar_of(Path(path), allowed) is None:
            unextracted.append(rel)
    if unlisted:
        meta = _load_meta()
        held = {**{rel: skip["mtime"] for rel, skip in meta.get("no_text", {}).items()}, **meta["stamps"]}
        out.update((rel, held[rel]) for rel in _refused(held, unlisted)
                   if rel not in out and (allowed is None or allowed(rel)))
    return dict(sorted(out.items())), unextracted


def _refused(docs: dict[str, float], unlisted: dict[str, str]) -> dict[str, str]:
    """The documents among `docs` the system refused, by themselves or with their folder -> why."""
    folders = [("" if u == "./" else u, why) for u, why in unlisted.items() if u.endswith("/")]
    out = {}
    for rel in docs if unlisted else ():
        why = unlisted.get(rel) or next((why for folder, why in folders if rel.startswith(folder)), None)
        if why is not None:
            out[rel] = why
    return out


def walk(folder: str = "", within: list[str] | None = None):
    """(root-relative path, Path) for every file under `folder` (the whole
    root when empty) that the index's walk enters, and (path, None) for what
    it does not: a hidden name, a noise folder, a `.silicaignore` rule. The
    walk every tool here starts from, public for a harness that lists files
    on its own terms (silica-agent's changes since a time) instead of
    reaching for the private one. A folder outside the root raises
    ValueError, as every root-relative path here does. With `within`, an
    allow-list of root-relative folders or files, only what it admits is
    yielded: the rest reads as absent."""
    return ((rel, None if full is None else Path(full)) for rel, full in _strings_under(folder, within))


def _strings_under(folder: str, within: list[str] | None):
    """`walk` before its Paths, 2 us each: a caller that keeps the notes alone
    does not pay them for every attachment."""
    allowed = _admission(within)
    try:
        base = _root() / _rel(folder) if folder.strip() else None
    except ValueError:
        if allowed is not None and _lexical_rel_in_root(folder):
            return iter(())  # a link out of the root under a list: a folder that is not there
        raise
    return _walk_strings(base, allowed)


def _run_properties(folder: str = "", within: list[str] | None = None) -> dict:
    """`Engine.properties`: what every note the walk admits says of itself, now."""
    return properties.read_map(_walked_notes(folder, within))


def _run_vocabulary(folder: str = "", within: list[str] | None = None) -> dict:
    """`Engine.vocabulary`: the keys of the notes the walk admits, now."""
    return properties.vocabulary(properties.read_notes(_walked_notes(folder, within)), links_reach=not folder.strip())


def _walked_notes(folder: str, within: list[str] | None) -> Iterator[properties.Walked]:
    return ((rel, full, st) for rel, full in _strings_under(folder, within)
            if full is not None and rel.lower().endswith(".md") and (st := _stat(full)) is not None)


# What a path deleted since its folder was listed answers; any other error leaves it there, out of sight.
_GONE = (FileNotFoundError, NotADirectoryError)


def _stat(full: str | Path, rel: str = "", unlisted: dict[str, str] | None = None) -> os.stat_result | None:
    """None for a file that cannot be asked, which `unlisted` then names with the reason unless it is gone."""
    try:
        return os.stat(full)
    except OSError as e:
        if unlisted is not None and not isinstance(e, _GONE):
            unlisted[rel] = e.strerror or str(e)
        return None


def _prop_scope(prop: list[str] | None, matched: properties.Matched) -> dict:
    """What a reply under `prop` says of it, counted after the allow-list: a
    key or a number from outside would tell of notes the caller may not see.
    A note whose properties cannot be read passes no filter, so it is counted."""
    return {"prop": prop or [], "prop_docs": len(matched.paths), "prop_unknown": matched.unknown,
            **({"prop_unreadable": matched.unreadable} if matched.unreadable else {}),
            **({"prop_uncomparable": matched.uncomparable} if matched.uncomparable else {}),
            **({"prop_hints": list(matched.hints)} if matched.hints else {})}


def _folder_is_hidden(base: Path, scope: str, allowed: Callable[[str], bool] | None) -> bool:
    """A folder under an allow-list that holds nothing the list admits and is
    not itself admitted: it must read as a folder that is not there, or
    asking for `clients/rossi` would tell an empty folder from a missing one.
    The root always exists."""
    return allowed is not None and bool(scope) and not allowed(scope + "/") \
        and next(iter(_walk(base, allowed)), None) is None


def unreadable(folder: str = "", within: list[str] | None = None) -> dict:
    """The files under `folder` whose text the index does not hold, with the
    rows `silica_files` gives them: `failed` (the read failed) and
    `unconverted` (a PDF with no text layer, or another document with no
    `.md` extracted beside it), each with its `reason`. A relevant document
    among them never ranks, so a harness that reports its own searches names
    them beside a miss; this classifies those two statuses alone, without
    reading every note's head the way a full listing does. With `within`,
    only the files the allow-list admits are named or counted."""
    allowed = _admission(within)
    try:
        scope = _rel(folder) if folder.strip() else ""
    except ValueError as e:
        return _escape_error(folder, e, allowed, "a folder")
    base = _root() / scope if scope else None
    if base is not None and (not base.is_dir() or _folder_is_hidden(base, scope, allowed)):
        return _error("not_found", f"{scope} is not a folder under {_root()}")
    unlisted: dict[str, str] = {}
    live, unextracted = _inventory(base, allowed, unlisted=unlisted)
    rows = _unread_rows(scope, unextracted, _refused(live, unlisted), allowed)
    return {"root": str(_root()), "folder": scope, "files": rows,
            "counts": {s: sum(1 for r in rows if r["status"] == s) for s in ("failed", "unconverted")}}


def _unread_rows(scope: str, unextracted: list[str], refused: dict[str, str],
                 allowed: Callable[[str], bool] | None = None) -> list[dict]:
    """Failed and unconverted files under `scope`, failed first, then by
    path: what a search under that folder could not rank. A `refused` one is
    in the index and its text cannot be shown, so it is no hit. The failures and
    the skipped files are the whole root's records, so an allow-list filters
    them here, before a path or a reason is read out of them."""
    def visible(p: str) -> bool:
        return _paths.in_folder(p, scope) and (allowed is None or allowed(p))

    failed = {**_failures(), **refused}
    rows = [{"path": p, "status": "failed", "reason": failed[p]}
            for p in sorted(failed) if visible(p)]
    skipped = _kept_meta().get("no_text", {})
    unconverted = [(p, skipped[p].get("reason") or "no text layer") for p in skipped if p not in failed]
    # a PDF is here only when its sidecar is outside an allow-list: its reason is its own text layer's
    # `skipped` first: an index built before a sidecar appeared outside the list already names the PDF
    unconverted += [(p, _pdf_text(p, _root() / p)[2] if p.lower().endswith(".pdf") else _NO_SIDECAR)
                    for p in unextracted if p not in failed and p not in skipped]
    rows += [{"path": p, "status": "unconverted", "reason": why}
             for p, why in sorted(unconverted) if visible(p)]
    return rows


_NO_SIDECAR = "no extracted .md beside it"


def _note_paths() -> list[str]:
    return list(_notes())


def _mtime(rel: str) -> float | None:
    try:
        return (_root() / rel).stat().st_mtime
    except OSError:
        return None


def index_state(meta: dict | None = None, live: dict[str, float] | None = None) -> dict:
    """{state: cold|stale|ready, docs, built_at, pending}. `cold` = never
    built. `pending` counts what the index has not caught up with: documents
    changed or new since their stamp, and stamped documents gone from disk.
    `live` is `_notes()` when the caller already walked."""
    meta = meta or _kept_meta()
    if not _paths.index_file(_index_name()).is_file() or not meta.get("built_at"):
        return {"state": "cold", "docs": 0, "built_at": None}
    live = _notes() if live is None else live
    stamps = meta.get("stamps", {})
    skipped = meta.get("no_text", {})
    pending = sum(1 for r, mt in live.items()
                  if stamps.get(r) != mt and skipped.get(r, {}).get("mtime") != mt)
    pending += sum(1 for r in stamps if r not in live)
    return {"state": "stale" if pending else "ready", "docs": len(stamps),
            "built_at": meta.get("built_at"), "pending": pending}


def _flush(store, meta: dict, failed: dict) -> None:
    """Everything the build knows so far, on disk: the store, the stamps with
    a `built_at` so the next run is incremental, the failures. A store that
    holds nothing new is not written: it is the whole index again, and its
    mtime is what tells a reader that the index moved."""
    if store.is_dirty() or not _paths.index_file(_index_name()).is_file():
        store.save()
    # The second stamp is this engine's: every note it has stamped has its
    # source read (ADR-0181), and a 0.13.0 build sharing the folder moves
    # `built_at` alone, so a search scans the notes only when the two differ:
    # the scan is 9.9 ms at 65,000 stamps, at every search (2026-11-28).
    meta["built_at"] = meta["source_built_at"] = time.time()
    meta["unread_by"] = [_UNREAD_RULE, meta["built_at"]]
    _paths.atomic_write_bytes(_meta_path(), orjson.dumps(meta))
    _paths.atomic_write_bytes(_paths.index_dir() / "failures.json", orjson.dumps(failed))
    # The dir's name is a one-way digest of the root, so without this nothing
    # can tell which folder an index describes or that the folder is gone:
    # 343 of 549 dirs under ~/.silica/index on 2026-10-27. Its reader is
    # `prune_index` (`silica-core index --prune`), which removes the dirs
    # whose root is gone. Not `vault.json`: silica-agent routes to every
    # vault whose dir carries that one.
    marker = _paths.index_dir() / "root.json"
    if not marker.is_file():
        _paths.atomic_write_bytes(marker, orjson.dumps({"path": str(_root())}))


def build_index(rebuild: bool = False, embed: bool = False, live: dict[str, float] | None = None,
                allow_remote: bool = False, wait: bool = True,
                progress: Callable[[str, int, int], None] | None = None) -> dict:
    """`_build_index` under one lock per index: the stamps, the store and the
    vectors land as one, so a second server building the same folder waits
    and then finds the work done rather than interleaving with it, or after
    `_LOCK_WAIT_S` answers `index_busy`. With
    `wait` off a busy lock is not waited for: the reply carries the index
    as it is on disk and `busy`, for a search that must answer now.
    `progress(stage, done, total)` after each document the build works on,
    `stage` "index" then "vectors": a library's first build is minutes of
    reading and hours of embedding, and an app showing it needs both. The
    build stays on the root it started on (paths.pinned) when CONFIG moves."""
    # A caller's pin wins (Engine.build_index): CONFIG may already name the next Engine's root here.
    pinned = _paths.pinned_vault()
    with _paths.pinned(pinned if pinned is not None else CONFIG.vault_path or ""), \
            _paths.index_lock(_paths.index_dir() / "build", _LOCK_WAIT_S if wait else 0) as held:
        if not held:
            state = index_state(live=live)
            busy = {"docs": state["docs"], "changed": 0, "failed": {}, "index": state, "busy": True}
            return busy if not wait else _error(
                "index_busy", f"another process has been building this index for over {_LOCK_WAIT_S / 3600:.0f} hours, and "
                "nothing was done here: if it hangs, stop it and run this again", **busy)
        if wait:  # a build somebody asked for, or a server's at its start: a search's refresh waits for no download
            for grammar in set(_load_meta().get("no_parser", {}).values()):
                has_parser(grammar)
        return _build_index(rebuild, embed, live, allow_remote, progress)


# A root's index folder is named by `paths.vault_digest`; anything else in the
# index home (the legacy global index's loose files, `locks/`, `extract/`) is
# no one root's and never a candidate for `prune_index`.
_DIGEST_NAME = re.compile(r"[0-9a-f]{12}")
# The temp directories a removed folder never comes back under. A module
# global so a test can stand in its own: every pytest tmp_path is under /tmp.
_TEMP_ROOTS = (tempfile.gettempdir(), "/tmp")
# Where disks are mounted, and the bases whose direct children are a
# person's folder of mounts (udisks: /run/media/<user>/<disk>). Globals for
# the same reason as the temp roots.
_MOUNT_BASES = ("/media", "/mnt", "/Volumes", "/run/media")
_USER_MOUNT_BASES = ("/run/media", "/media")
_BUSY_S = 3600.0  # without fcntl, a folder written this recently may be a build's


def _marker_root(index: Path) -> str | None:
    """The root an index folder's marker names: `root.json`, else
    silica-agent's `vault.json`, both `{"path": ...}`. None (unmarked) when
    neither is there, or the one found is unreadable, names no absolute path
    (a relative one would be judged against the cwd of the run), or names a
    root whose digest is not this folder's name: that marker was copied or
    moved here with its folder, and what it names is not what this folder
    indexes (3 of 247 marked folders on 2026-11-29)."""
    for name in ("root.json", "vault.json"):
        try:
            data = orjson.loads((index / name).read_bytes())
        except FileNotFoundError:  # this marker is not written here: the next one may be
            continue
        except (OSError, orjson.JSONDecodeError):
            return None
        path = data.get("path") if isinstance(data, dict) else None
        ok = isinstance(path, str) and os.path.isabs(path) and _paths.vault_digest(path) == index.name
        return path if ok else None
    return None


def _root_state(root: str) -> str:
    """`kept`, `remove` or `unreachable`, for a folder whose marker names `root`.

    Gone only when nothing is there by that name, not even a link (a dangling
    one is a vault reached through a link whose target is away), and its
    nearest existing ancestor is a directory that is neither a mount base nor
    empty: a disk that is not mounted leaves its root missing under exactly
    those (`/run/media/<user>` once udisks removes the mount point, an empty
    static mount point otherwise), and its folder holds an hour of vectors and
    the agent's learning state. Under a temp directory a missing root is gone
    whatever its ancestors: temp never gives a removed folder back (117 of the
    147 gone roots on 2026-11-29 were pytest's or a Claude session's). The rule
    before this one (gone when the parent is there) kept 20 folders, 73 MiB on
    2026-11-29, all trees deleted from the internal disk, and protected
    nothing, while it read a vault that IS a mount point as gone whenever its
    disk was away. A stat that fails other than "no such file" (EACCES, EIO,
    a stale NFS handle) is something there not answering: unreachable."""
    try:
        if stat.S_ISDIR(os.stat(root).st_mode):
            return "kept"
    except (FileNotFoundError, NotADirectoryError):
        pass  # nothing to follow to: the link, the temp dir and the ancestors say the rest
    except OSError:
        return "unreachable"
    p = Path(root)
    if os.path.lexists(p):  # a dangling link, or a file where the folder was: something is there
        return "unreachable"
    temps = {Path(t) for t in _TEMP_ROOTS} | {Path(os.path.realpath(t)) for t in _TEMP_ROOTS}
    if any(t in p.parents for t in temps):
        return "remove"
    near = next(a for a in p.parents if os.path.lexists(a))  # "/" always does
    if near in {Path(b) for b in _MOUNT_BASES} or near.parent in {Path(b) for b in _USER_MOUNT_BASES}:
        return "unreachable"
    try:
        with os.scandir(near) as it:
            empty = next(it, None) is None
    except OSError:  # a dangling link on the way, or no right to list it: nothing says it is no mount point
        return "unreachable"
    return "unreachable" if empty else "remove"


def _bytes_and_written(index: Path) -> tuple[int | None, float | None]:
    """The bytes of the files under an index folder and the newest mtime of
    it and of anything in it, from one walk that follows no link; both None
    when part of it cannot be read, so an unreadable folder is never judged
    old enough to remove. Deep, not the top level alone: the size needs the
    walk anyway, and a file rewritten in place under `sections/` moves no
    mtime at the folder's top."""
    def fail(e: OSError) -> None:
        raise e
    total = 0
    try:
        newest = os.lstat(index).st_mtime
        for top, dirs, files in os.walk(index, onerror=fail):
            for n in dirs + files:
                st = os.lstat(os.path.join(top, n))
                newest = max(newest, st.st_mtime)
                total += 0 if stat.S_ISDIR(st.st_mode) else st.st_size
    except OSError:  # unreadable or vanishing under the walk: unknown is the honest answer, not a crash
        return None, None
    return total, newest


def prune_index(remove: bool = False) -> dict:
    """The index folders whose root is gone, and with `remove` those removed:
    what `silica-core index --prune` lists and `--yes` deletes, from one plan
    so the deletion is exactly the listing. Nothing calls this unasked.

    Each direct child folder of the index home named like a digest is one
    row {name, root, bytes, days} in one bucket: `kept` (its root is there),
    `remove`, `unreachable` (see `_root_state`), `unmarked` (no marker names
    its root, see `_marker_root`: always left), `busy` (a process holds a
    lock in it), `this_root` (the folder of the root this runs in; its root
    is there, so this guards only a rule gone wrong).
    `other` counts what else the home holds, untouched; a link is never
    followed out of it. With `remove`, `removed` and `failed` (rows with an
    `error`) say what went: a folder that will not go is a row, not the end."""
    home = _paths.index_dir_for("")
    own = _paths.index_dir()
    now = time.time()
    plan: dict[str, Any] = {"home": str(home), "kept": [], "remove": [], "unreachable": [], "unmarked": [],
                            "busy": [], "this_root": [], "other": 0, "removed": [], "failed": []}
    try:
        entries = sorted(os.scandir(home), key=lambda e: e.name)
    except FileNotFoundError:  # no index was ever built on this machine: nothing to list
        entries = []
    for e in entries:
        if not (_DIGEST_NAME.fullmatch(e.name) and e.is_dir(follow_symlinks=False)):
            plan["other"] += 1
            continue
        index = Path(e.path)
        root = _marker_root(index)
        size, written = _bytes_and_written(index)
        age = None if written is None else now - written
        # An unmarked folder is never removed, however old: it gains its marker
        # the next time its root is built, and age says nothing about an orphan.
        # On 2026-11-29, 28 of the 380 unmarked folders unwritten for 30 days
        # (1.04 GiB, a lower bound from a scan 4 levels deep) were the indexes
        # of folders still there, built before the marker existed, among them a
        # study vault with 81 MB of vectors: the `--unmarked-days N` first
        # drafted for this command would have deleted them.
        bucket = "unmarked" if root is None else _root_state(root)
        if bucket == "remove" and index == own:
            bucket = "this_root"
        elif bucket == "remove":
            held = _paths.locks_held(index)
            # Without fcntl nothing is locked to tell a build by: an hour unwritten stands in.
            if held or (held is None and (age is None or age < _BUSY_S)):
                bucket = "busy"
        plan[bucket].append({"name": e.name, "root": root, "bytes": size,
                             "days": None if age is None else round(age / 86400, 1)})
    for row in plan["remove"] if remove else ():
        try:
            if _paths.locks_held(home / row["name"]):
                raise OSError("a lock was taken in it after the listing")
            shutil.rmtree(home / row["name"])
        except OSError as exc:  # one folder that will not go is a row of the report, not the end of the run
            plan["failed"].append({**row, "error": str(exc)})
        else:
            plan["removed"].append(row)
    return plan


# How many processes a build cuts source files in. The command line and the
# server raise it (cli.main); a program that embeds the engine never does, since
# a new process runs that program's own file again.
cutting_processes = 1
_FEWEST_FILES_FOR_PROCESSES = 200  # under it they take longer to start than they save
_FILES_AT_ONCE = 32


def _begin_cutting(home: Path, vault: str) -> None:
    """What a cutting process knows of the one that started it, and that it ends with it, however that one ends."""
    import multiprocessing
    import signal

    def end_with(parent: Any) -> None:
        parent.join()
        os._exit(1)

    if parent := multiprocessing.parent_process():
        threading.Thread(target=end_with, args=(parent,), daemon=True).start()
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C is the parent's to answer
    _paths._SILICA_HOME = home
    CONFIG.vault_path, CONFIG.index_code = vault, True


def _keep_sections_of(rels: list[str]) -> None:
    """Leaves each file's sections on disk, where the build reads them."""
    for rel in rels:
        with contextlib.suppress(Exception):  # the build finds nothing kept, cuts the file itself and says what is wrong
            _sections_of(rel)
        _section_cache.clear()


def _cut_ahead(todo: list[tuple[str, float]]) -> Iterator[tuple[str, float]]:
    """`todo` as it is, each source file once its sections are kept on disk by
    another process (`cutting_processes`): 9.6 s of the first index of
    laravel-framework are 2.4 s in four (2026-12-22). A process that fails or
    cannot start costs time alone: what it did not keep is cut where it is read."""
    code = [rel for rel, _mt in todo if _is_code(rel)]
    processes = min(cutting_processes, os.cpu_count() or 1)
    if processes < 2 or len(code) < _FEWEST_FILES_FOR_PROCESSES or getattr(_ENGINE_PIN, "pin", None) is not None \
            or any(map(missing_parser, {os.path.splitext(rel)[1]: rel for rel in code}.values())):  # downloaded here, once, or by nobody
        yield from todo
        return
    given = 0
    try:
        import concurrent.futures
        import multiprocessing

        pinned = _paths.pinned_vault()
        with concurrent.futures.ProcessPoolExecutor(
                processes, mp_context=multiprocessing.get_context("spawn"), initializer=_begin_cutting,  # a fork copies locks other threads hold
                initargs=(_paths._SILICA_HOME, pinned if pinned is not None else CONFIG.vault_path)) as pool:
            blocks = [todo[i:i + _FILES_AT_ONCE] for i in range(0, len(todo), _FILES_AT_ONCE)]
            ahead = 2 * processes  # few enough that a server told to stop is not kept waiting for a whole folder
            kept = [pool.submit(_keep_sections_of, [rel for rel, _mt in block if _is_code(rel)]) for block in blocks[:ahead]]
            for i, block in enumerate(blocks):
                kept[i].result()
                if i + ahead < len(blocks):
                    kept.append(pool.submit(_keep_sections_of, [rel for rel, _mt in blocks[i + ahead] if _is_code(rel)]))
                yield from block
                given += len(block)
    except (ImportError, OSError, RuntimeError) as e:  # no semaphores in a sandbox, a process killed, the interpreter shutting down
        logging.getLogger(__name__).warning("source files are cut in one process: %s", e)
    yield from todo[given:]


def _build_index(rebuild: bool = False, embed: bool = False, live: dict[str, float] | None = None,
                 allow_remote: bool = False, progress: Callable[[str, int, int], None] | None = None) -> dict:
    """Build or refresh the document index. Incremental by mtime; `rebuild`
    re-reads everything and embeds it again. Never raises for one unreadable file: it lands in
    `failed` and in the failures file `silica_files` reports from. Saves
    every `_FLUSH_S` seconds or more (`_FLUSH_SPACING`), so an interrupted build resumes where it
    stopped. `live` is `_notes()` when the caller already walked; when not,
    `unlisted` in the reply names what the walk was refused (`_inventory`)."""
    meta = _load_meta()
    unlisted: dict[str, str] = {}
    live = _inventory(unlisted=unlisted)[0] if live is None else live
    if rebuild and (kept := len(_refused(live, unlisted))):
        # It starts by dropping everything, and these could not be read back.
        return _error("unlisted", f"{', '.join(sorted(unlisted)[:5])} cannot be read ({next(iter(unlisted.values()))}) and the "
                      f"index holds {kept} documents from there, which a rebuild would lose: nothing was done. Make them readable, "
                      "or run `silica-core index` without --rebuild, which keeps them",
                      docs=len(meta["stamps"]), changed=0, failed={}, index=index_state(meta, live), unlisted=unlisted)
    # Only a rebuild someone asked for reaches the vectors: an index with no words
    # yet, or another tokenizer's, says nothing about the text they were made from.
    embed_again = rebuild
    rebuild = rebuild or not meta.get("built_at")
    if rebuild:
        meta = {"built_at": None, "stamps": {}, "no_text": {}, "beside": {}, "sources": {}, "source_at": {}, "unread_pages": {},
                "tokenizer": TOKENIZER_VERSION, "code_rules": _CODE_RULES}
    with _STORE_RW:  # the store is filled here; no search reads it meanwhile
        store = get_store(_index_name())
        if rebuild:  # a unit key of a rebuilt file would otherwise outlive the offset it names
            for p in store.paths():
                store.remove(p)
            # The kept sections go too: a rebuild is how a grammar upgrade's code
            # units, which no key names (`_SECTION_RULES`), are cut again. Errors
            # ignored: another process may be writing an entry into the folder
            # meanwhile, and one left over is keyed by its text, so it is either
            # served correctly or overwritten.
            shutil.rmtree(_paths.index_dir() / "sections", ignore_errors=True)
        stamps: dict[str, float] = meta["stamps"]
        skipped: dict[str, dict] = meta.setdefault("no_text", {})
        # PDF with a `.md` beside it -> [its mtime, the note's, whether the note stands for it, the parts it lists] (`_kept_verdict`)
        beside: dict[str, list] = meta.setdefault("beside", {})
        units: dict[str, list[str]] = meta.setdefault("units", {})  # code file -> its unit keys
        code_at: dict[str, float] = meta.setdefault("code_at", {})  # code file -> its stamp when these rules cut it
        nameless: dict[str, str] = meta.setdefault("no_parser", {})  # code file -> the grammar that could not be had, for `doctor`
        root = _root()
        sources: dict[str, str] = meta.setdefault("sources", {})  # note -> the file it is a part of; absent = itself
        # The stamp each note's source was read at (ADR-0181). Kept per note, not
        # per index: a 0.13.0 process sharing this folder (the plugin does)
        # stamps notes it indexes and reads no source for them, so a note whose
        # stamp moved past this one is read again here, from its head, before
        # the loop below can save anything. A note left behind by an interrupt
        # still differs, so the next build reads it: nothing partial passes as
        # done. On an index from before ADR-0181 that is every note, once: 0.76 s
        # over 5,050 notes, 2,000 of them parts, page cache warm (2026-11-28).
        source_at: dict[str, float] = meta.setdefault("source_at", {})
        # Document -> how many of its pages nobody read (`_unread_count`), kept here
        # because a search counts them and must not open a file to do it. An index
        # from before the count gets it once, from what is already extracted.
        recounted = _unread_recounted(meta)
        if "unread_pages" not in meta:
            meta["unread_pages"] = {r: n for r in stamps if r.lower().endswith(".md") if (n := _unread_count(r, _head(root / r)))}
        unread: dict[str, int] = meta["unread_pages"]
        if not recounted:  # a PDF already looked at by this rule costs one small file read
            for rel in [r for r in stamps if r.lower().endswith(".pdf") and r in live]:
                unread.pop(rel, None)
                if pages := _unread_count(rel, ""):
                    unread[rel] = pages
        marked: set[str] = set()
        for rel in [r for r, mt in stamps.items() if r.lower().endswith(".md") and source_at.get(r) != mt]:
            head = _head(root / rel)
            sources.pop(rel, None)
            if (src := _source_of(rel, head)) != rel:
                sources[rel] = src
            source_at[rel] = stamps[rel]
            if _page_marks(head):
                # Indexed by a version that read its page numbers as words: read
                # again below, though its mtime will not move. Its vectors are
                # embedded again only when they sit at other offsets than its
                # pages' (0.13.0's), not when this change's first revision put
                # them there already.
                del stamps[rel]
                marked.add(rel)
            elif src != rel and _lists_parts(rel, head):
                # A list of parts embeds as nothing now, but 0.13.0 embedded it
                # as a note, and those vectors put its book third where a build
                # here has it fifth (ADR-0181): `forget` drops them, as no
                # offsets are the ones it would be embedded at
                marked.add(rel)
        recut = _to_recut(meta, live)
        for rel in recut & nameless.keys():  # kept under a key the parser is no part of, so its windows would be served again
            _sections_file(rel).unlink(missing_ok=True)
        marked |= recut
        if marked:
            from silica_core import embeddings
            embeddings.forget(marked, lambda rel: [off for off, _t in _embed_units(rel)])
        changed = 0
        failed: dict[str, str] = {}
        last_flush, spacing = time.monotonic(), _FLUSH_S
        notes = {rel: note for rel in live if rel.lower().endswith(".pdf") and (note := _sidecar_of(root / rel))}
        todo = [(rel, mt) for rel, mt in live.items()
                if rebuild or not (stamps.get(rel) == mt or skipped.get(rel, {}).get("mtime") == mt)
                or (rel in notes and _kept_verdict(rel, root / rel, notes[rel], beside) is None)]
        for done, (rel, mt) in enumerate(_cut_ahead(todo), 1):
            # Here and not at the end of the loop, which a code file and a scan never reach
            if done > 1 and (began := time.monotonic()) - last_flush > spacing:
                _flush(store, meta, failed)
                last_flush = time.monotonic()
                spacing = max(_FLUSH_S, _FLUSH_SPACING * (last_flush - began))
            if progress:
                progress("index", done - 1, len(todo))
            if rel.lower().endswith(".pdf"):
                if note := notes.get(rel):
                    note_at = _stat(note)  # before the read: a note edited meanwhile is judged again
                    if (stands := _kept_verdict(rel, root / rel, note, beside)) is None:
                        stands = _stands(judged := _judge(rel, root / rel, note))
                        if judged and note_at:
                            beside[rel] = [mt, note_at.st_mtime, *judged]
                    if stands:
                        skipped.pop(rel, None)
                        if stamps.pop(rel, None) is not None:
                            store.remove(rel)
                        _extract_cache(rel).unlink(missing_ok=True)
                        _sections_file(rel).unlink(missing_ok=True)
                        continue
                text, _pages, reason = _pdf_text(rel, root / rel)
                if not text:  # a scan, or a PDF PDFium could not open: `unconverted`, never indexed
                    skipped[rel] = {"mtime": mt, "reason": reason}
                    if stamps.pop(rel, None) is not None:
                        store.remove(rel)
                    continue
            elif _is_code(rel):
                try:
                    parts = _sections_of(rel)[1]
                except OSError as e:
                    failed[rel] = str(e)
                    continue
                keys = [f"{rel}#{off}" for off, *_rest in parts]
                for old in units.get(rel, []):
                    if old not in keys:
                        store.remove(old)
                for (_off, part, tf, _dl, title), key in zip(parts, keys):
                    store.upsert(key, title, part, tf)
                units[rel] = keys
                stamps[rel] = code_at[rel] = mt
                nameless.pop(rel, None)
                if parts and not any(title for *_rest, title in parts) and (grammar := missing_parser(rel)):
                    nameless[rel] = grammar
                changed += 1
                continue
            else:
                try:
                    text = _read(root / rel)
                except OSError as e:
                    failed[rel] = str(e)
                    continue
            # a page number is no word of a book (ADR-0181): the store never sees the markers
            store.upsert(rel, Path(rel).stem, text if rel.lower().endswith(".pdf") else _unmarked(text))
            stamps[rel] = mt
            skipped.pop(rel, None)
            unread.pop(rel, None)
            if pages := _unread_count(rel, text):
                unread[rel] = pages
            sources.pop(rel, None)
            if (src := _source_of(rel, text)) != rel:
                sources[rel] = src
            source_at[rel] = mt
            changed += 1
        if progress and todo:
            progress("index", len(todo), len(todo))
        for gone in [p for p in list(stamps) + list(skipped) if p not in live]:
            stamps.pop(gone, None)
            skipped.pop(gone, None)
            units.pop(gone, None)
            code_at.pop(gone, None)
            nameless.pop(gone, None)
            _extract_cache(gone).unlink(missing_ok=True)  # a deleted PDF leaves no extraction behind
            _sections_file(gone).unlink(missing_ok=True)  # nor a deleted document its sections
        for gone in [p for p in beside if p not in live and not os.path.isfile(root / p)]:
            beside.pop(gone)
        for gone in [p for p in store.paths() if _split_key(p)[0] not in live]:
            store.remove(gone)
        # also what a 0.13.0 process sharing the folder unstamped without knowing these maps
        for gone in [p for p in {**sources, **source_at} if p not in stamps]:
            sources.pop(gone, None)
            source_at.pop(gone, None)
        for gone in [p for p in unread if p not in stamps]:
            unread.pop(gone)
        _flush(store, meta, failed)
        # Every live document is now stamped, skipped or failed, so the state is
        # known without another walk: only the failures are still pending.
        state = {"state": "stale" if failed else "ready", "docs": len(stamps),
                 "built_at": meta["built_at"], "pending": len(failed)}
        out = {"docs": len(stamps), "changed": changed, "failed": failed, "index": state,
               **({"unlisted": unlisted} if unlisted else {})}
    if embed:
        from silica_core import embeddings
        if not embeddings.enabled():
            return _error("bad_argument", _NO_EMBEDDER, **out)
        host = embeddings.consent_needed()
        if host and allow_remote:
            embeddings.grant(host)
        elif host:
            return _error("consent_required", f"the sections would leave this machine for {host}: "
                          "run `silica-core index --embed --allow-remote` once to allow it", **out)
        to_embed = [(rel, stamps[rel], functools.partial(_embed_units, rel)) for rel in live if rel in stamps]
        try:
            out["embeddings"] = embeddings.build(
                to_embed, rebuild=embed_again,
                progress=(lambda done, total: progress("vectors", done, total)) if progress else None)
        except Exception as e:
            return _error("bad_argument", f"embeddings failed: {e}", **out)
    return out


def _embed_units(rel: str) -> list[tuple[int, str]]:
    """What a document is embedded as, read only when it is (embeddings.build);
    a section under 3 tokens, a bare heading, is left out. [] for a file gone
    or unreadable since the walk: it gets no rows and the next build tries again."""
    from silica_core import embeddings
    try:
        parts = _sections_of(rel)[1]
    except OSError:
        return []
    return [(_vector_name(rel, off, title), embeddings.unit_text(_stem(rel), title, part)) for off, part, _tf, dl, title in parts if dl >= 3]


def _vector_name(rel: str, off: int, title: str) -> int:
    """What the store of vectors calls a section: where it starts, and a PDF's
    page its number. Two programs on one folder share the store and may each
    read a PDF with a reader of their own, whose texts start a page at different
    places: named by its start, a page embedded by one was never found by meaning
    from the other (17,777 of 18,167 on a vault of silica-agent's, 2026-12-13)."""
    return int(title.removeprefix("p. ")) if rel.lower().endswith(".pdf") else off


def _stem(rel: str) -> str:
    """What names a document in front of its sections, for the embedder and
    the reranker alike: a code file by its path, so two `utils` differ."""
    return rel[:-len(Path(rel).suffix)] if _is_code(rel) else Path(rel).stem


# ---------------------------------------------------------------------------
# 1. files
# ---------------------------------------------------------------------------

_PROP = ("Only the notes whose frontmatter carries every `key: value` here, e.g. `status: open`, or compares as "
         "`due >= 2026-12-23` (<=, >=, <, >; a date or a number); case is ignored, and a list matches by any element. "
         "`silica_files(order=\"due\")` lists them in that order. `scope.prop_unknown` in the reply names the keys no note carries")


T = TypeVar("T")
_TALLY: tuple[Path, properties.Tally] | None = None  # of this root, once gathered
_FAILED_AT: float | None = None  # when the last gathering failed, by `_now`
_GATHER_AGAIN = 60  # seconds after which a search or a listing starts a failed one again
_now = time.monotonic
_GATHERING, _TALLYING = threading.Lock(), threading.Lock()  # one gathers at a time; one brings it up to date


_IN_FLIGHT, _COUNTING, _NO_CALL = 0, threading.Lock(), threading.Event()  # a server's calls, and the event while there are none
_NO_CALL.set()
_LAST_CALL = 0.0  # when the last one was answered, or the gathering asked for
_QUIET = 0.25  # seconds without a call before the gathering goes on: the reply is still to be written, and the next call may follow


@contextlib.contextmanager
def answering() -> Iterator[None]:
    """Around a server's call: the gathering stands still until none is being answered."""
    global _IN_FLIGHT, _LAST_CALL
    with _COUNTING:
        _IN_FLIGHT += 1
        _NO_CALL.clear()
    try:
        yield
    finally:
        with _COUNTING:
            _IN_FLIGHT -= 1
            _LAST_CALL = time.monotonic()
            if not _IN_FLIGHT:
                _NO_CALL.set()


def _give_way() -> None:
    _NO_CALL.wait()
    while (rest := _LAST_CALL + _QUIET - time.monotonic()) > 0:
        time.sleep(rest)
        _NO_CALL.wait()


def gather_properties() -> None:
    """Reads the notes' properties for the hint a search carries and for a
    listing, unless they are: over a second on 5,451 notes nobody read yet
    (2026-12-23). The server's start does it and neither waits for it: it stops
    before each note while a call is being answered (`answering`)."""
    global _TALLY, _FAILED_AT
    with _GATHERING:
        root = _root()
        if _TALLY is not None and _TALLY[0] == root:
            return
        walked: list[properties.Walked] = []
        unlisted: dict[str, str] = {}
        try:
            _give_way()
            live, _unextracted = _inventory(walked=walked, unlisted=unlisted)
            places = {at[0]: at for at in walked}

            def where(rel: str) -> properties.Walked | None:
                _give_way()
                return places.get(rel)

            tally = properties.Tally()
            tally.update(_without_refused(live, unlisted), where)
        except Exception:
            _FAILED_AT = _now()
            raise
        _TALLY, _FAILED_AT = (root, tally), None


def gather_properties_apart() -> None:
    global _LAST_CALL
    _LAST_CALL = time.monotonic()
    threading.Thread(target=gather_properties, name="silica-properties", daemon=True).start()


def _without_refused(live: dict[str, float], unlisted: dict[str, str]) -> dict[str, float]:
    """`live` without what the system refused, which the index still holds."""
    refused = _refused(live, unlisted)
    return {rel: mtime for rel, mtime in live.items() if rel not in refused} if refused else live


def _from_tally(seen: dict[str, float], folder: str, tell: Callable[[properties.Tally], T]) -> T | None:
    """What `tell` makes of the gathered properties, once they are of the notes
    this call walked, `seen`, under `folder`; None while nobody has gathered
    them. The notes changed since are read here, as many as a search refreshes
    of the index; more are gathered anew apart, and this is None until they are.
    A failure is logged and never the call's: it asked for something else."""
    global _TALLY, _FAILED_AT
    kept = _TALLY
    if kept is None and _FAILED_AT is not None and _now() - _FAILED_AT >= _GATHER_AGAIN:
        _FAILED_AT = None  # one call starts it, not each until it ends
        gather_properties_apart()
    if kept is None or kept[0] != _root() or not _TALLYING.acquire(blocking=False):
        return None
    try:
        root, tally = kept
        if len(tally.changed(seen, folder)) > STALE_BUDGET:
            _TALLY = None
            gather_properties_apart()
            return None

        def where(rel: str) -> properties.Walked | None:
            full = str(root / rel)
            return None if (st := _stat(full)) is None else (rel, full, st)

        tally.update(seen, where, folder)
        return tell(tally)
    except Exception:
        _TALLY, _FAILED_AT = None, _now()  # it may be half brought up to date
        logging.getLogger(__name__).warning("the notes' properties are not told", exc_info=True)
        return None
    finally:
        _TALLYING.release()


def _bad_prop(prop: list[str] | None, order: str = "") -> dict | None:
    """The tools' answer to a criterion or an order `Engine` raises on."""
    try:
        properties.parse_criteria(prop)
        properties.parse_order(order)
    except ValueError as e:
        return _error("bad_argument", str(e))
    return None


@tool(cls="atomic")
def silica_files(
    folder: Annotated[str, Field(description="Root-relative folder to list; empty = the whole root")] = "",
    status: Annotated[str, Field(description="Only this status: indexed, changed, excluded, failed, unconverted")] = "",
    limit: Annotated[int, Field(description="Max entries per page")] = 200,
    cursor: Annotated[str, Field(description="`next_cursor` from the previous page")] = "",
    since: Annotated[str, Field(description="Only files modified after this time, ISO 8601 (2026-11-04, 2026-11-04T09:30, with or without an offset; local time without): what changed since a session you remember. Each row then carries `modified`; deletions are not listed")] = "",
    prop: Annotated[list[str] | None, Field(description=_PROP)] = None,
    order: Annotated[str, Field(description="Only the notes, by this property's date or number: `due`, or `-due` from the last. Each row carries `value`; notes with none come last")] = "",
) -> dict:
    """Ask what the index could see before trusting a search or calling
    absence. Inventory of the root and what the index did with each file: `indexed`
    (in the index, matches disk), `changed` (differs from the index),
    `excluded` (an ignore rule or a type the index does not read; `reason`
    says which), `failed` (read or conversion error), `unconverted` (a PDF
    whose text layer the index could not read, or an office file with no
    extracted `.md` beside it; `reason` says which). A PDF is indexed from
    its own text layer, one section per page, unless a `.md` sits beside it —
    that sidecar is indexed instead, and both rows carry `source_state`:
    `stale` means the original changed after the conversion, `unverifiable`
    that the sidecar records no hash of it or its original is not under the
    root. `unread_pages` on a PDF or its `.md` names the pages that hold a scan,
    a drawing or a figure nobody read: a search finds such a page by its title at most. `since` keeps only what was modified after a time, dated: what
    changed since a session you remember. `index.state` is `cold` when nothing was
    ever indexed: an empty listing there is not "no files". `properties`, on the
    first page once a server has gathered it, names what `prop` and `order` can ask for: the keys the folder's
    notes carry, with their kind and values."""
    return _bad_prop(prop, order) or _run_files(folder, status, limit, cursor, since, prop=prop, order=order, tell_properties=True)

def _run_files(folder: str = "", status: str = "", limit: int = 200, cursor: str = "", since: str = "",
               within: list[str] | None = None, prop: list[str] | None = None, order: str = "",
               tell_properties: bool = False) -> dict:
    """`silica_files` with an allow-list. Kept apart so the MCP tool's schema
    never shows `within`: the list is a caller's permission boundary, not a
    model's choice. Under it the reply is that of a root holding only the
    admitted files: the walk never yields the rest, so no row, count, total
    or cursor is computed from them. Under `prop` too, for the notes that
    carry it, and under `order`, for the notes. `tell_properties` is the
    tool's: a host that lists often would pay for a field it does not read."""
    from silica_core.sources.convert import DOC_EXTS, IMG_EXTS, page_list, page_ranges

    asked = properties.parse_criteria(prop)
    order_key, descending = properties.parse_order(order)
    allowed = _admission(within)
    root = _root()
    try:
        scope = _rel(folder) if folder.strip() else ""
    except ValueError as e:
        return _escape_error(folder, e, allowed, "a folder")
    base = root / scope if scope else root
    if not base.is_dir() or _folder_is_hidden(base, scope, allowed):
        return _error("not_found", f"{scope or '.'} is not a folder under {root}")
    cut = None
    if since.strip():
        # "What changed after my last session": nine of nine models in the
        # 2026-11-04 survey asked for it (K12). No other reply here carries a
        # date, so without it deepseek-v4-flash-0731 gave no list in 10 of 10
        # turns, one claiming nothing changed, and with it the right list in
        # 10 of 10 in 1.6 tool calls against 20 (probe p4c). Dates ride along
        # only when asked for; `status` already says "changed since the index
        # read it" otherwise.
        import datetime as _dt
        try:
            when = _dt.datetime.fromisoformat(since.strip())
        except ValueError:
            return _error("bad_argument", f"since must be ISO 8601 (2026-11-04 or 2026-11-04T09:30), not {since!r}")
        cut = (when if when.tzinfo else when.astimezone()).timestamp()
    meta = _load_meta()
    stamps = meta.get("stamps", {})
    skipped = meta.get("no_text", {})
    beside = meta.get("beside", {})
    failed = _failures()
    entries: list[dict] = []
    partly: dict[str, int] = {}  # document -> how many of its pages nobody read; a PDF and its .md are one
    excluded_dirs = 0
    unlisted: dict[str, str] = {}
    walked = [(rel, full, None if full is None else _stat(full, rel, unlisted)) for rel, full in _walk(base, allowed, unlisted)]
    notes = properties.read_notes((rel, full, st) for rel, full, st in walked if full is not None and st is not None) \
        if asked or order_key else {}
    matched = properties.matching(notes, asked, order_key) if asked or order_key else None
    told = None
    if tell_properties and not cursor:
        times = {rel: st.st_mtime for rel, full, st in walked if full is not None and st is not None and rel.lower().endswith(".md")}
        told = _from_tally(times, scope, lambda tally: tally.vocabulary(scope))
    for rel, full, st in walked:
        if matched is not None and rel not in matched.paths:
            continue
        if full is None:  # a directory not entered, or a file `.silicaignore` names
            excluded_dirs += rel.endswith("/")
            if cut is None:  # what the walk never entered has no date to compare
                entries.append({"path": rel, "status": "excluded",
                                "reason": "hidden" if rel.rstrip("/").rsplit("/", 1)[-1].startswith(".") else "ignore rule"})
            continue
        if st is None:
            continue
        if cut is not None and st.st_mtime <= cut:
            continue
        row: dict = {"path": rel, "bytes": st.st_size}  # `status` says whether it changed; a float mtime said nothing more
        if cut is not None:
            row["modified"] = _iso(st.st_mtime)
        suffix = full.suffix.lower()
        if rel in failed:
            row.update(status="failed", reason=failed[rel])
        elif suffix in _PROSE_SUFFIXES:
            row["status"] = "indexed" if stamps.get(rel) == st.st_mtime else "changed"
            head = _head(full) if suffix == ".md" else ""
            src, state = _conversion_of(full, head, allowed)
            if state:  # the note a conversion wrote carries the verdict too: it is the path search returns
                row.update(source=src, source_state=state)
                if noted := _noted_unread(head):
                    row["unread_pages"] = noted
                    partly[src or rel] = len(page_list(noted))
        elif suffix in DOC_EXTS and suffix not in IMG_EXTS:
            sidecar = full.with_suffix(".md")
            skip = skipped.get(rel, {})
            admitted = _sidecar_of(full, allowed)
            stands = admitted and _kept_verdict(rel, full, admitted, beside, allowed)
            if admitted and stands is None:  # only the build opens the PDF: until then it reads `changed`
                stands = _stands(_note_says(rel, full, _head(admitted)), allowed)
            if stands:
                converted = _read(sidecar)
                row.update(status="excluded", reason=f"converted: {sidecar.relative_to(root).as_posix()}",
                           source_state=_source_state(full, converted))
                if noted := _noted_unread(converted):
                    row["unread_pages"] = noted
                    partly[rel] = len(page_list(noted))
            elif suffix != ".pdf":
                row.update(status="unconverted", reason=_NO_SIDECAR)
            elif (admitted is None or _kept_verdict(rel, full, admitted, beside)) \
                    and stamps.get(rel) != st.st_mtime and sidecar.is_file():
                # the index holds the sidecar or the parts it lists, which the list does not
                # admit, not this PDF: its own text layer says what it is
                # A text layer reads "changed" and a scoped search cannot find it: the
                # index ranks the outside sidecar, and a per-scope index is not built
                # (accepted 2026-12-11; reopen by 2027-06-11, or at the first workspace that lists
                # a PDF without its sidecar). The status reveals one bit, that a sidecar exists.
                text, _pages, why = _pdf_text(rel, full)
                row.update(status="changed") if text else row.update(status="unconverted", reason=why)
            elif stamps.get(rel) == st.st_mtime:
                row["status"] = "indexed"
                if pages := _unread_pages(rel, full):
                    row["unread_pages"] = page_ranges(pages)
                    partly[rel] = len(pages)
            elif skip.get("mtime") == st.st_mtime:
                # the index read this PDF and found no text to index; `reason` says why
                row.update(status="unconverted", reason=skip.get("reason") or "no text layer")
            else:
                row["status"] = "changed"
        elif _is_code(rel):
            if st.st_size > CODE_MAX_BYTES:
                row.update(status="excluded", reason=f"not indexed: over {CODE_MAX_BYTES // 1024} KB")
            else:
                row["status"] = "indexed" if stamps.get(rel) == st.st_mtime else "changed"
        else:
            row.update(status="excluded", reason=f"not indexed: {suffix or 'no extension'}")
        entries.append(row)
    if cut is None and matched is None:  # no date and no properties to ask of these
        entries += [{"path": rel, "status": "failed", "reason": why} for rel, why in unlisted.items()]
    visible = _prop_scope(prop, matched) if matched is not None else {}
    places: dict[str, Any] = {}
    if matched is not None and order_key:
        places = properties.in_order(matched.notes, order_key, descending)
        visible["order_missing"] = sum(place is None for place in places.values())
        rows = {e["path"]: e for e in entries}
        entries = [rows[rel] for rel in places if rel in rows]
    counts = Counter(e["status"] for e in entries)
    # The folders the walk did not enter are a count in every listing and rows
    # only under status=excluded: thirteen hidden folders opened every listing
    # of this repository before any file (measured 2026-09-08).
    if status:
        entries = [e for e in entries if e["status"] == status]
    else:
        entries = [e for e in entries if not e["path"].endswith("/")]
    try:
        offset = int(cursor) if cursor else 0
    except ValueError:
        return _error("bad_argument", "cursor must be the next_cursor of a previous reply")
    page = entries[offset:offset + limit]
    if matched is not None and order_key:
        page = [{**e, "value": properties.written(matched.notes[e["path"]], order_key, places[e["path"]])} for e in page]
    truncated = offset + limit < len(entries)
    return {"root": str(root), **({"scope": visible} if matched is not None else {}),
            **({"properties": told} if told else {}),  # before the rows, which can be 200
            "total": len(entries), "files": page,
            "counts": {k: counts.get(k, 0) for k in ("indexed", "changed", "excluded", "failed", "unconverted")},
            **({"unread_pages": {"files": len(partly), "pages": sum(partly.values())}} if partly else {}),
            "excluded_dirs": excluded_dirs,
            "truncated": truncated, "next_cursor": str(offset + limit) if truncated else None,
            # docs, built_at and pending count the whole root's index
            "index": {"state": index_state(meta)["state"]} if allowed is not None else index_state(meta)}


def _iso(ts: float) -> str:
    """A local time with its offset, to the second: what `since` takes back."""
    import datetime as _dt
    return _dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _path_words(rel: str) -> str:
    """What a code unit is found by besides its text: the file's name, three
    times, and its three nearest folders. A function seldom says which part of
    the program it is in, and its path does. Measured 2026-12-22 on semble's
    queries, 32 repositories: file nDCG@10 +0.043 [+0.024, +0.066], and +0.018
    with the name once."""
    path = Path(rel)
    return " " + " ".join([path.stem] * 3 + list(path.parent.parts[-3:]))


# ---------------------------------------------------------------------------
# 2. search
# ---------------------------------------------------------------------------

# Characters of text the section cache holds, least recently used out first.
# A pool of sources reads every ranked part of 15 books (ADR-0181), hundreds
# of notes a search, and the cache it replaces kept 64 files and was cleared
# whole past them: 600 parts re-tokenized at each search, 8.7 s against 0.074
# s on 0.13.0 (2026-11-28). Text, not files, because what a note costs is its
# size. Full of real part text it is 867 notes and 227 MB of RSS, ~9.5 bytes a
# character, the token counters most of it (G2's parts, 2026-11-28), so the
# bound is what keeps a server's memory flat. It does not hold every pool: the
# 15 PDFs of one pool on the 151-book library were 20.6M to 22.0M characters
# (2026-11-28), and over such pools it misses on every document. A miss then
# reads the document's entry on disk (`_sections_file`) instead of
# tokenizing it again: on that library 1.9 s a book to cut and tokenize
# (35 books), 0.036 s to load (70 loads), and a search in a fresh process
# after its first went from 29 to 80 s to 0.9 to 1.8 s (ADR-0181, 2026-11-28).
_SECTION_CACHE_CHARS = 24_000_000
# Keyed by root and code lane too: a copied root holds the same path at the same
# mtime, and a call still pinned to the last root can fill an entry after a switch.
_section_cache: OrderedDict[tuple[str, float, str, bool], tuple[str, list[tuple[int, str, Counter, int, str]], str | None]] = OrderedDict()
# The warm-up thread embeds through `_sections_of` while a search reads it,
# and an OrderedDict is not safe to iterate while another thread evicts.
_SECTION_LOCK = threading.Lock()
# The rules `_cut` applies, which an entry on disk holds the result of: `_split`
# and the page marker (`_MARK`, `_page_marks`), the frontmatter and list rules
# of a part (`_source_of`, `_lists_parts`), the page map of a PDF, `_code_units`
# and the drop of a part's section under 3 tokens. Bump it with any change to
# them or to the layout of an entry (`_store_sections`), or an entry made the
# old way is served under the new rules (ADR-0181). What a code file alone is
# cut by has a number of its own, `_CODE_RULES`, so a new language leaves a
# library of PDFs as it is. A code unit also follows
# the tree-sitter grammar installed, which nothing here names, as the index's
# own unit keys (`units` in the stamps) do not either: `silica-core index
# --rebuild` drops both.
_SECTION_RULES = 1
_CODE_RULES = 2  # 2: fourteen more languages cut at their definitions (codeast.definitions), and `_path_words`


def _sections_file(rel: str) -> Path:
    """Where `rel`'s sections and their term counts are kept: one file a
    document, named by its path, so a new version overwrites the old one."""
    return _paths.index_dir() / "sections" / f"{hashlib.sha1(rel.encode('utf-8', 'surrogateescape')).hexdigest()}.json.gz"


def _sections_of(key: str) -> tuple[str, list[tuple[int, str, Counter, int, str]]]:
    """Text and (offset, section, term counts, length, title) per section: a
    heading section in a note, a page in a PDF, a symbol in a source file.
    Cached by mtime in memory, and on disk by the document's version
    (`_sections_file`), so a document is tokenized once per version and not
    once per process or per query (ADR-0181): on 151 PDFs that was 183.7 s of
    189 s over 4 searches (2026-11-28). For a unit key (`path#offset`) the one
    unit, with the whole file's text, so a line is counted from the file's start."""
    rel, unit = _split_key(key)
    root = _root()
    full = root / rel
    stamp = (rel, full.stat().st_mtime, str(root), _is_code(rel))
    with _SECTION_LOCK:
        entry = _section_cache.get(stamp)
        if entry is not None and entry[2] and on_disk(entry[2]):
            entry = None  # cut for want of a parser that came since, by this process or another: the disk has the newer cut
        if entry is not None:
            _section_cache.move_to_end(stamp)
    if entry is None:
        pages: list[dict] = []
        if full.suffix.lower() == ".pdf":
            text, pages, _reason = _pdf_text(rel, full)
            kind = "pdf"
        else:
            text, kind = _read(full), "code" if _is_code(rel) else "note"
        # The mtime alone does not pin the text: a PDF's text is its extraction,
        # which another reader sharing the folder rewrites under the same mtime
        # (silica-agent's engine does), and a note can be written back with its
        # old mtime. Hence the text's own length and hash.
        stored_key = [rel, stamp[1], TOKENIZER_VERSION, _SECTION_RULES, kind, len(text), _version(text)]
        if kind == "code":
            stored_key.append(_CODE_RULES)
        secs = _stored_sections(rel, stored_key, text)
        if secs is None:
            secs = _cut(rel, kind, text, pages)
            _store_sections(rel, stored_key, text, secs)
        entry = (text, secs, absent_parser(rel) if kind == "code" and not any(title for *_rest, title in secs) else None)
        with _SECTION_LOCK:
            _section_cache[stamp] = entry
            held = sum(len(t) for t, *_rest in _section_cache.values())
            while held > _SECTION_CACHE_CHARS and len(_section_cache) > 1:  # the entry just read stays
                held -= len(_section_cache.popitem(last=False)[1][0])
    text, secs, _absent = entry
    return text, (secs if unit is None else [s for s in secs if s[0] == unit])


def _cut(rel: str, kind: str, text: str, pages: list[dict]) -> list[tuple[int, str, Counter, int, str]]:
    """`_sections_of`'s sections of `text`, computed: what `_SECTION_RULES`
    versions."""
    part_of = False
    if kind == "pdf":
        bounds = [p["offset"] for p in pages] + [len(text)]
        parts = [(p["offset"], text[p["offset"]:bounds[i + 1]], f"p. {p['page']}")
                 for i, p in enumerate(pages)]
    elif kind == "code":
        parts = _code_units(rel, text)
    else:
        # A note cut from or converted from a file (ADR-0181) has no passage
        # in its frontmatter (the title, the file's name): counted by source,
        # that preamble and a bare `# Title` won a book's two hits over the
        # page that answers (review of 2026-11-28). A plain note keeps both.
        from silica_core.kernel.write.frontmatter import split

        part_of = _source_of(rel, text) != rel
        fm_end = len(text) - len(split(text)[2]) if part_of else 0
        parts, page = [], None
        # A list of parts is no section, so never a hit and never embedded:
        # read from the note, not the index, so an index built before needs
        # no backfill for it (ADR-0181)
        for off, part in [] if part_of and _lists_parts(rel, text) else _split(text):
            title = part.splitlines()[0].lstrip("#").strip() if part.startswith("#") else ""
            if mark := _MARK.match(part):
                # titled as a PDF's page is (ADR-0181), and the marker line
                # left out of what is counted, embedded and windowed
                page = int(mark.group(1))
                title, off, part = f"p. {page}", off + mark.end(), part[mark.end():]
            elif page is not None:
                # A heading inside a page still cuts it, but the half after
                # it is that page too: titled by its heading, reading the hit
                # ran on to the next heading, through the pages that follow.
                title = f"p. {page}"
            if off < fm_end:
                off, part = fm_end, part[fm_end - off:]
            if part.strip():
                parts.append((off, part, title))
    secs = []
    # The tf is the body's. A code unit's title (the qualified symbol) is a
    # field the document stage reads (the index upserts it as the unit's
    # name) and this stage does not. Weighting it was measured on
    # 2026-09-11 over the 32 offline code questions and REFUTED: extra
    # title mass here (weights 1, 2, 3, 5, 8), at the document stage
    # (weight 3, rebuilt) and at both, lexical and hybrid, left every
    # paired interval across zero, and the section-stage arms traded file
    # recall for symbol precision without either clearing it.
    # docs/baseline/2026-09-11-title-boost.md.
    path_terms = _tokens(_path_words(rel)) if kind == "code" else []
    for off, part, title in parts:
        tf = Counter(_tokens(part))
        if kind == "code" and sum(tf.values()) >= 3:  # a bracket left between two functions is no hit for its file's name
            tf.update(path_terms)
        if part_of and sum(tf.values()) < 3:  # a bare heading, as `_embed_units` leaves out of the vectors
            continue
        secs.append((off, part, tf, sum(tf.values()), title))
    return secs


def _stored_sections(rel: str, key: list, text: str) -> list[tuple[int, str, Counter, int, str]] | None:
    """The sections kept for `rel` when the entry was made from this very
    text under these rules, else None. Each part is the slice of `text` the
    entry names, which `_store_sections` checked before it wrote."""
    try:
        data = orjson.loads(zlib.decompress(_sections_file(rel).read_bytes(), wbits=31))
        if data["key"] != key:
            return None
        secs = []
        for off, length, title, terms in data["secs"]:
            if type(terms) is not dict:  # a Counter of a list would count its items and serve that
                return None
            tf = Counter(terms)
            secs.append((off, text[off:off + length], tf, sum(tf.values()), title))
        return secs
    except Exception:
        # No entry yet, or one this code cannot read: torn by a crash, synced
        # half, written by another version, or not a gzip of the JSON above
        # at all (a decode, zlib, key, type or unpack error). The entry is a
        # cache of `_cut`, so computing again and overwriting it is correct.
        return None


def _store_sections(rel: str, key: list, text: str, secs: list[tuple[int, str, Counter, int, str]]) -> None:
    """Keep `secs` for `rel` beside the index, written whole or not at all:
    the plugin's server and the app can search one index folder at once."""
    if not all(text.startswith(part, off) for off, part, *_rest in secs):
        return  # a load rebuilds each part as its slice of the text: a rule that ever makes another part is not kept
    try:
        # gzip at level 1: 2.8 MB for the largest book of the library (1,198
        # pages, 7.8M characters) where level 6 is 2.4 MB at five times the
        # time to write, 0.10 s against 0.54 s (2026-11-28)
        raw = orjson.dumps({"key": key, "secs": [[off, len(part), title, tf] for off, part, tf, _dl, title in secs]})
        _paths.atomic_write_bytes(_sections_file(rel), zlib.compress(raw, 1, wbits=31), wait_until_on_disk=False)
    except (OSError, TypeError):
        # A folder that cannot hold it (read-only, full, removed by a rebuild
        # in another process) or a string JSON cannot encode (a path with
        # undecodable bytes): the search goes on with the sections in hand,
        # computed again next process. Raised, an OSError would read as the
        # document gone to `_search` and `_embed_units`, which drop it.
        pass


@tool(cls="atomic")
def silica_search(
    query: Annotated[str, Field(description="Concise question or description of the concept or behavior to find; preserve known names and identifiers")],
    folder: Annotated[str, Field(description="Only documents under this root-relative folder")] = "",
    k: Annotated[int, Field(description="Max hits")] = 5,
    per_doc: Annotated[int | None, Field(description="Max sections per document; left out, 2, and for a PDF half of `k`")] = None,
    width: Annotated[int, Field(description="Characters in each hit's window")] = 600,
    queries: Annotated[list[str] | None, Field(description="More query groups, each ranked on its own and fused with `query` by rank: the concept in one, its identifiers in another")] = None,
    exclude: Annotated[list[str] | None, Field(description="Paths already read: their documents leave the ranking, so the hits are the next best and `unseen` counts what is left")] = None,
    prop: Annotated[list[str] | None, Field(description=_PROP)] = None,
) -> dict:
    """For a question that names no identifier (what a behaviour is, where
    it is decided, why), call this before any grep (a Grep tool, or
    grep or rg in a shell), Glob or Read: it ranks
    passages and, in a source tree, the functions, methods, classes and
    constants themselves, by the question's words and their vectors.
    Do not grep for the words of a question; grep
    for an exact string or a symbol name you already know. Each hit carries
    its densest `width`-char window and line; a PDF's section is a page, so
    on a PDF hit widen `width` (1200-1500) rather than reading the page.
    `matched_terms` are the query terms in the hit; `coverage` is the share
    of the query's idf mass they carry (near 1 = every rare term matched,
    near 0 = only the common words); `terms_absent` are query terms found
    nowhere in the corpus, `terms_near` the corpus's closest spellings of
    them. `unseen` counts ranked documents not shown that match the query
    as well as the weakest shown; pass what you read as `exclude` for the
    next. `same_text` names other places holding a hit's exact text. No
    boolean "no answer" exists: read coverage and matched_terms and decide
    to stop or rephrase. A hit the dense leg alone
    found carries `dense` and coverage 0. In a source tree a hit's `section`
    is the symbol, `span` its lines, and `silica_read(path,
    section=<symbol>)` serves its body."""
    return _bad_prop(prop) or _run_search(query, folder, k, per_doc, width, queries, exclude, prop=prop, tell_properties=True)


def _run_search(query: str, folder: str = "", k: int = 5, per_doc: int | None = None, width: int = 600,
                queries: list[str] | None = None, exclude: list[str] | None = None,
                within: list[str] | None = None, prop: list[str] | None = None, tell_properties: bool = False) -> dict:
    """`silica_search` with an allow-list. Kept apart so the MCP tool's
    schema, which the agent pins, never shows `within`: the list is a
    caller's permission boundary, not a model's choice. `tell_properties` is
    the tool's, which has no list: the hint is of the whole root's notes."""
    asked = properties.parse_criteria(prop)
    allowed = _admission(within)
    scope = ""
    if folder.strip():
        try:
            scope = _rel(folder)
        except ValueError as e:
            # a link out of the root under a list searches a folder holding nothing, as a missing one does
            lexical_scope = _lexical_rel_in_root(folder) if allowed is not None else None
            if not lexical_scope:
                return _error("out_of_root", str(e))
            scope = lexical_scope
    from silica_core import embeddings
    embeddings.retry_warm_up()
    embeddings.wait_vectors()  # before the lock below, which the warm-up needs to finish
    walked: list[properties.Walked] = []
    unlisted: dict[str, str] = {}
    live, unextracted = _inventory(walked=walked if asked else None, unlisted=unlisted)
    if allowed is not None:
        # the whole root's `unextracted` would count a document whose sidecar sits outside the list, and
        # its `walked` a note outside it
        walked = []
        unextracted = _inventory(None, allowed, walked)[1]
    # A local-hybrid warm-up over a folder nothing has indexed yet: wait for
    # the first lexical index to land, this process's or another's, rather
    # than answer empty. Anything already on disk is served at once, even
    # while another process holds the build through its embedding phase.
    while index_state(live=live)["state"] == "cold" and embeddings.warmup_state()["state"] == "warming":
        embeddings.wait_lexical(0.5)
    # before the lock too: the first filter of a process reads every note
    notes = properties.read_notes(w for w in walked if _paths.in_folder(w[0], scope)) if asked else {}
    matched = properties.matching(notes, asked) if asked else None
    with _STORE_RW:
        reply = _search(query, scope, k, per_doc, width, queries, live, unextracted, _refused(live, unlisted), exclude, within,
                        None if matched is None else matched.paths)
    if matched is not None:
        reply["scope"].update(_prop_scope(prop, matched))
        if matched.barren:
            reply["scope"]["prop_values"] = properties.values_of(notes, matched.barren)
    elif tell_properties and (
            hint := _from_tally(_without_refused(live, unlisted), "", lambda tally: tally.hint(scope))):
        reply["scope"]["properties"] = hint
    return reply


def _both(passing: frozenset[str], permitted: Callable[[str], bool]) -> Callable[[str], bool]:
    return lambda key: key in passing and permitted(key)


_KEPT_DOCUMENTS: tuple[LexicalStore, int, set[str]] | None = None


def _documents_of(store: LexicalStore) -> set[str]:
    """The files the whole index holds something of, counted again only once it
    changed: from 39,000 units it was 15 ms of every search (2026-12-22)."""
    global _KEPT_DOCUMENTS
    kept = _KEPT_DOCUMENTS
    if kept is None or kept[0] is not store or kept[1] != store.changes:
        changes = store.changes  # before the count: a change during it is counted at the next
        kept = _KEPT_DOCUMENTS = (store, changes, {_split_key(p)[0] for p in store.paths()})
    return kept[2]


def _search(query: str, scope: str, k: int, per_doc: int | None, width: int, queries: list[str] | None,
            live: dict[str, float], unextracted: list[str], refused: dict[str, str], exclude: list[str] | None,
            within: list[str] | None, passing: frozenset[str] | None) -> dict:
    """`passing`, the notes a filter by property lets through, narrows what
    ranks and what is counted, and decides nothing else. Joined to `allowed` it
    would also say which files may be named, and the PDF a note was converted
    from passes no filter: every converted note would read `unverifiable`."""
    groups = [query] + [q for q in (queries or []) if q.strip()]
    # `within` is a confidentiality boundary (spec decision 3): `[]` scopes to
    # nothing, so every branch below tests `scoped`, never the list's truth.
    scoped = within is not None
    allowed = _admission(within)
    # The dense leg is the user's call, made at index time, not the caller's:
    # it runs whenever the vectors are there and the query may go to the
    # endpoint; otherwise the reply says why and the search stays lexical.
    from silica_core import codewords, embeddings
    warm = embeddings.warmup_state()
    leg: dict[str, Any]
    if not embeddings.enabled():  # first: a warm-up with no embedder builds the words' index alone
        leg = {"state": "off", **embeddings.words_only_hint()}
    elif warm["state"] == "warming":
        leg = {"state": "warming", "hint": "the vectors are building in the background; this search is lexical"}
    # with a static model too: one that did not load would be looked for on the network at every search
    elif warm["state"] == "failed" and (embeddings._local_model() or embeddings.load() is None):
        leg = {"state": "failed", "hint": warm["hint"]}
    elif embeddings.load() is None:
        leg = {"state": "no_vectors", "hint": "run `silica-core index --embed`"}
    elif host := embeddings.consent_needed():
        leg = {"state": "consent_required", "hint": f"the query would leave this machine for {host}: "
               "run `silica-core index --embed --allow-remote` once to allow it"}
    else:
        leg = {"state": "ready"}
        stale = (embeddings.load() or ({},))[0].get("stale_pdfs")
        hints = [f"{stale} PDF ranked by words alone: their vectors are from a version that cut the pages "
                 "in the wrong place; run `silica-core index --embed`" if stale else "", embeddings.no_vector_hint(),
                 # A build that stopped leaves the vectors it had, and the server may be back: whether it is, the question tells
                 f"the last build of the vectors did not end: {warm['hint']}" if warm["state"] == "failed" else ""]
        if said := "; ".join(filter(None, hints)):
            leg["hint"] = said
    if changed := embeddings.changed_model():
        leg["hint"] = f"{leg['hint']}; {changed}" if "hint" in leg else changed
    hybrid = leg["state"] == "ready"
    meta = _kept_meta()
    state = index_state(meta, live=live)
    # A note stamped without its source read (an index from before ADR-0181,
    # or a 0.13.0 process sharing this folder indexed it): a refresh with
    # nothing else to read reads those notes' heads (`_build_index`).
    read_at = meta.get("source_at", {})
    unsourced = meta.get("source_built_at") != meta.get("built_at") and any(
        read_at.get(r) != mt for r, mt in meta.get("stamps", {}).items() if r.lower().endswith(".md"))
    # However many too: none of these PDFs can be found, and nothing in a reply says so. Over the budget their words
    # alone: a search does not wait for their vectors, which the next server makes as it starts.
    left_out = state["state"] == "stale" and state["pending"] > STALE_BUDGET and _left_out(meta, live)
    if warm["state"] != "warming" and (
            state["state"] == "cold" or (state["state"] == "stale" and state["pending"] <= STALE_BUDGET)
            or (state["state"] == "ready" and (unsourced or not _unread_recounted(meta)))
            # however many: a unit is found by where it starts, and none starts where the older cut put it
            or _to_recut(meta, live) or left_out):
        # `wait=False`: another process mid-build is served around, not waited for
        state = build_index(embed=embeddings.lazy_embed() and not left_out, live=live, wait=False)["index"]
        meta = _kept_meta()
    # else: served as it is; `index` in the reply says stale and how far behind
    unit_allowed = _admission(within, units=True)
    if passing is not None:  # a set, and no realpath of its own: its paths come from the walk the list admitted
        unit_allowed = passing.__contains__ if unit_allowed is None else _both(passing, unit_allowed)
    # One name, never the whole store beside its scoped view: every statistic
    # below (idf, bm25, len, paths, paths_with, query_idf, near) reads `store`,
    # so none of them can reach a document outside the list by a missed rename.
    store: LexicalStore | ScopedStore = (
        get_store(_index_name()) if unit_allowed is None else get_store(_index_name()).within(unit_allowed))
    is_code = functools.cache(_is_code)  # asked of every unit ranked: 35,000 of them in 2,900 files
    group_terms = [set(_tokens(q)) for q in groups]
    idf = store.idf(set().union(*group_terms))
    known = {t: v for t, v in idf.items() if v is not None}
    absent = sorted(t for t, v in idf.items() if v is None)
    # A term found nowhere weighs what BM25 gives a term at df=0, the heaviest
    # in the corpus, so a query whose rare words are all absent reads low even
    # when its one surviving word matches: measured 2026-09-08, "kubernetes
    # ingress controller nginx annotations" read coverage 1.0 on "annotations".
    idf_absent = math.log(1 + (len(store) + 0.5) / 0.5)
    mass = (sum(known.values()) + idf_absent * len(absent)) or 1.0
    rankings = [[d for d in store.bm25(q) if not scope or _paths.in_folder(d[0], scope)] for q in groups]
    # What the search could see: a relevant document among the unconverted or
    # the failed never ranks, and a term the corpus holds may still be absent
    # from the folder. `in_folder` with an empty folder is the whole root.
    # `unconverted` counted only the PDFs found empty until 2026-11-04, so a
    # folder of .docx contracts read `docs 0, unconverted 0`: an absence the
    # search had no right to imply (survey card C1, silica-agent's docs).
    unread = [r for r in _unread_rows(scope, unextracted, refused, allowed) if passing is None or r["path"] in passing]
    docs = _documents_of(store) if isinstance(store, LexicalStore) and not scope else {
        _split_key(p)[0] for p in store.paths() if not scope or _paths.in_folder(p, scope)}
    # The pages of a ranked document that never rank, in `silica_files`' shape: once a source, as there.
    partly = {meta.get("sources", {}).get(p, p): n for p, n in meta.get("unread_pages", {}).items() if p in docs}
    visible = {
        "folder": scope,
        "docs": len(docs),
        "unconverted": sum(1 for r in unread if r["status"] == "unconverted"),
        "failed": sum(1 for r in unread if r["status"] == "failed")}
    if within is not None:
        visible = {"within": len(within), "docs": visible["docs"], "unconverted": visible["unconverted"],
                   "failed": visible["failed"]}
    if partly:
        visible["unread_pages"] = {"files": len(partly), "pages": sum(partly.values())}
    # Not named here: through this surface deepseek-v4-flash-0731 called a
    # folder of unread .docx silent in 0 of 20 turns even before this fix,
    # with the count at 0 and no path named, because it asks silica_files
    # itself; the paths fixed nothing measurable (probe p1, 2026-11-04).
    # `silica_files(status=...)` and `unreadable()` name them.
    absent_in_scope = sorted(t for t in known
                             if not any(_paths.in_folder(p, scope) for p in store.paths_with(t)))
    dense: dict[str, float] = {}  # a note's best section cosine, a code unit's own
    dense_order: list[str] = []
    units_ranked: set[str] = set()  # by the vectors: names known to be units of code
    dense_secs: dict[tuple[str, int], float] = {}
    if hybrid:
        try:
            dense_secs = embeddings.section_cosines(query, live)
        except Exception as e:  # the endpoint is the extension's business: the reply says so, the search stays lexical
            leg, hybrid = {"state": "failed", "hint": f"embeddings failed: {e}"}, False
        else:
            # the vectors cover the whole root; ranking is per section, so
            # dropping the rest after it leaves the allowed cosines as they are
            if passing is not None:
                dense_secs = {key: c for key, c in dense_secs.items() if key[0] in passing}
            if allowed is not None:
                dense_secs = {key: c for key, c in dense_secs.items() if allowed(key[0])}
            # the dense ranking at the store's granularity: a note by its best
            # section, a code file unit by unit, so the fusion ranks like keys
            names = _unit_names(is_code)
            in_scope = dense_secs if not scope else {
                (r, o): c for (r, o), c in dense_secs.items()
                if _paths.in_folder(names.get((r, o)) or (f"{r}#{o}" if is_code(r) else r), scope)}
            covered = set(map(operator.itemgetter(0), in_scope))
            coded = {r for r in covered if is_code(r)}
            dense = {names.get(key) or f"{key[0]}#{key[1]}": c for key, c in in_scope.items() if key[0] in coded}
            units_ranked = set(dense)
            for (r, _o), c in in_scope.items() if len(coded) < len(covered) else ():
                if r not in coded and c > dense.get(r, -2.0):
                    dense[r] = c
            dense_order = sorted(sorted(dense), key=dense.__getitem__, reverse=True)  # a tie falls to the path
            leg["docs"] = len(covered)
    fuse = hybrid or len(groups) > 1
    # A note that is a part of a file counts as that file wherever the search
    # says "document": the ranking, the pool and the per-document limit
    # (ADR-0181). A book cut into 38 part notes escaped all three and was
    # found 0.51 to 0.55 of the time against 0.72 as one PDF (gate G2,
    # 2026-11-28, 100 questions). A plain note, a PDF and a code unit are
    # their own source, so they rank as before.
    sources: dict[str, str] = meta.get("sources", {})
    # one ranking per group, plus the dense one: the fused order is by rank; a
    # note or unit keeps its best raw score and the union of its terms
    lex: dict[str, tuple[float, set]] = {p: (sc, m) for p, sc, m in rankings[0]}
    for ranking in rankings[1:]:
        for p, sc, m in ranking:
            sc0, m0 = lex.get(p, (0.0, set()))
            lex[p] = (max(sc0, sc), m0 | m)
    lists: list[list[str]] = [[p for p, _s, _m in ranking] for ranking in rankings]
    if hybrid:
        lists.append(dense_order)
    members: dict[str, dict[str, None]] = {}  # source -> its ranked notes or units, as an ordered set
    if sources or exclude:  # else each is its own source, and only the pooled ones are asked for
        for ranked in lists:
            for p in ranked:
                members.setdefault(sources.get(p, p), {})[p] = None
    # a source takes its best member's rank in each list before the fusion, so
    # a book's best words and its best vector may come from different parts
    by_source = [list(dict.fromkeys(sources.get(p, p) for p in ranked)) for ranked in lists] if sources else lists
    if not fuse:
        ranked_sources = by_source[0]
    else:
        fused = _rrf(by_source)
        # an exact tie falls to the smallest note's path, as 0.13.0 broke it by
        # the note's own: by the source key a converted note sorted as its PDF
        by_name = sorted(fused, key=lambda s: min(members[s])) if sources else sorted(fused)
        ranked_sources = sorted(by_name, key=fused.__getitem__, reverse=True)
    # What the caller already read leaves the ranking before the cut, so the
    # pool and the hits are the next best rather than the same five again;
    # a path that names nothing ranked is no error, it simply removes nothing.
    # A note read leaves its source, which keeps the rank its notes earned; a
    # source named by its own path leaves whole, with every note of it, the
    # file itself too when it is indexed beside its parts.
    gone: set[str] = set()
    left: list[str] = []  # the notes and units that left, whose texts a hit may not repeat
    if exclude:
        drop = set()
        for x in exclude:
            try:
                drop.add(_rel(x))
            except ValueError:
                continue  # outside the root ranks nothing anyway
        for s, ms in members.items():
            kept = {} if s in drop else {p: None for p in ms if _split_key(p)[0] not in drop}
            left += [p for p in ms if p not in kept]
            gone |= {_split_key(p)[0] for p in ms if p not in kept}  # what left, not what was named
            members[s] = kept
        ranked_sources = [s for s in ranked_sources if members[s]]
    # In code a source is one function, so code has places of its own: beside
    # whole notes it took them all, and with fourteen languages more cut by
    # function the note a heading came from was in the first five for 0.84 of
    # 337 headings, 0.93 before and with this (29 repositories, 2026-12-22).
    # One file can hold every place of code too, a file named in the question
    # above all (`_path_words`), and `per_doc` then leaves most of `k` empty:
    # they go on until they span `k` files
    candidates = sum(map(len, members.values())) if sources or exclude else len(ranked_sources)
    pooled: list[str] = []
    files: set[str] = set()  # of the pooled units
    code_places, note_places = max(5 * k, 10), _pool(k)
    for s in ranked_sources:
        if code_places <= 0 and len(files) >= k:
            if note_places <= 0:
                break
            if s in units_ranked:  # the last note may be behind 30,000 of them
                continue
        rel = _split_key(s)[0]
        if not is_code(rel):
            if note_places > 0:
                pooled.append(s)
            note_places -= 1
        elif code_places > 0 or (len(files) < k and rel not in files):
            pooled.append(s)
            files.add(rel)
            code_places -= 1
    if not (sources or exclude):
        members = {s: {s: None} for s in pooled}
    # a pooled source scores as its best note and matches every term any of its notes does
    top = [(s, max(lex.get(p, (0.0, set()))[0] for p in members[s]),
            set().union(*(lex.get(p, (0.0, set()))[1] for p in members[s]))) for s in pooled]
    text_all = " ".join(groups)
    secs: list[tuple[str, int, str, Counter, int, str]] = []
    cosines: dict[tuple[str, int], float] = {}  # the pool's part of `dense_secs`, by where each section starts in the text read here
    texts: dict[str, str] = {}
    # A pooled part with no section (a list of parts, ADR-0181) is never a hit,
    # so counted `unseen` it held the count above 0 through every `exclude`
    unshowable: set[str] = set()
    # Every ranked note of a pooled source is scored, not its best few: the
    # answering page of a book may sit in a part that ranks low among its
    # parts. A part is tokenized once per version and then served from
    # `_section_cache` or its entry on disk (`_sections_of`), so the cost is at
    # first contact: 3.9 s for 231 parts, 6.7M characters (G2's books, a broad
    # query, 2026-11-28), and 0.026 s for the same again in memory.
    for source, _score, _matched in top:
        for path in members[source]:  # every ranked note of the source, not only its best
            rel = _split_key(path)[0]
            try:
                texts[rel], parts = _sections_of(path)
            except OSError:
                continue
            if not parts and path in sources:  # a plain note, a PDF, a code unit: `unseen` as on 0.13.0
                unshowable.add(path)
            secs.extend((rel, off, part, tf, dl, title) for off, part, tf, dl, title in parts)
            cosines.update(((rel, off), dense_secs[name]) for off, _part, _tf, _dl, title in parts
                           if (name := (rel, _vector_name(rel, off, title))) in dense_secs)
    avg = (sum(s[4] for s in secs) / len(secs)) if secs else 1.0
    weights, rarity = store.query_idf(_query_terms(text_all)), known
    if pages := [(rel, tf) for rel, _off, _part, tf, _dl, _title in secs if rel.lower().endswith(".pdf")]:
        weights, rarity = _page_idf(store, weights, pages), _page_idf(store, known, pages)

    def bm25(tf: Counter, dl: int, terms: set) -> float:
        return sum(rarity[t] * (tf[t] * (K1 + 1)) / (tf[t] + K1 * (1 - B + B * dl / avg)) for t in terms)

    # every section of the pool that some leg can rank: a lexical match in any
    # group, or (hybrid) a vector; `scored` keeps what the reply shows
    scored: dict[tuple[str, int], tuple[float, str, set, str]] = {}
    lengths: dict[tuple[str, int], int] = {}
    per_group: list[list[tuple[float, tuple[str, int]]]] = [[] for _g in groups]
    for path, off, part, tf, dl, title in secs:
        matched = {t for t in known if tf.get(t)}
        key = (path, off)
        if not matched and key not in cosines:
            continue
        scored[key] = (bm25(tf, dl, matched), part, matched, title)
        lengths[key] = dl
        for gi, tg in enumerate(group_terms):
            mg = {t for t in tg if t in matched}
            if mg:
                per_group[gi].append((bm25(tf, dl, mg), key))
    if not fuse:
        order = sorted(scored, key=lambda key: (-scored[key][0], key[0], key[1]))
        fused_secs = _rrf([order])
    else:
        sec_lists: list[list[Any]] = [[key for _s, key in sorted(g, key=lambda x: (-x[0], x[1]))] for g in per_group]
        if hybrid:
            sec_lists.append([key for key, _c in sorted(((key, c) for key, c in cosines.items() if key in scored),
                                                        key=lambda kv: (-kv[1], kv[0]))])
        fused_secs = _rrf(sec_lists)
        order = sorted(fused_secs, key=lambda key: (-fused_secs[key], key[0], key[1]))
    # Code changes places with code alone: ordered with the notes, a note was
    # first for 0.34 of the questions it answers, against 0.81 (2026-12-22).
    # The places are those `per_doc` lets a unit be shown at, as many in any
    # order; the units past it go last, where the loop below leaves them out
    code = {key: fused_secs[key] for key in order if _is_code(key[0])}
    if code and hybrid and embeddings._local_model():
        if why := codewords.unavailable():
            leg = {**leg, "code_words": why}
        else:  # counted twice: with one vote the gain on code was 0.030, with two 0.036 (32 repositories, 2026-12-22)
            learned = dict(zip(code, codewords.scores(text_all, [scored[key][1] + _path_words(key[0]) for key in code])))
            for key, vote in _rrf([sorted((key for key in code if learned[key]), key=lambda key: (-learned[key], key))]).items():
                code[key] += 2 * vote

    def within_per_doc(units: list[tuple[str, int]]) -> list[tuple[str, int]]:
        shown: Counter = Counter()
        kept = []
        for key in units:
            shown[key[0]] += 1
            if shown[key[0]] <= (_sections_shown(key[0], k) if per_doc is None else per_doc):
                kept.append(key)
        return kept

    ordered_code = _code_ordered(code, {key: scored[key][3] for key in code}, groups)
    places, to_show = set(within_per_doc(list(code))), within_per_doc(ordered_code)
    in_order, shown_code = iter(to_show), set(to_show)
    every_unit = iter(ordered_code)  # what the reranker reads: `per_doc` cuts the order it makes, not what it is sent
    to_rerank = [next(every_unit) if key in code else key for key in order]
    order = [next(in_order) if key in code else key for key in order if key in places or key not in code]
    order += [key for key in ordered_code if key not in shown_code]
    from silica_core import rerank
    rerank_leg: dict[str, Any] | None = None  # off, the reply has no `rerank` key: byte for byte the one before the pass
    rerank_scores: dict[tuple[str, int], float] = {}
    if rerank.enabled():
        reranked, rerank_leg, rerank_scores = _reranked(query, to_rerank, max(k, CONFIG.rerank_pool), scored, text_all,
                                                        weights)
        if rerank_leg["ran"]:
            order = reranked
    hits: list[dict] = []
    seen: dict[str, int] = {}
    versions: dict[str, str] = {}  # the hash silica_read checks, from the text already in hand
    conversions: dict[str, tuple[str | None, str | None]] = {}
    read_away = _texts_by_length(left, set(lengths.values()))
    taken: dict[int, dict[bytes, int]] = {}  # length in words -> fingerprint -> the index of the hit it is in
    # Else a file with its `per_doc` hits came back from its twin with a third
    # (40 of 112 freed places on 120 searches, 2026-12-17)
    held_back: dict[int, set[bytes]] = {}
    copies: dict[int, list[dict]] = {}
    copied: set[str] = set()  # the paths a copy came from, and below those with a section that is none
    not_copies: set[str] = set()
    for key in order:
        path, off = key
        score, part, matched, title = scored[key]
        # Code is left as it is: one function in two files is two places to change
        if not _is_code(path) and ((dl := lengths[key]) in taken or dl in read_away or dl in held_back):
            fingerprint = _fingerprint(part)
            if (fingerprint in read_away.get(dl, ()) or fingerprint in taken.get(dl, {})
                    or fingerprint in held_back.get(dl, ())):
                copied.add(path)
                if fingerprint in taken.get(dl, {}):
                    copies.setdefault(taken[dl][fingerprint], []).append({"path": path, "section": title})
                continue
        doc = sources.get(path, path)  # two parts of one book are two sections of one document
        if seen.get(doc, 0) >= (_sections_shown(path, k) if per_doc is None else per_doc):
            not_copies.add(path)
            if not _is_code(path):
                held_back.setdefault(lengths[key], set()).add(_fingerprint(part))
            continue
        if len(hits) == k:  # past `k` only copies are looked for, to be named
            not_copies.add(path)
            continue
        seen[doc] = seen.get(doc, 0) + 1
        o, window = best_window_spans(part, text_all, width, 1, weights, snap=True)[0]
        hit = {"path": path, "section": title,
               "line": texts[path].count("\n", 0, off + o) + 1,
               "version": versions.setdefault(path, _version(texts[path])),
               "score": round(score, 2), "matched_terms": sorted(matched),
               "coverage": round(sum(known[t] for t in matched) / mass, 2),
               # PDFium ends a PDF's lines with CRLF. Changed here and not in the kept
               # text, whose offsets the page map and the vectors on disk are written in.
               # The second: a window cut between the two characters.
               "window": window.replace("\r\n", "\n").removesuffix("\r")}
        if _is_code(path):  # the unit's lines, for a read of the whole symbol
            first = texts[path].count("\n", 0, off) + 1
            hit["span"] = [first, first + part.rstrip("\n").count("\n")]
        if key in cosines:
            hit["dense"] = round(cosines[key], 3)
        if key in rerank_scores:
            hit["rerank_score"] = round(rerank_scores[key], 3)
        if path.lower().endswith(".md"):
            # A converted note quotes its original as it was: when the PDF was
            # replaced since, the hit says so before anything is cited, not
            # only a read of the note (survey card C2, K08: six of nine).
            if path not in conversions:
                conversions[path] = _conversion_of(_root() / path, texts[path], allowed)
            src, src_state = conversions[path]
            if src_state:
                hit.update(source=src, source_state=src_state)
        if not _is_code(path):
            taken.setdefault(lengths[key], {}).setdefault(_fingerprint(part), len(hits))
        hits.append(hit)
        if len(hits) == k and not taken and not read_away and not held_back:
            break
    for i, named in copies.items():
        hits[i]["same_text"] = named[:_SAME_TEXT_NAMED]
        if len(named) > _SAME_TEXT_NAMED:  # a section every note has from one template would fill the reply
            hits[i]["same_text_count"] = len(named)
    excluded_keys = set(left)
    return {"root": str(_root()), "query": query, **({"queries": groups[1:]} if len(groups) > 1 else {}),
            "hits": hits,
            # the first k of the ranking plus any document a hit came from lower
            # down: enough to tell "right paper, wrong section" from "wrong
            # paper" without repaying the whole candidate list (43% of the reply
            # at 15 entries, measured 2026-09-08). A source of one ranked note
            # is listed as that note, as before ADR-0181; one of several under
            # its own path, with how many of its notes ranked
            "documents": [_listed(s, sc, m, members[s], texts, dense, known, mass, allowed)
                          for i, (s, sc, m) in enumerate(top)
                          if i < k or any(_split_key(p)[0] in versions for p in members[s])],
            # notes, not sources: what matched at all, and what a call with
            # `exclude` can still page through, parts of a shown book included
            "candidates": candidates,
            # only what matched a word: the vectors rank every other section too, and none of those reaches the bar
            **_unseen([(p, *found) for p, found in lex.items() if p not in unshowable and p not in excluded_keys],
                      hits, known, mass, copied - not_copies),
            **({"excluded": len(gone)} if exclude else {}),
            "terms_absent": absent,
            **({"terms_near": near} if (near := _terms_near(store, absent)) else {}),
            **({"terms_absent_in_scope": absent_in_scope} if scope and not scoped else {}),
            "scope": visible,
            "dense": leg,
            **({"rerank": rerank_leg} if rerank_leg else {}),
            # the counts (notes, pending, stale paths) are the whole root's
            "index": {"state": state["state"]} if scoped else state}


def _page_idf(store: LexicalStore | ScopedStore, terms: dict[str, float], pages: list[tuple[str, Counter]]) -> dict[str, float]:
    """BM25 idf of `terms`, all held by `store`, with each PDF of `pages`
    (path, words of the page) counted as its pages and any other document as
    one. Counted as files, a word in each of 14 PDFs weighs 0.03 however few
    pages hold it, and the window scan gives 1.0 to a word it does not know:
    the reranker was shown the part of a page densest in "what" and "does"."""
    pdfs = {rel for rel, _tf in pages}
    n = len(store) - len(pdfs) + len(pages)
    out = {}
    for t in terms:
        df = sum(p not in pdfs for p in store.paths_with(t)) + sum(t in tf for _rel, tf in pages)
        out[t] = math.log(1 + (n - df + 0.5) / (df + 0.5))
    return out


def _sections_shown(path: str, k: int) -> int:
    """How many sections of one document `k` hits hold when the caller does
    not say. A long PDF answers over several pages: at half of `k` page
    nDCG@10 went from 0.486 to 0.578 on 498 questions over 29 PDFs, and with
    no limit a question about two documents lost one of them (2026-12-22).
    Notes and code were not measured and stay at two."""
    return max(2, math.ceil(k / 2)) if path.lower().endswith(".pdf") else 2


_SAME_TEXT_NAMED = 5


def _fingerprint(part: str) -> bytes:
    """A section's text with the white space taken out, hashed: the same page
    saved twice differs in its line breaks, and a sign that differs is kept."""
    return hashlib.blake2b("".join(part.split()).encode("utf-8", "surrogatepass"), digest_size=16).digest()


def _texts_by_length(left: list[str], lengths: set[int]) -> dict[int, set[bytes]]:
    """The fingerprints of the sections of what `exclude` took out of this
    ranking, by length in words, for the lengths a hit may have alone: what
    was read is not served again from another file."""
    by_length: dict[int, set[bytes]] = {}
    for path in left:
        if _is_code(_split_key(path)[0]):
            continue
        try:
            _text, parts = _sections_of(path)
        except OSError:
            continue
        for _off, part, _tf, dl, _title in parts:
            if dl in lengths:
                by_length.setdefault(dl, set()).add(_fingerprint(part))
    return by_length


_PAGE_WINDOWS = 2  # how many windows the reranker reads of a page of a PDF


def _reranked(query: str, order: list[tuple[str, int]], pool: int,
              scored: dict[tuple[str, int], tuple[float, str, set, str]], text_all: str,
              weights: dict[str, float]) -> tuple[list[tuple[str, int]], dict[str, Any], dict[tuple[str, int], float]]:
    """`order` with its first `pool` sections reordered by the cross-encoder
    and the rest behind them as they were, the reply's `rerank`, and each
    sent section's score. The pool is cut before `per_doc`, so the hit loop
    applies it to the new order as to the old. Each section goes as
    `<stem> › <heading>` and its `_WINDOW_CHARS` window densest in the
    query's words: the cross-encoder's measured budget, unsnapped as the
    kernel benchmarked it, where the hit's own window is the caller's width.
    A page of a PDF, three or four windows long in a report, sends up to
    `_PAGE_WINDOWS` and takes the better score; one that fits in them goes
    whole. Digits or a dense script can make that more tokens than the
    server takes, and then every section goes again with one window."""
    from silica_core import embeddings, rerank
    if host := rerank.refused_host():
        return order, {"ran": False, "why": f"SILICA_RERANK_BASE_URL names {host}, not this machine: "
                       "the reranker runs on loopback only, so nothing was sent"}, {}
    head = order[:pool]
    if not head:
        return order, {"ran": False, "why": "no section ranked, nothing to rerank"}, {}

    def scores(page_windows: int) -> list[float]:
        sent = []
        for i, (path, off) in enumerate(head):
            _score, part, _matched, title = scored[(path, off)]
            n = page_windows if path.lower().endswith(".pdf") else 1
            sent += [(i, embeddings.unit_text(_stem(path), title, window))
                     for _off, window in best_window_spans(part, text_all, _WINDOW_CHARS, n, weights)]
        best = [-math.inf] * len(head)
        for (i, _doc), score in zip(sent, rerank.scores(query, [doc for _i, doc in sent])):
            best[i] = max(best[i], score)
        return best
    try:
        try:
            got = scores(_PAGE_WINDOWS)
        except rerank.TooLong:
            got = scores(1)
    except Exception as e:  # down, slow, refused or malformed: the fused order is still a right answer, and the reply says why
        return order, {"ran": False, "why": f"rerank failed, fused order kept: {type(e).__name__}: {e}"}, {}
    by_score = sorted(range(len(head)), key=lambda i: -got[i])  # stable: a tie keeps the fused order
    return ([head[i] for i in by_score] + order[len(head):],
            {"ran": True, "model": CONFIG.rerank_model, "pool": len(head)},
            {head[i]: got[i] for i in range(len(head))})


def _listed(source: str, score: float, matched: set, members: dict[str, None], texts: dict[str, str],
            dense: dict[str, float], known: dict[str, float], mass: float,
            allowed: Callable[[str], bool] | None = None) -> dict:
    """A `documents` row for a ranked source. A source of several notes is
    listed with `parts`, how many of its notes ranked (ADR-0181), and its best
    cosine, under its own path or its best-ranked note's; a source of one as
    that note or unit."""
    # The source's own path only when it is a file here: a named PDF may not
    # have arrived, may be gone, or may be outside the root ("/" keys).
    # Under an allow-list a source outside it is not there, as in a root of only the list's files.
    here = len(members) > 1 and not source.startswith("/") and (allowed is None or allowed(source)) \
        and (_root() / source).is_file()
    key = source if here else next(iter(members))
    rel, off = _split_key(key)
    cosines = [dense[p] for p in members if p in dense]
    return {"path": rel, "score": round(score, 2), "matched_terms": sorted(matched),
            "coverage": round(sum(known[t] for t in matched) / mass, 2),
            **({"line": texts[rel].count("\n", 0, off) + 1} if off is not None and rel in texts else {}),
            **({"dense": round(max(cosines), 3)} if cosines else {}),
            **({"parts": len(members)} if len(members) > 1 else {})}


_NEAR_TERMS = 5  # absent terms looked up per search: ~7 ms each on an 87k-term vocabulary


def _terms_near(store, absent: list[str]) -> dict[str, list[str]]:
    """For each absent word of four letters or more, the corpus's closest
    spellings: an absent term says the folder never uses the word, not which
    word it uses instead (K04, five of nine models in the 2026-11-04 survey).
    Lexical and offered, never substituted: the caller decides whether
    `neuroscience` is what `neurosience` meant. A misspelt surname among
    200 contacts went unanswered in 14 of 20 turns without it and 0 with it
    on deepseek-v4-flash-0731 (probe p5b, 2026-11-04); a misspelt common
    word the model fixes on its own (p5)."""
    out: dict[str, list[str]] = {}
    for t in [t for t in absent if len(t) >= 4 and not t.isdigit()][:_NEAR_TERMS]:
        if close := store.near(t):
            out[t] = close
    return out


def _unseen(docs: list, hits: list[dict], known: dict[str, float], mass: float,
            only_copies: set[str] | frozenset[str] = frozenset()) -> dict:
    """`unseen`: the ranked documents no hit came from whose own coverage is
    at least that of the weakest document a lexical hit came from. A count
    of the whole ranking would always be large (BM25 ranks every document
    holding one query word: 21,500 candidates on silica-agent's tree), so
    the bar is the reply's own: zero means nothing left ranks as strongly
    as what was shown. Absent when no hit matched a word, the dense leg's
    alone giving no bar. Seven of nine models in the 2026-11-04 survey asked
    to know what remains unseen before they stop (K05); `exclude` pages on.
    On a 50-item list under the reference loop's 12,000-character result cap,
    deepseek-v4-flash-0731 finished it either way but spent 318,535 prompt
    tokens and 21.9 tool calls a turn without these, 122,182 and 10.0 with
    them (probe p2c recheck, 2026-11-05)."""
    cov: dict[str, float] = {}
    for p, _sc, m in docs:
        rel = _split_key(p)[0]
        c = sum(map(known.__getitem__, m)) / mass
        if c > cov.get(rel, -1.0):
            cov[rel] = c
    shown = {h["path"] for h in hits}
    bar = min((cov[r] for r in shown if cov.get(r, 0.0) > 0), default=None)
    if bar is None:
        return {}
    # a document whose ranked sections all repeat a hit's or an excluded file's text holds nothing left to read
    return {"unseen": sum(1 for r, c in cov.items() if r not in shown and r not in only_copies and c >= bar)}


# ---------------------------------------------------------------------------
# 3. read
# ---------------------------------------------------------------------------

def _served(rel: str, allowed: Callable[[str], bool] | None = None, asked: str = "") -> dict:
    """The text `silica_read` serves for `rel`, and what it says about it: a
    note's own text, a binary source's sidecar, a PDF's text layer, or the
    error a read returns. One place, so `version_of` cannot drift from the
    version a read checks. A file outside an allow-list is answered before
    the disk is asked, with the words of a file that is not there, named as
    `asked` (`_missing_name`)."""
    root = _root()
    full = root / rel
    if (allowed is not None and not allowed(rel)) or not full.is_file():
        return _error("not_found", f"{_missing_name(asked or rel, rel, allowed)} is not a file under {root}")
    pages: list[dict] = []
    source, paged, source_state = None, False, None
    if full.suffix.lower() != ".pdf" and _is_text(full):
        text = _read(full)
        if full.suffix.lower() == ".md":
            source, source_state = _conversion_of(full, text, allowed)
    else:
        sidecar = full.with_suffix(".md")
        # a sidecar outside the list is not beside the file, as in a root without it
        admitted = _sidecar_of(full, allowed)
        stands = admitted and _kept_verdict(rel, full, admitted, _kept_meta().get("beside", {}), allowed)
        if admitted and stands is None:
            stands = _stands(_judge(rel, full, admitted), allowed)
        if stands:
            text = _read(sidecar)
            source_state = _source_state(full, text)
            source, rel = rel, sidecar.relative_to(root).as_posix()
        elif full.suffix.lower() == ".pdf":
            text, pages, reason = _pdf_text(rel, full)
            if not text:
                return _error("unconverted", f"{reason} in {rel}; run `silica-core import {rel}`")
            source, paged = rel, True
        else:
            return _error("unconverted", f"no extracted text beside {rel}; run `silica-core import {rel}`")
    return {"path": rel, "text": text, "pages": pages, "paged": paged, "source": source,
            "source_state": source_state}


def _marked_page(text: str, section: str, rel: str) -> tuple[int, int | None] | None:
    """(first line, last line or None for the end) of the page `section`
    names (`p. 326`) by its marker in a note (ADR-0181), or None. The page
    runs to the next marker, never to the next heading of the outline: a
    page's own text often reads as one, and on 0.13.0 a setext heading inside
    a page cut a read of `p. 326` to 12 characters (gate G2, 2026-11-28).
    Exact, so `p. 3` is never `p. 32`. Lines are counted as `str.splitlines`
    counts them, the way the read slices, not by "\\n"."""
    m = _PAGE.fullmatch(section.strip())
    if not m or _is_code(rel):
        return None
    marks = _page_marks(text)
    at = next((i for i, (_off, n) in enumerate(marks) if n == int(m.group(1))), None)
    if at is None:
        return None
    end = len(text[:marks[at + 1][0]].splitlines()) if at + 1 < len(marks) else None
    return len(text[:marks[at][0]].splitlines()) + 1, end


def _linked_parts(listed: str, text: str) -> list[str]:
    """Where the parts a list links would be: the folder named as the list,
    where a cut writes them, then beside it, then at their own path."""
    here = Path(listed).parent
    links = dict.fromkeys(m.group(1).strip() for m in _WIKILINK.finditer(text))
    return list(dict.fromkeys((at / f"{t}.md").as_posix() for t in links for at in (here / Path(listed).stem, here, Path())))


def _part_with_page(source: str, listed: str, text: str, section: str,
                    allowed: Callable[[str], bool] | None = None) -> str | None:
    """The part note whose marker opens the page `section` names, when
    `listed`, the note `source` is served from, is its list of parts
    (`_lists_parts`); else None. A read of the file served that list and no
    page (ADR-0181). A candidate is kept only when it names `source` and
    marks that page. The list's links are looked for where a cut writes them
    (the folder named as the list, then beside it) and at their own path,
    not by a walk of the root: resolving them as a write's lint does was
    6.6 s a read on a root of 109,304 documents (~/Documents, warm,
    2026-11-28). Parts moved elsewhere are found by the index's map once it
    has read them; right after a cut that map has not met them yet, which
    is why it is not the first place looked."""
    if not _PAGE.fullmatch(section.strip()) or not _lists_parts(listed, text):
        return None
    near = _linked_parts(listed, text)

    def candidates():
        yield from near
        yield from sorted(n for n, s in _load_meta().get("sources", {}).items() if s == source and n not in near)

    for cand in candidates():
        try:
            rel = _rel(cand)
            if allowed is not None and not allowed(rel):
                continue  # before the read: a part outside the list serves no page, and is not opened
            part = _read(_root() / rel)
        except (ValueError, OSError):
            continue  # a link out of the root, or no note there: not a part to serve the page from
        if _source_of(rel, part) == source and _marked_page(part, section, rel) is not None:
            return rel
    return None


def version_of(path: str, within: list[str] | None = None) -> str | None:
    """The `version` `silica_read` would serve for `path` now, or None when
    the read would refuse (missing, outside the root, unconverted, outside
    the allow-list `within`). For a harness that remembers a citation and
    checks it later: compare with the version it kept instead of hashing the
    file its own way."""
    allowed = _admission(within)
    try:
        served = _served(_rel(path), allowed)
    except ValueError:
        return None
    return None if "error" in served else _version(served["text"])


@tool(cls="atomic")
def silica_read(
    path: Annotated[str, Field(description="Root-relative file path (from silica_files or a search hit)")],
    start: Annotated[int, Field(description="First line, 1-based")] = 1,
    end: Annotated[int, Field(description="Last line; 0 = to the end, under max_chars")] = 0,
    section: Annotated[str, Field(description="Serve this heading's section instead (exact title or unique prefix)")] = "",
    max_chars: Annotated[int, Field(description="Cap on the served text")] = 16000,
    expect_version: Annotated[str, Field(description="Refuse with error.changed when the file's version differs")] = "",
) -> dict:
    """Read a located slice before citing it: lines `start..end`, one
    `section` by heading, a PDF page, or the whole file when it fits
    `max_chars`, always with the outline and a `version`;
    `truncated` and `next_start` say how to continue. A PDF is served from
    its own text layer, page by page: `section="p. 8"` serves one page —
    the whole page, ~1.2k tokens (measured 2026-09-09), so ask for it to cite
    a passage a search located, and widen the search's `width` to explore —
    `pages` counts them, `page_map` gives the pages the slice covers, and
    `extract_path` is that text on disk, for grep and the harness's own
    reader (a cache, rebuilt when the PDF changes, under no `version`
    guard). A PDF or office file with a `.md` extracted beside it is served
    from that instead, and `source_state` says whether the original still
    hashes to what the conversion recorded: `stale` means the PDF changed
    and the `.md` did not, `unverifiable` that the sidecar records no hash or
    its original is gone. Reading the `.md` itself, the path a search hit
    carries, reports the same `source` and `source_state`. When that `.md`
    lists the PDF's parts, `section="p. 8"` is served from the part that
    holds the page: cite the reply's `path` and carry its `version`.
    Either way `source` names the original, and a PDF
    with no readable text layer is `error.unconverted`. Carry
    `version` forward as `expect_version` to be refused instead of reading
    different bytes under an old citation; `version` is the served text's,
    never the original's."""
    return _run_read(path, start, end, section, max_chars, expect_version)


def _run_read(path: str, start: int = 1, end: int = 0, section: str = "", max_chars: int = 16000,
              expect_version: str = "", within: list[str] | None = None) -> dict:
    """`silica_read` with an allow-list. Kept apart so the MCP tool's schema
    never shows `within`. A file outside it, and every file the read would
    serve in its place (a sidecar, a part, an original), answers as one that
    is not there; a `source` outside it is not named."""
    from silica_core.sources.convert import page_list, page_ranges

    allowed = _admission(within)
    root = _root()
    try:
        rel = _rel(path)
    except ValueError as e:
        return _escape_error(path, e, allowed, "a file")
    served = _served(rel, allowed, path)
    if "error" in served:
        return served
    if section.strip() and served["source"] == rel != served["path"] \
            and (part := _part_with_page(rel, served["path"], served["text"], section, allowed)):
        # A page of a file whose parts exist is read from the part, so the
        # reply's path, lines and version are of the bytes served (ADR-0181)
        return _run_read(part, start, end, section, max_chars, expect_version, within)
    rel, text, pages, source, source_state = (served["path"], served["text"], served["pages"],
                                              served["source"], served["source_state"])
    paged = served["paged"]
    noted = page_ranges(_unread_pages(rel, root / rel)) if paged else _noted_unread(text)
    version = _version(text)
    if expect_version and expect_version != version:
        return _error("changed", f"{rel} is now version {version}", version=version)
    lines = text.splitlines()
    # An extracted text layer is not markdown: its pages are the structure, and
    # scanning it for `#` would read a paper's own markdown examples as headings.
    page_starts = [(p["page"], p["line"]) for p in pages] if paged else []
    if paged:
        outline = []
    elif _is_code(rel):
        # symbols, methods included while the file is small enough that the
        # table stays a fraction of the read (a 500-symbol module lists its classes)
        outline = _code_outline(rel, text)
        if len(outline) > 150:
            outline = [h for h in outline if h["level"] == 1]
    else:
        outline = [{"level": h["level"], "title": h["text"], "line": text.count("\n", 0, h["pos"]) + 1}
                   for h in parse_headings(text)]
    if section.strip() and paged:
        m = _PAGE.fullmatch(section.strip())
        if not m or not 1 <= int(m.group(1)) <= len(page_starts):
            return _error("not_found", f"no page matches {section!r}", pages=len(page_starts))
        n = int(m.group(1))
        start = page_starts[n - 1][1]
        end = page_starts[n][1] - 2 if n < len(page_starts) else len(lines)
        if n in page_list(noted) and not "".join(lines[start - 1:end]).strip():  # a title over a figure is still served
            return _unread_error(n, rel)
    elif section.strip() and (at := _marked_page(text, section, rel)) is not None:
        start, end = at[0], at[1] or len(lines)
    elif section.strip():
        want = section.strip().casefold()
        idx = [i for i, h in enumerate(outline) if h["title"].casefold() == want] or \
              [i for i, h in enumerate(outline) if h["title"].casefold().startswith(want)]
        if not idx and (m := _PAGE.fullmatch(section.strip())) and int(m.group(1)) in page_list(noted):
            return _unread_error(int(m.group(1)), source or rel)
        if not idx:
            return _error("not_found", f"no heading matches {section!r}", outline=outline)
        if len(idx) > 1:
            return _error("bad_argument", f"{len(idx)} headings match {section!r}; be exact", outline=outline)
        h = outline[idx[0]]
        start = h["line"]
        end = h.get("end_line") or next((o["line"] - 1 for o in outline[idx[0] + 1:] if o["level"] <= h["level"]), len(lines))
        if not _is_code(rel) and (marks := _page_marks(text)):
            # A heading inside a marked page ends with that page: by the outline
            # alone it ran on through the pages after it (ADR-0181). A part's own
            # title, above its first marker, is no page's and runs as it did.
            at = parse_headings(text)[idx[0]]["pos"]
            if marks[0][0] < at and (nxt := next((off for off, _n in marks if off > at), None)) is not None:
                end = min(end, len(text[:nxt].splitlines()))
    start = max(1, start)
    end = len(lines) if end <= 0 else min(end, len(lines))
    out: list[str] = []
    size, truncated = 0, False
    for line in lines[start - 1:end]:
        if size + len(line) + 1 > max_chars:
            truncated = True
            break
        out.append(line)
        size += len(line) + 1
    served_end = start + len(out) - 1 if out else start - 1
    return {"root": str(root), "path": rel, "version": version, "start": start, "end": served_end,
            "text": "\n".join(out), "truncated": truncated,
            "next_start": served_end + 1 if truncated else None,
            "outline": outline, "source": source, "source_state": source_state,
            "pages": len(page_starts) if paged else None,
            **({"unread_pages": noted} if noted else {}),
            # the page the slice opens on, plus every page that starts inside it:
            # a 500-page book must not spend a page table on every read
            "page_map": [{"page": n, "line": ln} for n, ln in
                         [pl for pl in page_starts if pl[1] <= start][-1:]
                         + [pl for pl in page_starts if start < pl[1] <= served_end]] if paged else None,
            "extract_path": str(_extract_cache(rel)) if paged else None}


# ---------------------------------------------------------------------------
# 4. code_pack
# ---------------------------------------------------------------------------

@tool(cls="atomic")
def silica_code_pack(
    target: Annotated[str, Field(description="Root-relative source path, optionally narrowed with '#Class', '#Class.member' or '#L<line>' (the symbol whose declaration spans that line)")],
    budget_chars: Annotated[int, Field(description="Character budget for the whole pack; the target is always served")] = 24000,
    sections: Annotated[list[str] | None, Field(description="Sections besides the target: any of 'hierarchy', 'callers', 'references', 'neighborhood', 'external', 'importers'. Empty = all")] = None,
) -> dict:
    """Use before editing or explaining a source file, or when a traceback or
    a diff names `file:line`: one call serves the file, a `#Class.member`, or
    the symbol at `#L<line>`, with its supertypes, extenders, callers, its
    other uses (references, TS/JS), the signatures it names, external
    dependencies and importers, inside a character budget. Static AST only, same repo state, same bytes. Check
    `truncated` before treating the target as complete; `dropped` names what
    did not fit. `languages` lists the parsers this install has."""
    from silica_core.kernel.code import codepack
    from silica_core.kernel.code.codeast import EXTENSION_MAP

    try:
        pack = codepack.code_pack(str(_root()), target, budget_chars, sections=sections or None)
    except (ValueError, OSError) as e:
        return _error("bad_argument", str(e))
    return {"root": str(_root()), **pack, "languages": sorted(set(EXTENSION_MAP.values()))}


# ---------------------------------------------------------------------------
# 5. write_note
# ---------------------------------------------------------------------------

def _name_map() -> dict[str, str]:
    """Wikilink resolution the way Obsidian does it: by note stem (case-
    insensitive), or by root-relative path with or without `.md`."""
    out: dict[str, str] = {}
    for rel in _note_paths():
        out.setdefault(Path(rel).stem.casefold(), rel)
        out[rel.casefold()] = rel
        out[rel[:-3].casefold()] = rel
    return out


def _lint(rel: str, content: str) -> list[dict]:
    from silica_core.kernel.link.ast import _balanced

    out = [{"kind": "structure", "target": v, "line": 0} for v in _balanced(content)]
    names = _name_map()
    for m in _WIKILINK.finditer(content):
        target = m.group(1).strip()
        if target.casefold() not in names:
            out.append({"kind": "unresolved_link", "target": target,
                        "line": content.count("\n", 0, m.start()) + 1})
    return out


def _unescape(body: str) -> str:
    r"""Decode a body the model escaped twice: no real newline anywhere and a
    literal \n where each one belonged. Measured through `silica-core repl` on a
    local gemma4:e4b, which escapes its tool arguments twice, so json.loads
    hands over backslash-n and the note lands as a single line. A single real
    newline means the model got it right and the body is left alone, which is
    what keeps a fenced code block containing \n intact.

    ponytail: three replaces, not codecs unicode_escape — that one also eats a
    lone backslash and every \x and \u a note is entitled to contain.
    """
    if "\n" in body or "\\n" not in body:
        return body
    return body.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t")


@tool(cls="atomic")
def silica_write_note(
    path: Annotated[str, Field(description="Root-relative path of the note (.md added when missing)")],
    body: Annotated[str, Field(description="Markdown body, written as given; a body escaped twice (no real newline, \\n in their place) is decoded first")],
    frontmatter: Annotated[dict[str, Any] | None, Field(description="Optional YAML frontmatter, serialised on top of the body")] = None,
    expect_version: Annotated[str, Field(description="Refuse with error.changed unless the existing file has this version")] = "",
    create_only: Annotated[bool, Field(description="Refuse when the file already exists")] = False,
) -> dict:
    """Write one note atomically, as given, then lint it: `lint` lists
    structural violations and unresolved wikilinks. Refuses to overwrite
    when `expect_version` does not match or when `create_only` is set and
    the file exists. Undo is git; the core keeps no journal."""
    root = _root()
    try:
        rel = _rel(path if path.lower().endswith(".md") else path + ".md")
    except ValueError as e:
        return _error("out_of_root", str(e))
    full = root / rel
    exists = full.is_file()
    if exists and create_only:
        return _error("bad_argument", f"{rel} exists and create_only is set")
    if exists:
        current = _version(_read(full))
        if expect_version and expect_version != current:
            return _error("changed", f"{rel} is now version {current}", version=current)
    content = body = _unescape(body)
    if frontmatter:
        content = "---\n" + yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False) + "---\n" + body
    try:
        full.parent.mkdir(parents=True, exist_ok=True)
        _paths.atomic_write_bytes(full, content.encode("utf-8"))
    except OSError as e:
        return _error("bad_argument", str(e))
    written = _read(full)
    return {"root": str(root), "path": rel, "version": _version(written), "created": not exists,
            "lint": _lint(rel, written)}


FUNCTIONS = (silica_files, silica_search, silica_read, silica_code_pack, silica_write_note)
files, search, read, code_pack, write_note = FUNCTIONS
