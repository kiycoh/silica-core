# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""The embeddings extension: one vector per SECTION, from an OpenAI-compatible
`/v1/embeddings` endpoint or from a static model2vec model (the `[dense]`
extra), for the dense leg of `silica_search`, which runs whenever the
vectors are there (`dense` in the reply says so, or why not).

Off until `SILICA_EMBEDDING_BASE_URL` names an endpoint or
`SILICA_EMBEDDING_MODEL` names `model2vec/<hf id>`. The vectors live beside
the lexical index, each model's in files of its own (see `_meta_path`):
`embed.json` says which sections of which document sit at which row,
`embed.q8` holds the rows as int8 codes (see `_quantize`), mapped rather than
read where the platform allows (see `_map`). A section
is embedded as `<stem> › <heading>` plus its first `_UNIT_CHARS` characters,
so the dense leg lands on the passage, not on the document's opening —
measured 2026-09-09: one vector per document found the paper and handed
back its introduction. `SILICA_EMBEDDING_DOC_PREFIX` goes in front of every
section and `SILICA_EMBEDDING_QUERY_PREFIX` in front of the query, for a
model that wants them (nomic: `search_document: ` / `search_query: `);
neither is added on its own.

Text leaves the machine only for a non-loopback endpoint, and only after
`silica-core index --embed --allow-remote` granted that host once (kept in
`~/.silica/embedding_consent.json`).

