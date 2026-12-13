# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""The properties of every note, its frontmatter as it is on disk now, and the
notes that carry a value.

Fresh on every call: the caller walks the tree, and a note is read again when
its time or size moved. What was read stays in this process and is written
nowhere, so a search that asks for no property pays nothing for this.
"""
from __future__ import annotations

import os
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from silica_core.kernel.write.frontmatter import split

# a file the walk met: its root-relative path, where it is, and the stat the walk made
Walked = tuple[str, "str | Path", os.stat_result]

_HEAD = 65536


class _Note(NamedTuple):
    mtime_ns: int
    size: int
    props: dict[Any, Any] | None  # None: the block is there and is not a mapping
    texts: dict[str, frozenset[str]]  # what `holds` compares, ready: a filter asks every note at every search


# By absolute path. shortcut: nothing leaves it, 2.3 KB a note with four properties
# (2026-12-13); reopen at a process that serves 100k notes over its life, 230 MB.
_MEMO: dict[str, _Note] = {}
# A note this young is read again: two writes inside one tick of the disk's
# clock, 2 s on exFAT, leave one time, and `open` and `shut` are one size.
_SETTLED_NS = 2_000_000_000


def parse_criterion(text: str) -> tuple[str, str]:
    """`key: value` as both halves casefolded, the quotes around the value
    dropped. Raises ValueError naming the text when a half is missing."""
    key, _, value = text.partition(":")
    key, value = key.strip(), value.strip().strip("\"'").strip()
    if not (key and value):
        raise ValueError(f'a property is asked for as "key: value", not {text!r}')
    return key.casefold(), value.casefold()


def parse_criteria(prop: list[str] | None) -> list[tuple[str, str]]:
    """No list and an empty one are no filter: models send `[]` for an
    argument they do not use."""
    return [parse_criterion(text) for text in prop or []]


def _texts(value: Any) -> frozenset[str]:
    """A property's values as compared, a list being each of its elements;
    none when it holds none (`mail_from: ""` is a mail with no sender)."""
    return frozenset(s.casefold() for v in (value if isinstance(value, list) else [value])
                     if v is not None and (s := str(v).strip()))


def holds(props: Mapping[Any, Any], key: str, value: str) -> bool | None:
    """Whether `props` gives `value` to `key`, both as `parse_criterion` returns
    them; None when it carries no such key, or carries it empty."""
    have = next((_texts(v) for k, v in props.items() if str(k).casefold() == key), None)
    return value in have if have else None


def _read_block(full: str | Path) -> dict[Any, Any] | None:
    """The note's properties, {} when it has none, None when its block is not a mapping."""
    with open(full, encoding="utf-8", errors="replace") as fh:
        text = fh.read(_HEAD)
        props, raw, _body = split(text)
        if raw is None and text.startswith("---") and len(text) == _HEAD:
            props, raw, _body = split(text + fh.read())  # the block closes further on, or never does
    return {} if raw is None else props


def _notes(walked: Iterable[Walked]) -> Iterable[tuple[str, _Note]]:
    for rel, full, st in walked:
        if not rel.lower().endswith(".md"):
            continue
        key = os.fspath(full)
        kept = _MEMO.get(key)
        if kept is None or kept.mtime_ns != st.st_mtime_ns or kept.size != st.st_size:
            try:
                props = _read_block(full)
            except OSError:
                # Closed to us, or gone since the walk: said to be unreadable, where `{}` would pass it for a note
                # with no property. Not kept, because a permission that comes back moves neither time nor size.
                yield rel, _Note(0, 0, None, {})
                continue
            texts: dict[str, frozenset[str]] = {}
            for k, v in (props or {}).items():
                texts.setdefault(str(k).casefold(), _texts(v))
            kept = _Note(st.st_mtime_ns, st.st_size, props, texts)
            if abs(time.time_ns() - st.st_mtime_ns) > _SETTLED_NS:
                _MEMO[key] = kept
        yield rel, kept


def read_map(walked: Iterable[Walked]) -> dict:
    """`props` (path -> its properties), `unreadable` (the notes whose block is
    not a mapping, or that could not be opened) and `notes`, how many Markdown
    files were among `walked`. The values are as YAML reads them, dates
    included, and are this module's own: read them, do not change them."""
    props: dict[str, dict] = {}
    unreadable: list[str] = []
    for rel, note in _notes(walked):
        if note.props is None:
            unreadable.append(rel)
        else:
            props[rel] = dict(note.props)
    return {"props": props, "unreadable": unreadable, "notes": len(props) + len(unreadable)}


class Matched(NamedTuple):
    paths: frozenset[str]
    unknown: list[str]  # keys asked for that no note carries: usually a typo
    unreadable: int


def matching(walked: Iterable[Walked], asked: list[tuple[str, str]]) -> Matched:
    """The notes among `walked` for which every criterion `holds`."""
    unknown = {key for key, _ in asked}
    paths, unreadable = [], 0
    for rel, note in _notes(walked):
        unreadable += note.props is None
        if unknown:
            unknown -= {key for key in unknown if note.texts.get(key)}
        if all(value in note.texts.get(key, ()) for key, value in asked):
            paths.append(rel)
    return Matched(frozenset(paths), list(dict.fromkeys(key for key, _ in asked if key in unknown)), unreadable)
