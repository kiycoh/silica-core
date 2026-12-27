# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""`Engine`, silica-core as a library: the tools of TOOLS.md on one root,
with settings passed in and an allow-list on every read.

The retrieval internals keep their state in module globals (the root and the
embedder in `CONFIG`, `core.INDEX`, `core.STALE_BUDGET`, the PDF reader), so
an Engine writes its own values there at the start of every call, and one
Engine is live per process: constructing one retires the last, whose calls
then raise `EngineRetired` instead of reading the new root's caches.
"""
from __future__ import annotations

import contextlib
import threading
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any, Callable

from silica_core import core
from silica_core.config import CONFIG
from silica_core.core import DocumentText, PdfReader, PdfReaderError
from silica_core.kernel.recall import paths as _paths

__all__ = ["DocumentText", "Engine", "EngineBusy", "EngineRetired", "EngineSettings", "PdfReader",
           "PdfReaderError"]

_EMBEDDER = ("embedding_model", "embedding_base_url", "embedding_api_key", "embedding_doc_prefix",
             "embedding_query_prefix")


@dataclass(frozen=True)
class EngineSettings:
    """Everything an Engine writes into `CONFIG` besides the root, plus the
    stale budget. The root is not here: a new root is a new Engine."""
    embedding_model: str
    embedding_base_url: str
    embedding_api_key: str
    embedding_doc_prefix: str
    embedding_query_prefix: str
    index_code: bool
    # documents a search refreshes inline before answering (core.STALE_BUDGET)
    stale_budget: int = 50
    # Defaults, unlike the embedder's: off for a host that names no reranker,
    # whatever the process's environment says (config.py has the why of 20).
    rerank_base_url: str = ""
    rerank_model: str = "bge-reranker-v2-m3"
    rerank_pool: int = 20

    @classmethod
    def from_env(cls) -> EngineSettings:
        """The values `CONFIG` holds now: the environment and the .env files as
        read at import, and whatever wrote `CONFIG` since (the CLI's --vault, a
        vault manifest, a live Engine)."""
        return cls(**{f.name: getattr(CONFIG, f.name) for f in fields(cls) if f.name != "stale_budget"})


def _build_key(settings: EngineSettings, index: str, reader: PdfReader | None) -> tuple[Any, ...]:
    """What a running build reads from the globals and cannot take a change of:
    the embedder, the index name it read once at its start and the PDF reader
    it calls per file. Every call also pins the root, code lane, index name and
    reader on its thread (`_entered`), which keeps a search's inline refresh whole."""
    return (*(getattr(settings, name) for name in _EMBEDDER), index, getattr(reader, "name", None))


class EngineRetired(RuntimeError):
    """A call on an Engine after another was constructed in the process."""


class EngineBusy(RuntimeError):
    """A change of embedder, index name or PDF reader while an index build with
    the old one runs: the index would hold half of each, and its stamps would
    keep the next build from mending it."""


# Taken around every retire-check-and-write, so a retired Engine's thread
# cannot pass its check and then write over the new Engine's globals.
_STATE_LOCK = threading.Lock()
_LIVE: Engine | None = None
# The `_build_key` of each build in flight. A list, not one slot: the old
# Engine's pinned build and the new one's may overlap, and the first to finish
# must not free the key for the second.
_BUILDS: list[tuple[Any, ...]] = []


def _refuse_while_building(key: tuple[Any, ...]) -> None:
    if any(running != key for running in _BUILDS):
        raise EngineBusy("an index build with another embedder, index or PDF reader is running; "
                         "change it after the build ends")


def _checked(within: list[str] | None) -> list[str] | None:
    """`within` as a list, refused before any walk or wait when an entry is bad.
    A bare string would be read one character an entry: "ab" admits a and b."""
    if within is None:
        return None
    if isinstance(within, (str, bytes)):
        raise TypeError("within is a list of root-relative folders or files, not one string")
    within = list(within)  # a generator drained by the check below would arrive as []
    _paths.within_matcher(within)
    return within