ponytail: the dot products run in pure Python unless numpy is importable
(the `[dense]` extra brings it): 5k sections × 768 is ~0.2 s without it.
"""
from __future__ import annotations

import hashlib
import importlib
import math
import mmap
import os
import re
import shlex
import sys
import threading
import time
import zlib
from array import array
from pathlib import Path
from typing import Any, Callable, NamedTuple, Sequence
from urllib.parse import urlsplit

import orjson

from silica_core import codewords
from silica_core.config import CONFIG
from silica_core.kernel.recall import paths as _paths
from silica_core.kernel.vault_manifest import searched_as_code

_UNIT_CHARS = 6000
_BATCH = 16
# What a model in this process is asked for at once: no request to keep small, and the 35,503 functions of
# laravel-framework take 2.9 s in these, 4.8 s in sixteens, for the same vectors (2026-12-22).
_LOCAL_BATCH = 1024
# Seconds between saves of a build's rows: each save rewrites the whole store
# (50 MB at 49k sections of 1,024 dimensions), so not per document, and a
# build stopped between two loses at most this much of its embedder's work.
_SAVE_S = 30.0
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
MODEL2VEC_PREFIX = "model2vec/"
_OTHER_THAN_A_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_M2V = None
# Scoring converts the int8 rows to float32 one block of this many bytes at a
# time, into one reused buffer: int8 has no BLAS, and converting the whole
# matrix per query cost 10x the float32 product where a cache-sized block
# costs 2.5x (55,576 x 512: float32 3.0 ms, whole 30 ms, 512 KiB blocks
# 7.9 ms; 389,529 rows: 15.8 / 148 / 46 ms; measured 2026-10-27).
_BLOCK_BYTES = 1 << 19


class _Rows(NamedTuple):
    """The section vectors: row i is `scales[i] * codes[i*dim:(i+1)*dim]`, a
    unit vector. Views over the mapped file where there is one."""
    scales: memoryview[float]  # float32, one per row
    codes: memoryview  # int8, rows x dim
    dim: int


_EMPTY = _Rows(memoryview(b"").cast("f"), memoryview(b"").cast("b"), 0)
_CACHE: tuple[tuple[str, int, int], dict, _Rows] | None = None  # (path and stamp of the meta, meta, rows)
_OWNER: tuple[tuple[str, int, int], tuple[str, str]] | None = None  # (path and stamp of embed.json, whose it is)


# ---------------------------------------------------------------------------
# what is configured, and whether text may leave the machine
# ---------------------------------------------------------------------------

def _local_model() -> bool:
    return (CONFIG.embedding_model or "").startswith(MODEL2VEC_PREFIX)


def enabled() -> bool:
    return _local_model() or bool((CONFIG.embedding_base_url or "").strip())


# ---------------------------------------------------------------------------
# the retrieval mode: `silica-core mcp --retrieval local-hybrid` is the plugin's
# ---------------------------------------------------------------------------

POTION = "model2vec/minishlab/potion-retrieval-32M"
# `state` is the warm-up: off (never started), warming, ready, failed (`hint`)
_MODE: dict[str, Any] = {"retrieval": "lexical", "state": "off"}
_LEXICAL = threading.Event()  # the warm-up's lexical phase is on disk
_SETTLED = threading.Event()  # the warm-up is over: ready or failed
# Seconds a start's first searches wait, in all, for vectors already on disk.
# With them built, the plugin's server was ready 2.5 to 3.4 s after its process
# started, on 5,577 documents (2026-12-12), and an agent with nobody in front of
# it asks sooner: `claude -p` at about 2 s, six first searches of six lexical.
# Measure again on the first root past 10,000 documents.
VECTORS_WAIT_S = 3.0
_wait_until: float | None = None
_said_words_only = False
_changed_model = ""  # what the next search says once about vectors made again
_failed_at = 0.0
_failures = 0  # in a row
_LONGEST_WAIT_S = 64 * 60.0  # without it, a day of failures would leave a server that came back alone for hours


def set_retrieval(mode: str) -> None:
    """`lexical` (the default: whatever SILICA_EMBEDDING_* names, or nothing)
    or `local-hybrid`: a model on this machine and no endpoint of the user's, so
    no text ever leaves it. The model2vec one the environment names; else, in a
    folder searched as code, potion; else none until `models.use_installed` binds the
    GPU's. By folder and not by file: one index holds the vectors of one model.
    Resets the warm-up.

    Potion went on documents too until 2026-12-13. It stays on code, on 20
    questions in plain language (SWE-QA): MRR 0.68 with it, 0.47 by words alone.
    An agent asked for a repository's decision records found them no more often
    with it (35 questions, +0.029, 95% interval -0.051 to +0.108)."""
    global _said_words_only, _failures
    if mode not in ("lexical", "local-hybrid"):
        raise ValueError(f"retrieval must be lexical or local-hybrid, not {mode!r}")
    _MODE.clear()
    _MODE.update(retrieval=mode, state="off")
    _LEXICAL.clear()
    _forget_wait()
    _said_words_only = False
    _failures = 0
    if mode == "local-hybrid":
        CONFIG.embedding_base_url = CONFIG.embedding_api_key = ""
        if not _local_model():
            CONFIG.embedding_model = POTION if searched_as_code() else ""
            # they were written for the model just replaced, and potion wants none
            CONFIG.embedding_doc_prefix = CONFIG.embedding_query_prefix = ""


def words_only_hint() -> dict[str, str]:
    """How to turn the models on, for the `dense` of a hybrid server that has
    none: once a session, because an agent reads every reply. With the path this
    server runs from, since the plugin puts no `silica-core` on the PATH."""
    global _said_words_only
    if _MODE["retrieval"] != "local-hybrid" or _said_words_only:
        return {}
    _said_words_only = True
    return {"hint": "this search ranks by words alone. On a machine with an NVIDIA GPU, or on an Apple Silicon Mac, the user "
                    f"can add the two models that also rank by meaning: `{shlex.quote(sys.argv[0])} models install`"}


def warmup_state() -> dict[str, Any]:
    return dict(_MODE)


def lazy_embed() -> bool:
    """Whether a refresh a search makes should embed too: local-hybrid once
    the warm-up succeeded, so the model is loaded and nothing leaves."""
    return _MODE["retrieval"] == "local-hybrid" and _MODE["state"] == "ready"


def wait_lexical(timeout: float | None = None) -> None:
    """Block until the warm-up's lexical phase is on disk, or `timeout`; at
    once when no warm-up runs."""
    if _MODE["state"] == "warming":
        _LEXICAL.wait(timeout)


def _forget_wait() -> None:
    global _wait_until
    _wait_until = None
    _SETTLED.clear()


def wait_vectors() -> None:
    """Block while the warm-up loads vectors that are already on disk, until
    VECTORS_WAIT_S after the first search that asked. Vectors still to build are
    not waited for: that takes minutes, and the search says `warming`. One
    deadline for all and not one a search, or a folder whose load outlasts it
    would pay it at every search."""
    global _wait_until
    if _MODE["state"] != "warming" or load() is None:
        return
    if _wait_until is None:
        _wait_until = time.monotonic() + VECTORS_WAIT_S
    _SETTLED.wait(max(0.0, _wait_until - time.monotonic()))


def _tell_of_other_vectors() -> None:
    """Vectors made from nothing beside another model's are a minute of the
    card or an hour: the next search says so, and why, once."""
    global _changed_model
    if load() is not None or not (others := other_models()):
        return
    why = searched_as_code()
    _changed_model = (f"this folder's vectors are made with {CONFIG.embedding_model.rsplit('/', 1)[-1]} from this session on"
                      f"{f' ({why})' if why else ''}; "
                      f"those of {', '.join(model.rsplit('/', 1)[-1] for model in others)} are kept beside them")


def changed_model() -> str:
    global _changed_model
    said, _changed_model = _changed_model, ""
    return said


def retry_warm_up() -> None:
    """Start over a warm-up that failed at a server of ours, a minute after it
    did: the card another program filled at the session's start may be free by
    now, and a build that lost its server goes on from what it saved. Each failure
    after doubles the wait: what fails the same way at every build, a text the
    server refuses, would be sent again every minute for as long as anybody searches."""
    from silica_core import models

    wait = min(models._RESPAWN_S * 2.0 ** (_failures - 1), _LONGEST_WAIT_S)
    if _MODE["state"] == "failed" and time.monotonic() - _failed_at >= wait and models.is_ours(CONFIG.embedding_base_url):
        warm_up()


def fetch_code_words() -> None:
    """The table that orders the code, for whoever has just built the vectors."""
    if _local_model() and CONFIG.index_code:
        codewords.fetch()


def warm_up() -> threading.Thread:
    """Build the index, then its vectors, in a background thread: lexical
    search serves as soon as the first phase lands (`wait_vectors` apart), `dense` says
    `warming` until the second does, `failed` with the reason if either breaks.
    With no embedder the first phase is all."""
    import silica_core.core as core
    from silica_core import models

    def failed(why: str) -> None:
        global _failed_at, _failures
        _failed_at = time.monotonic()
        _failures += 1
        _MODE.update(state="failed", hint=why)

    def run() -> None:
        global _failures
        try:
            if "error" in (words := core.build_index()):  # the other process's build never ended
                failed(words["error"]["hint"])
                return
            if not enabled():
                _MODE["state"] = "off"
                return
            _tell_of_other_vectors()
            _LEXICAL.set()
            if load() is None:  # minutes of building are ahead, and no search waits for them
                core.gather_properties_apart()
            if _local_model():
                _static_model()  # loaded, or fetched, now: `ready` promises the first query no wait and no surprise
                codewords.unavailable()  # the same for its table, when it is on disk
            else:
                models.wait_first_answer(CONFIG.embedding_base_url)  # or a build at a starting server fails for the session
            out = core.build_index(embed=True)
        except Exception as e:
            failed(str(e))
        else:
            if "error" in out:
                failed(out["error"]["hint"])
            else:
                _MODE.update(state="ready")
                _failures = 0
        finally:
            _LEXICAL.set()
            _SETTLED.set()
            core.gather_properties_apart()  # once a first search has its vectors
        if _MODE["state"] == "ready":
            fetch_code_words()  # after `ready`: the search goes without until it lands

    _forget_wait()
    _MODE.pop("hint", None)
    _MODE["state"] = "warming"
    t = threading.Thread(target=run, name="silica-warm-up", daemon=True)
    t.start()
    return t


def remote_host() -> str | None:
    """The host the texts would go to, or None when nothing leaves the machine."""
    if _local_model():
        return None
    host = (urlsplit(CONFIG.embedding_base_url.strip()).hostname or "").lower()
    return None if host in _LOCAL_HOSTS else host or None


def _consent_path() -> Path:
    return _paths._SILICA_HOME / "embedding_consent.json"  # the home conftest rebinds per test


def consent_needed() -> str | None:
    """The remote host that has not been granted yet, or None."""
    host = remote_host()
    if not host:
        return None
    try:
        granted = orjson.loads(_consent_path().read_bytes()).get("hosts", [])
    except (OSError, ValueError):
        granted = []
    return None if host in granted else host


def grant(host: str) -> None:
    try:
        hosts = orjson.loads(_consent_path().read_bytes()).get("hosts", [])
    except (OSError, ValueError):
        hosts = []
    if host not in hosts:
        hosts.append(host)
    _consent_path().parent.mkdir(parents=True, exist_ok=True)
    _paths.atomic_write_bytes(_consent_path(), orjson.dumps({"hosts": hosts, "granted_at": time.time()}))


# ---------------------------------------------------------------------------
# the embedder
# ---------------------------------------------------------------------------

def _static_model():
    global _M2V
    if _M2V is None or _M2V[0] != CONFIG.embedding_model:
        try:
            from huggingface_hub.utils import LocalEntryNotFoundError  # type: ignore[import-not-found]
            from model2vec import StaticModel  # type: ignore[import-not-found]
        except ImportError as e:
            raise RuntimeError("model2vec models need the [dense] extra: uv tool install 'silica-core[dense]'") from e
        name = CONFIG.embedding_model[len(MODEL2VEC_PREFIX):]
        try:  # what is on disk serves: by default it asks the hub first, 139 s with packets dropped
            model = StaticModel.from_pretrained(name, force_download=False)
        except LocalEntryNotFoundError:  # nothing on disk, and no network to have it from
            raise
        except Exception:  # a download that was cut short
            model = StaticModel.from_pretrained(name)
        _M2V = (CONFIG.embedding_model, model)
    return _M2V[1]


# One text is a search's question, and the search waits: our own server answers it in 15 ms (2026-12-13), so past this it
# is stuck. An endpoint of the user's may be loading its model, and keeps the long wait.
_QUESTION_WAIT_S = 10.0


def embed_texts(texts: list[str]) -> list[Any]:
    """One vector per text, in order: a list of floats, a numpy row from a model
    in this process, None where the endpoint answered one that is not numbers
    (`_post`). Raises on a refused or unreachable endpoint."""
    if _local_model():
        return list(_static_model().encode(texts))
    import httpx

    from silica_core import models

    base = CONFIG.embedding_base_url.rstrip("/")
    if why := models.waiting(base):
        raise RuntimeError(why)
    read = _QUESTION_WAIT_S if len(texts) == 1 and models.is_ours(base) else 120.0
    headers = {"Authorization": f"Bearer {CONFIG.embedding_api_key}"} if CONFIG.embedding_api_key else {}
    out: list[list[float] | None] = []
    # A server on this machine is asked directly: httpx sends 127.0.0.1 to HTTP_PROXY too, unless NO_PROXY names it
    with httpx.Client(timeout=httpx.Timeout(connect=10.0, read=read, write=10.0, pool=5.0), headers=headers,
                      trust_env=remote_host() is not None) as client:
        for i in range(0, len(texts), _BATCH):
            try:
                out.extend(_post(client, base, texts[i:i + _BATCH]))
            except (httpx.ConnectError, httpx.TimeoutException):
                models.restart_if_ours(base)  # for the next search or build; this one goes on without
                raise
    return out


# One cosine that is no number puts a whole ranking out of order, and nothing would say so. Such a text has no vector,
# alone: refusing its whole request ended every build at the same batch, and what came after never had one.
_NOT_NUMBERS = ("the model answered vectors that are not numbers, as one does that overflows the precision it is served in "
                "(EmbeddingGemma 2 does in float16; bfloat16 and float32 hold it)")


_NONE_AT_ALL = 8 * _BATCH  # so many sections without one vector: it is the server, and the other thousands are not asked


def _numbers(vec: list[float]) -> bool:
    try:
        return math.isfinite(sum(vec))
    except TypeError:  # llama-server's JSON has no NaN, and writes it `null`
        return False


def _post(client: Any, base: str, texts: list[str]) -> list[list[float] | None]:
    r = client.post(f"{base}/embeddings", json={"model": CONFIG.embedding_model, "input": texts})
    if r.is_error and "too large to process" in r.text:
        # llama-server refuses the whole request for one text with more tokens than its batch, and one page of hex
        # or of a rare script would end the build of a library at every start. Such a text goes by its beginning, as
        # servers that truncate already send it.
        if len(texts) > 1:
            return [vec for text in texts for vec in _post(client, base, [text])]
        if len(texts[0]) > 1:
            return _post(client, base, [texts[0][:len(texts[0]) // 2]])
    r.raise_for_status()
    reply = r.json()
    if not isinstance(reply, dict) or "data" not in reply:
        raise ValueError(f"{base}/embeddings answered no `data`: SILICA_EMBEDDING_BASE_URL has to end in "
                         "the API's own path, /v1 for llama-server")
    return [d["embedding"] if _numbers(d["embedding"]) else None for d in sorted(reply["data"], key=lambda d: d["index"])]


def unit_text(stem: str, title: str, part: str) -> str:
    """What one section is embedded as: where it sits, then what it says."""
    return f"{stem} › {title}\n{part[:_UNIT_CHARS]}" if title else f"{stem}\n{part[:_UNIT_CHARS]}"


def _unit(vec: Sequence[float]) -> array:
    vec = [float(x) for x in vec]  # a numpy row would be summed in its own 32 bits
    n = math.sqrt(sum(x * x for x in vec))
    return array("f", [x / n for x in vec] if n else vec)


# ---------------------------------------------------------------------------
# the store
# ---------------------------------------------------------------------------

def _mine() -> tuple[str, str]:
    """Whose vectors are in use: the model and the prefix it wants before a section."""
    return CONFIG.embedding_model or "", CONFIG.embedding_doc_prefix or ""


def _path_of(owner: tuple[str, str]) -> Path:
    """The map of one model's vectors, which none but it writes. One file for
    whichever came last made two programs on a folder, or two models in turn,
    write over each other's: the 32,451 vectors of a vault of silica-agent's, 20
    minutes of its GPU, went the first time the plugin opened it (found 2026-12-13)."""
    name = _OTHER_THAN_A_NAME.sub("-", owner[0].rsplit("/", 1)[-1])[:40]
    return _paths.index_dir() / f"embed-{name}-{hashlib.sha256(repr(owner).encode()).hexdigest()[:8]}.json"


def _older_path() -> Path:
    """The one map of 0.15.0 and before, of whichever model came last. Read
    until this model has a file of its own, and never written, renamed or deleted:
    a program of that version may be on the same folder, and names a PDF's pages
    otherwise. While both wrote it, each made every page again after the other,
    20 of 20 at every turn (2026-12-13)."""
    return _paths.index_dir() / "embed.json"


def _meta_path() -> Path:
    """The map in use: this model's own, or the older one while only that holds its vectors."""
    own, older = _path_of(_mine()), _older_path()
    return older if not own.exists() and _owner(older) == _mine() else own


