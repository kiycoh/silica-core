# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""In what order a search shows the code units it ranked. Words and vectors
score each unit alone; what they cannot see is that a unit is the definition
the question names, that its file holds more of the answer, or that it is a
test of the code and not the code. The three rules and their sizes come from
semble (MIT, MinishLab), measured 2026-12-22 on its queries: on the 32
repositories they were chosen on, file nDCG@10 0.746 -> 0.809."""
from __future__ import annotations

import re
from pathlib import Path

from silica_core.kernel.code.codeast.base import read_as_code

Key = tuple[str, int]  # a unit: its file, and where in it the unit starts

_QUALIFIED = re.compile(r"\w+(?:(?:::|\\|->|[.#])\w+)*")
# a word nobody writes in prose: a capital after a small letter, or a _ inside
_IDENTIFIER = re.compile(r"\b(?=\w*(?:[a-z0-9][A-Z]|[A-Za-z0-9]_[A-Za-z0-9]))\w+\b")
_BESIDE_THE_CODE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|specs?|testing|_?examples?|benchmarks?|fixtures|legacy|_?compat|docs?_src|Tests?)/"
    r"|(?:^|/)(?:test_[^/]*|[^/]*(?:_test|_spec|\.test|\.spec|Tests?))\.[A-Za-z]+$"
    r"|(?:Spec|Suite)\.(?:scala|groovy)$")  # in Kotlin and Swift a CipherSuite is no test
_ASKED_FOR = re.compile(r"\b(?:test(?:s|ed|ing)?|specs?|examples?|benchmarks?|fixtures?)\b", re.IGNORECASE)


def _names(question: str) -> set[str]:
    """The identifiers a question holds. One that is nothing else is read as
    a name from a capital, a `_` or a qualifier on, unless it is a file's
    (`setup.py`, but `Response.json` is a method) or a version's; in a sentence `Parse` or `open` is a word."""
    question = question.strip()
    if _QUALIFIED.fullmatch(question) and re.search(r"[A-Z_]|\W", question):
        last = re.split(r"\W+", question)[-1]
        return set() if last[0].isdigit() or question[0].islower() and read_as_code(question) else {last}
    return set(_IDENTIFIER.findall(question))


def ordered(scores: dict[Key, float], titles: dict[Key, str], questions: list[str]) -> list[Key]:
    """The units best first, from their scores and the symbol each one is."""
    if not scores:
        return []
    best_of: dict[str, Key] = {}
    total: dict[str, float] = {}
    for key in sorted(scores, key=lambda key: (-scores[key], key)):
        best_of.setdefault(key[0], key)
        total[key[0]] = total.get(key[0], 0.0) + scores[key]
    top, most = max(scores.values()), max(total.values())
    out = dict(scores)
    for path, key in best_of.items():
        out[key] += 0.3 * top * total[path] / most
    top = max(out.values())
    ranked_files = {path.rsplit("/", 1)[-1] for path in best_of}
    names = set().union(*(_names(question) for question in questions if question.strip() not in ranked_files))
    files = {name.replace("_", "").lower() for name in names}
    asked_for = any(map(_ASKED_FOR.search, questions))
    for key in out:
        if titles[key].rsplit(".", 1)[-1] in names:
            out[key] += top * (3 if re.sub(r"[\W_]", "", Path(key[0]).stem).lower() in files else 2)
        if not asked_for and _BESIDE_THE_CODE.search(key[0]):
            out[key] *= 0.3
    return sorted(out, key=lambda key: (-out[key], key))