class Engine:
    """silica-core on one root. Every method that serves content (`search`,
    `read`, `files`, `properties`, `vocabulary`, `walk`, `unreadable`,
    `version_of`, `document_text`) takes the root-relative allow-list `within`: None is the whole root, `[]`
    is nothing, and a file outside the list reads as a file that is not
    there. Under a list every number and word list of a reply is computed
    over the admitted files alone. `build_index`, `index_inventory` and
    `index_stamp` take no list and answer for the whole root
    (`index_inventory` names every path in it): they are the host's own,
    never to be handed to a scoped consumer.

    `pdf_reader` replaces PDFium for every PDF the index, a search and a read
    open; its `name` tags the extraction cache, so a reader change re-extracts.
    A PDF already in the index keeps the old reader's text until it changes or
    `build_index(rebuild=True)` runs.

    Limits accepted on 2026-12-11:
    `index.state` and `dense.state` of a scoped reply describe the whole root;
    a listed PDF whose `.md` sidecar is outside the list may read `changed` and
    is not found by a scoped search; a link whose target is outside the list
    reads as missing."""

    def __init__(self, root: str | Path, settings: EngineSettings | None = None, *,
                 pdf_reader: PdfReader | None = None, index: str = "lexical") -> None:
        global _LIVE
        resolved = Path(root).resolve()
        if not resolved.is_dir():
            raise NotADirectoryError(f"the root is not a folder: {resolved}")
        self._root = resolved
        self._settings = settings if settings is not None else EngineSettings.from_env()
        self._pdf_reader = pdf_reader
        self._index = index
        with _STATE_LOCK:
            # before retiring: a refused Engine leaves the live one live
            _refuse_while_building(_build_key(self._settings, index, pdf_reader))
            _LIVE = self
            self._write_state()

    @property
    def root(self) -> Path:
        return self._root

    @property
    def settings(self) -> EngineSettings:
        return self._settings

    @property
    def retired(self) -> bool:
        return _LIVE is not self

    def _write_state(self) -> None:
        # The section cache is keyed by path, mtime, root and code lane, not by reader;
        # cleared on a root or lane change too, so no entry of the last root outlives a switch.
        if getattr(core._PDF_READER, "name", None) != getattr(self._pdf_reader, "name", None) \
                or CONFIG.vault_path != str(self._root) or CONFIG.index_code != self._settings.index_code:
            with core._SECTION_LOCK:
                core._section_cache.clear()
        CONFIG.vault_path = str(self._root)
        for f in fields(EngineSettings):
            if f.name != "stale_budget":
                setattr(CONFIG, f.name, getattr(self._settings, f.name))
        core.INDEX = self._index
        core.STALE_BUDGET = self._settings.stale_budget
        core._PDF_READER = self._pdf_reader

    def _refuse_if_retired(self) -> None:
        if _LIVE is not self:
            raise EngineRetired(f"the Engine on {self._root} was retired: another was constructed after it")

    @contextlib.contextmanager
    def _entered(self, within: Any = None, *, building: bool = False):
        """The checks and the state write, then the call pinned to this Engine's
        root, code lane, index name and reader on its own thread: a call still running when a new
        Engine moves CONFIG (a search's inline refresh is a build) stays on
        the root it walked instead of writing the new root's index."""
        with _STATE_LOCK:
            self._refuse_if_retired()
            within = _checked(within)
            self._write_state()
            pin = core._Pin(self._settings.index_code, self._index, self._pdf_reader)
            key = _build_key(self._settings, self._index, self._pdf_reader)
            if building:  # in the same hold, so a `configure` cannot slip in first
                _BUILDS.append(key)
        try:
            with _paths.pinned(str(self._root)), core._pinned_engine(pin):
                yield within
        finally:
            if building:
                with _STATE_LOCK:
                    _BUILDS.remove(key)

    def configure(self, **changes: Any) -> None:
        """Apply new settings (`EngineSettings` field names) without a restart."""
        with _STATE_LOCK:
            self._refuse_if_retired()
            settings = replace(self._settings, **changes)
            _refuse_while_building(_build_key(settings, self._index, self._pdf_reader))
            self._settings = settings
            self._write_state()

    def search(self, query: str, *, within: list[str] | None = None, folder: str = "", k: int = 5,
               per_doc: int | None = None, width: int = 600, queries: list[str] | None = None,
               exclude: list[str] | None = None, prop: list[str] | None = None) -> dict:
        with self._entered(within) as within:
            return core._run_search(query, folder, k, per_doc, width, queries, exclude, within, prop)

    def read(self, path: str, *, within: list[str] | None = None, start: int = 1, end: int = 0,
             section: str = "", max_chars: int = 16000, expect_version: str = "") -> dict:
        with self._entered(within) as within:
            return core._run_read(path, start, end, section, max_chars, expect_version, within)

    def files(self, *, within: list[str] | None = None, folder: str = "", status: str = "", limit: int = 200,
              cursor: str = "", since: str = "", prop: list[str] | None = None, order: str = "") -> dict:
        with self._entered(within) as within:
            return core._run_files(folder, status, limit, cursor, since, within, prop, order)

    def properties(self, *, within: list[str] | None = None, folder: str = "") -> dict:
        """`props` (each note's path -> its frontmatter as it is on disk now),
        `unreadable` (the notes whose block is not a mapping, or that could not
        be opened) and `notes`, how many were walked. `prop` on `search` and
        `files` filters on this; a criterion or an order that is none raises ValueError."""
        with self._entered(within) as within:
            return core._run_properties(folder, within)

    def vocabulary(self, *, within: list[str] | None = None, folder: str = "") -> dict:
        """What `prop` and `order` can ask for: the keys the notes carry, each
        with its kind, how many notes carry it, and its values or its range."""
        with self._entered(within) as within:
            return core._run_vocabulary(folder, within)

    def walk(self, folder: str = "", *, within: list[str] | None = None) -> list[tuple[str, Path | None]]:
        """A list, not core's generator: a generator would read the root at its
        first step, which may come after another Engine moved it."""
        with self._entered(within) as within:
            return list(core.walk(folder, within))

    def unreadable(self, folder: str = "", *, within: list[str] | None = None) -> dict:
        with self._entered(within) as within:
            return core.unreadable(folder, within)

    def version_of(self, path: str, *, within: list[str] | None = None) -> str | None:
        with self._entered(within) as within:
            return core.version_of(path, within)

    def document_text(self, path: str, *, within: list[str] | None = None) -> DocumentText:
        with self._entered(within) as within:
            return core._document_text(path, within)

    def build_index(self, *, rebuild: bool = False, embed: bool = False, allow_remote: bool = False,
                    wait: bool = True, progress: Callable[[str, int, int], None] | None = None,
                    live: dict[str, float] | None = None) -> dict:
        """Build or refresh the index. The build stays on this root even when a
        new Engine on another root is constructed meanwhile; a change of
        embedder, index or PDF reader raises `EngineBusy` until it ends.

        `live` (path -> mtime, `index_inventory()["live"]` or a part of it) is
        what the build takes the root to hold, in place of a walk of its own: a
        document at the stamp the index has is not read again, and one that is
        not there leaves the index."""
        if rebuild and live is not None:
            # A rebuild drops everything first, and only the build's own walk
            # tells it which documents the system would refuse to give back.
            raise ValueError("a rebuild walks the root itself: pass live without rebuild")
        with self._entered(building=True):
            built = core.build_index(rebuild=rebuild, embed=embed, live=live, allow_remote=allow_remote, wait=wait,
                                     progress=progress)
        if embed and "error" not in built:  # after the build: until it ends no setting can change
            from silica_core import embeddings
            embeddings.fetch_code_words()
        return built

    def index_inventory(self) -> dict:
        """What the index holds per file: `stamps` (path -> mtime indexed),
        `no_text` (path -> why it holds no text) and `live` (path -> mtime of
        every document the index would read now)."""
        with self._entered():
            meta = core._load_meta()
            return {"stamps": meta["stamps"], "no_text": meta.get("no_text", {}), "live": core._notes()}

    def index_stamp(self) -> tuple[int, int]:
        """`st_mtime_ns` of the index's stamps and of its vectors, 0 when
        missing: a key that moves whenever a build writes either."""
        from silica_core import embeddings

        with self._entered():
            try:
                words = (_paths.index_dir() / "stamps.json").stat().st_mtime_ns
            except FileNotFoundError:
                words = 0
            return words, embeddings.stamp()