def _owner(meta_path: Path) -> tuple[str, str] | None:
    """Whose vectors `meta_path` maps, as (model, document prefix); None when it
    is missing or unreadable. Remembered while the file is unchanged, because
    reading the map of a large folder takes tenths of a second and every search asks."""
    global _OWNER
    try:
        st = meta_path.stat()
        stamp = (str(meta_path), st.st_mtime_ns, st.st_size)
        if _OWNER is None or _OWNER[0] != stamp:
            meta = orjson.loads(meta_path.read_bytes())
            _OWNER = (stamp, (meta.get("model") or "", meta.get("doc_prefix") or ""))
        return _OWNER[1]
    except (OSError, ValueError, AttributeError):
        return None


def stamp() -> int:
    """`st_mtime_ns` of the vectors in use, 0 when there are none."""
    try:
        return _meta_path().stat().st_mtime_ns
    except FileNotFoundError:
        return 0


def _maps() -> list[Path]:
    """Every model's own map in the index. Not `embed*.json`: silica-agent keeps its notes' vectors in `embeddings.json`
    of the same folder, 15 MB on a vault of 3,499 documents, and they are not this store's to read or to change."""
    return sorted(_paths.index_dir().glob("embed-*.json"))


def other_models() -> list[str]:
    """The models whose vectors are beside this one's in the index."""
    owners = filter(None, map(_owner, (_older_path(), *_maps())))
    return list(dict.fromkeys(owner[0] for owner in owners if owner != _mine()))


