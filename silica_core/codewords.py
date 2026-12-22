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
extra already brings. The 1.5 MB are downloaded once, at a fixed revision."""
from __future__ import annotations

import functools
import math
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


@functools.cache
def _table() -> _Table | str:
    """The table, or why there is none: asked once a process, so that a
    machine with no network waits for it once and not at every search."""
    try:
        import json
        from pathlib import Path

        from huggingface_hub import hf_hub_download  # type: ignore[import-not-found]
        from safetensors.numpy import load_file  # type: ignore[import-not-found]
        from tokenizers import Tokenizer  # type: ignore[import-not-found]

        config, model, words = (hf_hub_download(_MODEL, name, revision=_REVISION)
                                for name in ("config.json", "model.safetensors", "tokenizer.json"))
        arrays, settings = load_file(model), json.loads(Path(config).read_text(encoding="utf-8"))
        starts, pieces, weights = (arrays[f"embeddings.{name}"].tolist() for name in ("indptr", "indices", "data"))
        tokenizer = Tokenizer.from_file(words)
        tokenizer.no_truncation()
        tokenizer.no_padding()
        return _Table(tokenizer, [dict(zip(pieces[a:b], weights[a:b])) for a, b in zip(starts, starts[1:])],
                      settings["k1"], settings["length_exponent"])
    except Exception as e:  # no extra, no network, a file cut short: the search goes on without
        return f"{type(e).__name__}: {e}"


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
        return Counter(table.tokenizer.encode(text[:_LONGEST_UNIT], add_special_tokens=False).ids)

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
