# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""Learned weights for the words of code: shimmer (MIT, MinishLab), a table of
30,000 word pieces and, for each, the pieces near it in meaning. BM25 weighs a
word by how rare it is in this folder and matches it as written; here the
weights come from training, and `fetch` finds `download`. It votes on the order
of the code units a search has already found, so nothing of it is in the index.
In code only: the table is English, and notes may be in any language.

The scoring is the one model2vec's `SparseStaticModel` documents, on the pooled
units alone; that class needs scipy (110 MB) and this needs what the [dense]
extra already brings. The 1.5 MB are downloaded once, at a fixed revision, by
what builds the vectors (`fetch`): a search reads what is on disk and never
waits for a network, since it holds the index's lock."""
from __future__ import annotations

import math
import threading
from collections import Counter
from typing import Any, NamedTuple

_MODEL, _REVISION = "minishlab/shimmer", "5340bba846fb05cd1f1b8f027f2659f5fdbf2f06"
_POOL_EXPONENT = 0.7
_LONGEST_UNIT = 20_000  # characters read of one unit: a minified line is no function


class _Table(NamedTuple):
    tokenizer: Any
    codes: list[dict[int, float]]  # word piece -> the pieces it stands for, itself among them
    k1: float
    length_exponent: float


_loaded: _Table | None = None
_fetching: threading.Thread | None = None
FETCH_WAIT_S = 30.0  # with packets dropped the download gave up after 394 s


_FILES = ("config.json", "model.safetensors", "tokenizer.json")


def _table() -> _Table | str:
    """The table as it is on disk, or why there is none."""
    global _loaded
    if _loaded is None:
        try:
            import json
            from pathlib import Path

            # not `hf_hub_download`: told to read this disk alone, it still opens a connection
            from huggingface_hub import try_to_load_from_cache  # type: ignore[import-not-found]
            from safetensors.numpy import load_file  # type: ignore[import-not-found]
            from tokenizers import Tokenizer  # type: ignore[import-not-found]

            found = [try_to_load_from_cache(_MODEL, name, revision=_REVISION) for name in _FILES]
            if not all(isinstance(path, str) for path in found):
                return ("not downloaded yet: a server with vectors does it as it starts, "
                        "or `silica-core index --embed` where an embedding model is named")
            config, model, words = found
            arrays, settings = load_file(model), json.loads(Path(config).read_text(encoding="utf-8"))
            starts, pieces, weights = (arrays[f"embeddings.{name}"].tolist() for name in ("indptr", "indices", "data"))
            tokenizer = Tokenizer.from_file(words)
            tokenizer.no_truncation()
            tokenizer.no_padding()
            _loaded = _Table(tokenizer, [dict(zip(pieces[a:b], weights[a:b])) for a, b in zip(starts, starts[1:])],
                             settings["k1"], settings["length_exponent"])
        except Exception as e:  # no extra, never fetched, a file cut short: the search goes on without
            return f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
    return _loaded


def _download() -> None:
    try:
        from huggingface_hub import hf_hub_download
        for name in _FILES:  # forced: asked only when what is on disk does not load
            hf_hub_download(_MODEL, name, revision=_REVISION, force_download=True)
    except Exception:
        pass  # the next search says why it has no table


def fetch() -> None:
    """Download the table where it is missing, waiting `FETCH_WAIT_S` at most:
    the download goes on behind while the process lives (a command that ends
    there drops it), and the first search after it ends uses it.
    Tried once a process: a host with no network builds at every change."""
    global _fetching
    if _fetching is None and unavailable():
        _fetching = threading.Thread(target=_download, name="silica-code-words", daemon=True)
        _fetching.start()
        _fetching.join(FETCH_WAIT_S)


def unavailable() -> str | None:
    """Why the learned weights cannot vote, None when they can."""
    table = _table()
    return table if isinstance(table, str) else None


def scores(question: str, texts: list[str]) -> list[float]:
    """How well each text answers the question; all 0.0 with no table."""
    table = _table()
    if isinstance(table, str):
        return [0.0] * len(texts)
    codes = table.codes

    def pieces(text: str) -> Counter[int]:
        text = text[:_LONGEST_UNIT].encode("utf-8", "replace").decode()  # the tokenizer refuses half a character
        return Counter(table.tokenizer.encode(text, add_special_tokens=False).ids)

    asked = {piece: math.sqrt(n) * codes[piece].get(piece, 0.0) for piece, n in pieces(question).items()}
    out = []
    for text in texts:
        held = pieces(text)
        length = sum(n * codes[piece].get(piece, 0.0) for piece, n in held.items()) or 1.0
        score = 0.0
        for piece, weight in asked.items():
            if summed := sum(n * codes[near].get(piece, 0.0) for near, n in held.items()):
                impact = summed ** _POOL_EXPONENT / length ** table.length_exponent
                score += weight * impact / (impact + table.k1)
        out.append(score)
    return out