def _rows_path() -> Path:
    """One float32 scale per row, then every row's int8 codes."""
    return _meta_path().with_suffix(".q8")


def _map(path: Path) -> memoryview:
    """The file's bytes, mapped on POSIX: every server on this root shares one
    copy in the page cache instead of holding its own (two servers per
    session, see tests/test_root_gate.py), and a build's os.replace leaves a
    mapping of the old file valid. Read on Windows, where a mapped file
    cannot be replaced and the next build's atomic write would fail."""
    with open(path, "rb") as f:
        if os.name == "nt" or os.fstat(f.fileno()).st_size == 0:  # mmap refuses an empty file
            return memoryview(f.read())
        return memoryview(mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ))


def _quantize(vecs: Sequence[Sequence[float]]) -> tuple[array, bytes]:
    """One float32 scale per vector and its int8 codes: each component scaled
    so the largest is ±127, and the scale is 1/|codes|, so scale × codes is
    the unit vector and its dot product with a unit query is the cosine.
    4x smaller than float32; measured 2026-10-27 on 55,576 potion sections,
    0.9905 of the float32 top-10 (fp16 kept 0.998 at half the size, half the
    dimensions 0.86). numpy when it is there, the same arithmetic in doubles
    when not: both round half to even, and the sum of squared integer codes
    is exact in any order, so the two produce the same bytes."""
    if not vecs:
        return array("f"), b""
    try:
        np: Any = importlib.import_module("numpy")
    except ImportError:
        scales, codes = array("f"), array("b")
        for v in vecs:
            peak = max(map(abs, v))
            c = [round(x * 127 / peak) for x in v] if peak else [0] * len(v)
            n = math.sqrt(sum(x * x for x in c))
            scales.append(1 / n if n else 0.0)  # a zero vector stays zero: cosine 0 with everything
            codes.extend(c)
        return scales, codes.tobytes()
    m = np.asarray(vecs, dtype=np.float64)
    peak = np.abs(m).max(axis=1, keepdims=True)
    c = np.round(m * 127 / np.where(peak == 0, 1.0, peak))
    n = np.sqrt((c * c).sum(axis=1))
    s = np.divide(1.0, n, out=np.zeros_like(n), where=n != 0)
    return array("f", s.astype(np.float32).tobytes()), c.astype(np.int8).tobytes()


def _from_float32(raw: memoryview, n: int, dim: int) -> _Rows:
    """The rows of `embed.f32`, the format until 2026-10-27: the next build writes
    them as int8 in this model's own file without re-embedding anything. Until
    then each process converts them on load: 0.55 s with numpy, 7.8 s without, at
    55,576 x 512 (measured 2026-10-27)."""
    floats = raw.cast("f")
    scales, codes = _quantize([floats[i * dim:(i + 1) * dim] for i in range(n)])
    return _Rows(memoryview(scales), memoryview(codes).cast("b"), dim)


# What the rows of a PDF were cut from, in the store's meta as `pdf_pages`. Up to
# 0.14.1, which wrote none, the pages were cut at offsets counted on other line
# ends, so each vector holds text from further on: on five books 1,170 pages of
# 1,421 shared under half their words with what was embedded (2026-12-13).
# 1, 0.15.0's, named a page by where it starts in one reader's text; 2 by its
# number (core._vector_name has the why). A third naming needs new file names too
# (`_path_of`), or two versions on a folder make every page again at each turn.
_PDF_PAGES = 2


def _without_misplaced_pdfs(meta: dict) -> dict:
    """`meta` without the PDFs whose vectors are of other pages, counted in
    `stale_pdfs`; the next build finds them missing and embeds them."""
    docs = meta.get("docs") or {}
    if meta.get("pdf_pages") == _PDF_PAGES:
        return meta
    kept = {rel: d for rel, d in docs.items() if not rel.lower().endswith(".pdf")}
    return {**meta, "docs": kept, "stale_pdfs": len(docs) - len(kept)}


def _without_rows_that_are_not_numbers(meta: dict, rows: _Rows) -> dict:
    """`meta` without the documents a version that stored such a vector left one
    of: the next build finds them missing and asks again."""
    if math.isfinite(sum(rows.scales)):
        return meta
    return {**meta, "docs": {rel: d for rel, d in meta["docs"].items()
                             if math.isfinite(sum(rows.scales[d["row"]:d["row"] + len(d["offsets"])]))}}


def no_vector_hint() -> str:
    """How many sections the model had no vector for, and why; "" when none."""
    n = (load() or ({},))[0].get("no_vector", 0)
    return f"{n} section{'s' * (n > 1)} found by words alone: {_NOT_NUMBERS}" if n else ""


def load() -> tuple[dict, _Rows] | None:
    """(meta, rows) or None when nothing is embedded yet with this model and
    under this document prefix. Cached across calls while the map is unchanged:
    the rows are megabytes."""
    global _CACHE
    path = _meta_path()
    try:
        st = path.stat()
    except OSError:
        return None
    stamp = (str(path), st.st_mtime_ns, st.st_size)
    if _CACHE is None or _CACHE[0] != stamp:
        if (read := _read(path)) is None:
            return None
        _CACHE = (stamp, *read)
    return _CACHE[1], _CACHE[2]


def _read(path: Path) -> tuple[dict, _Rows] | None:
    """The map at `path` without the documents whose vectors cannot be used, and
    its rows; None when it is missing, broken, or of rows that are not its own."""
    try:
        meta = _without_misplaced_pdfs(orjson.loads(path.read_bytes()))
        n, dim = int(meta.get("rows", 0)), int(meta.get("dim", 0))
        rows: _Rows | None = None
        if meta.get("codes") == "int8":
            raw = _map(path.with_suffix(".q8"))
            if len(raw) == n * (4 + dim) and meta.get("rows_crc32") in (None, zlib.crc32(raw)):  # None: written before 2026-12-14
                rows = _Rows(raw[:4 * n].cast("f"), raw[4 * n:].cast("b"), dim)
        else:
            raw = _map(path.with_suffix(".f32"))
            if len(raw) == 4 * n * dim:
                rows = _from_float32(raw, n, dim)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if meta.get("unit") != "section" or rows is None:
        return None
    meta = _without_rows_that_are_not_numbers(meta, rows)
    return (meta, rows) if meta.get("docs") else None


Sections = list[tuple[int, str]]


def build(units: Sequence[tuple[str, float, Sections | Callable[[], Sections]]], *, rebuild: bool = False,
          progress: Callable[[int, int], None] | None = None) -> dict:
    """Embed the sections of every (rel, mtime, sections) document whose stamp
    changed; rows of unchanged documents are kept. `sections` is the
    [(offset, text)] list or a callable returning it, called only for a
    document that is embedded: a refresh that finds nothing changed reads
    no document (reading them all first cost 68 s and 957 MB on a library
    of 131 books, 2026-11-08). The store is saved every `_SAVE_S` seconds
    and when the embedder fails, so a build stopped at 90% keeps the 90% and
    the next one does the rest: that library's first build is 2 h on a
    laptop CPU, and a build that saved only at its end restarted from zero
    each time the app closed before it did. `progress(done, total)` after
    each document of the ones to embed. Returns {docs, sections, embedded, model},
    and `no_vector` when the model had none for some sections: they are counted on
    their document and asked again when the file changes, or by `rebuild`."""
    loaded = None if rebuild else load()
    meta: dict
    if loaded:
        meta, rows = loaded
    else:  # nothing yet, or another model's or prefix's vectors: `load` said None
        meta, rows = {"dim": 0, "docs": {}}, _EMPTY
    dim: int = meta["dim"]
    # One dict lookup per document, not a scan of `units` for each: that was
    # O(docs²), 1.4 s at 8k documents and ~90 s at the 65k of ~/Documents
    # (measured 2026-10-27).
    stamp_of = {rel: mt for rel, mt, _secs in units}
    keep = {rel: d for rel, d in meta["docs"].items() if stamp_of.get(rel) == d["mtime"]}
    todo = [(rel, mt, secs) for rel, mt, secs in units if rel not in keep]
    scales, codes, docs, row = array("f"), bytearray(), {}, 0
    for rel, d in keep.items():
        n = len(d["offsets"])
        scales.frombytes(rows.scales[d["row"]:d["row"] + n].cast("B"))
        codes += rows.codes[d["row"] * dim:(d["row"] + n) * dim].cast("B")
        docs[rel] = {**d, "row": row}
        row += n
    # Nothing to embed and nothing gone leaves the store on disk the one this
    # build would write: every refresh a search makes lands there, and each
    # one rewrote the whole file (108 MB of float32 for silica-internal).
    dirty = not loaded or not _path_of(_mine()).exists() or len(keep) != len(meta["docs"]) or bool(meta.get("stale_pdfs"))
    embedded, refused, batch, waiting, last_save = 0, 0, [], 0, time.monotonic()
    batch_size = _LOCAL_BATCH if _local_model() else _BATCH
    if progress and todo:  # the stage is this one from its start: the first document may take minutes
        progress(0, len(todo))
    try:
        for done, (rel, mt, secs) in enumerate(todo, 1):
            secs = secs() if callable(secs) else secs
            if secs:
                batch.append((rel, mt, secs))
                waiting += len(secs)
            # Several small documents share one request, as one list did before.
            if batch and (done == len(todo) or waiting >= batch_size):
                texts = [CONFIG.embedding_doc_prefix + text for _r, _m, s in batch for _off, text in s]
                answered = iter(embed_texts(texts))
                got = [(brel, bmt, len(s), [(off, vec) for (off, _t), vec in zip(s, answered) if vec is not None])
                       for brel, bmt, s in batch]
                vecs = [vec for _r, _m, _n, kept in got for _off, vec in kept]
                if vecs and dim and len(vecs[0]) != dim:  # the endpoint answers in another width: not the same model
                    scales, codes, docs, row, dim = array("f"), bytearray(), {}, 0, 0
                dim = dim or (len(vecs[0]) if vecs else 0)
                new_scales, new_codes = _quantize(vecs)
                scales.extend(new_scales)
                codes += new_codes
                for brel, bmt, asked, kept in got:
                    docs[brel] = {"mtime": bmt, "offsets": [off for off, _v in kept], "row": row,
                                  **({"no_vector": asked - len(kept)} if len(kept) < asked else {})}
                    row += len(kept)
                embedded += len(vecs)
                refused += len(texts) - len(vecs)
                batch, waiting, dirty = [], 0, True
                if not row and refused >= _NONE_AT_ALL:
                    break
                if row and time.monotonic() - last_save > _SAVE_S:
                    _save(scales, codes, docs, row, dim)
                    last_save = time.monotonic()
            if progress:
                progress(done, len(todo))
        if refused and not row:
            raise ValueError(_NOT_NUMBERS)
    finally:
        # On a failing embedder too: what was embedded before it stays embedded. One that failed before its first
        # vector has nothing to save.
        if dirty and (row or not todo):
            _save(scales, codes, docs, row, dim)
    return {"docs": len(docs), "sections": row, "embedded": embedded, **_no_vector(docs),
            "model": CONFIG.embedding_model if dirty else meta["model"]}


def _no_vector(docs: dict) -> dict[str, int]:
    n = sum(d.get("no_vector", 0) for d in docs.values())
    return {"no_vector": n} if n else {}


def _save(scales: array, codes: bytearray, docs: dict, rows: int, dim: int) -> None:
    model, prefix = _mine()
    _write((model, prefix), {"model": model, "doc_prefix": prefix, "unit": "section", "dim": dim, "docs": docs, "rows": rows,
                             "built_at": time.time(), **_no_vector(docs)}, scales.tobytes() + bytes(codes))


def _write(owner: tuple[str, str], meta: dict, rows: bytes) -> None:
    """Rows first, then the meta naming them, with their checksum: a process that
    dies between the two leaves the old map on the new rows, which `load` then
    refuses. By length alone it took them when a note had changed and their
    number had not, and gave notes each other's vectors for good."""
    path = _path_of(owner)
    _paths.atomic_write_bytes(path.with_suffix(".q8"), rows)
    _paths.atomic_write_bytes(path, orjson.dumps({**meta, "pdf_pages": _PDF_PAGES, "codes": "int8", "rows_crc32": zlib.crc32(rows)}))


def forget(rels: set[str], offsets_of: Callable[[str], list[int]]) -> None:
    """Drop from every model's map each of `rels` whose rows sit at other
    offsets than `offsets_of(rel)`, the ones it would be embedded at now, so
    the next build embeds it again though its mtime did not move: a note
    embedded before page markers cut it holds that version's (ADR-0181). One
    already at these offsets keeps its rows, and `offsets_of`, which reads the
    note, runs only for a note the store holds. Dropped rows stay in
    the rows' file until that build copies only the kept ones. From the older
    version's map, which is not ours to change, its model's own file is made without them."""
    def without_stale(meta: dict) -> dict | None:
        docs = meta.get("docs", {})
        stale = {rel for rel in rels if rel in docs and docs[rel]["offsets"] != offsets_of(rel)}
        return {**meta, "docs": {rel: d for rel, d in docs.items() if rel not in stale}} if stale else None

    for path in _maps():
        try:
            meta = without_stale(orjson.loads(path.read_bytes()))
        except (OSError, ValueError):  # a map `load` refuses too: no row to drop
            continue
        if meta:
            _paths.atomic_write_bytes(path, orjson.dumps(meta))
    owner = _owner(_older_path())
    if owner is not None and not _path_of(owner).exists() and (older := _read(_older_path())) \
            and (meta := without_stale(older[0])):
        _write(owner, meta, older[1].scales.tobytes() + older[1].codes.tobytes())


def _scores(rows: _Rows, q: array) -> list[float]:
    """One cosine per row; numpy when it is there, plain Python when not.
    Imported by name so the type checker never opens numpy's stubs (they
    are written for 3.12+, this package is checked as 3.11)."""
    dim = rows.dim
    try:
        np: Any = importlib.import_module("numpy")
    except ImportError:
        # q first: float.__mul__ takes the int code as its argument, not as self
        return [s * sum(map(float.__mul__, q, rows.codes[i * dim:(i + 1) * dim])) for i, s in enumerate(rows.scales)]
    codes = np.frombuffer(rows.codes, dtype=np.int8).reshape(-1, dim)
    qv = np.frombuffer(q, dtype=np.float32)
    out = np.empty(len(codes), dtype=np.float32)
    step = max(1, _BLOCK_BYTES // (4 * dim))
    buf = np.empty((step, dim), dtype=np.float32)
    for i in range(0, len(codes), step):
        block = codes[i:i + step]
        b = buf[:len(block)]
        b[...] = block
        np.dot(b, qv, out=out[i:i + len(block)])
    return list((out * np.frombuffer(rows.scales, dtype=np.float32)).tolist())


_KEYS: tuple[dict, list[tuple[str, int]], list[int] | None] | None = None


def _section_keys(meta: dict) -> tuple[list[tuple[str, int]], list[int] | None]:
    """Every section's key in the map's order, and its row, None when that is
    the rows' own order. Kept while the map is the one `load` keeps: made anew
    at each search they were a tenth of its time on 39,000 functions."""
    global _KEYS
    kept = _KEYS
    if kept is None or kept[0] is not meta:
        keys = [(rel, off) for rel, d in meta["docs"].items() for off in d["offsets"]]
        at = [d["row"] + i for d in meta["docs"].values() for i in range(len(d["offsets"]))]
        kept = _KEYS = (meta, keys, None if at == list(range(meta["rows"])) else at)
    return kept[1], kept[2]


def section_cosines(query: str, live: dict[str, float]) -> dict[tuple[str, int], float]:
    """Every section's cosine keyed (rel, offset), a PDF's page (rel, its
    number). A document whose file changed since it was embedded (`live` mtime
    differs) is left out: its vectors describe text that is no longer there.
    {} when nothing is embedded."""
    loaded = load()
    if loaded is None:
        return {}
    meta, rows = loaded
    vec = embed_texts([CONFIG.embedding_query_prefix + query])[0]
    if vec is None:
        raise RuntimeError(_NOT_NUMBERS)
    q = _unit(vec)
    if len(q) != meta["dim"]:
        raise RuntimeError(f"the endpoint answered {len(q)} dimensions, the store holds {meta['dim']}: run `silica-core index --embed --rebuild`")
    scores = _scores(rows, q)
    keys, at = _section_keys(meta)
    sections = dict(zip(keys, scores if at is None else map(scores.__getitem__, at)))
    if stale := {rel for rel, d in meta["docs"].items() if live.get(rel) != d["mtime"]}:
        sections = {key: s for key, s in sections.items() if key[0] not in stale}
    return sections


def rank(query: str, live: dict[str, float]) -> tuple[list[tuple[str, float]], dict[tuple[str, int], float]]:
    """Documents best first by their best section's cosine, and every section's."""
    sections = section_cosines(query, live)
    best: dict[str, float] = {}
    for (rel, _off), cosine in sections.items():
        best[rel] = max(cosine, best.get(rel, cosine))
    return sorted(best.items(), key=lambda kv: (-kv[1], kv[0])), sections
