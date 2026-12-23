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
import re
import time
from collections.abc import Iterable, Mapping
from itertools import accumulate
from pathlib import Path
from typing import Any, NamedTuple

from silica_core.kernel.write.frontmatter import split

# a file the walk met: its root-relative path, where it is, and the stat the walk made
Walked = tuple[str, "str | Path", os.stat_result]

_HEAD = 65536

# `[[target]]`, a heading or a label after the target, and nothing around it: a
# text that has a link in it is a text.
_LINK = re.compile(r"\[\[([^\[\]|#]+)(?:#[^\[\]|]*)?(?:\|[^\[\]]*)?\]\]")
# The keys whose values are a hierarchy: a `/` under any other is a path's, or an address's.
_TAG_KEYS = frozenset({"tags", "tag"})


class _Note:
    """A note as it was read. What a filter compares of a key is made when it
    is first asked and kept: every note is asked at every search, and of one key or two."""
    __slots__ = ("mtime_ns", "size", "props", "_given", "_texts")

    def __init__(self, mtime_ns: int, size: int, props: dict[Any, Any] | None) -> None:
        self.mtime_ns, self.size = mtime_ns, size
        self.props = props  # None: the block is there and is not a mapping
        self._given: dict[Any, Any] = props or {}  # by casefolded key, most often the same
        if any(type(k) is not str or k != k.casefold() for k in self._given):
            self._given = {}
            for k, v in (props or {}).items():
                self._given.setdefault(str(k).casefold(), v)  # `Due` beside `due`: the first is the note's
        self._texts: dict[str, frozenset[str]] | None = None

    def texts(self, key: str) -> frozenset[str]:
        """What `holds` compares; none for a key the note has not, or has empty."""
        if key not in self._given:
            return _NOTHING
        if self._texts is None:
            self._texts = {}
        if (kept := self._texts.get(key)) is None:
            kept = self._texts[key] = _texts(key, self._given[key])
        return kept


_NOTHING: frozenset[str] = frozenset()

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


def _link_path(text: str) -> str:
    """The target of a value that is a link, with its folder; "" for any other text."""
    link = _LINK.fullmatch(text)
    return link[1].strip() if link else ""


def _as_link(element: list[Any]) -> str:
    """`[[x]]` for a link written without quotes, which YAML reads as `x` in a
    list, and in two as an item of a block; "" for a list of anything else."""
    inner: Any = element
    for _ in range(2):  # and no deeper: an alias makes a list that holds itself
        if isinstance(inner, list) and len(inner) == 1:
            inner = inner[0]
    return "" if inner is None or isinstance(inner, (list, dict)) else f"[[{inner}]]".casefold()


def _texts(key: str, value: Any) -> frozenset[str]:
    """A property's values as compared, a list being each of its elements;
    none when it holds none (`mail_from: ""` is a mail with no sender). A link
    is also its path and, written with quotes, its name; a tag each of its
    ancestors."""
    texts: set[str] = set()
    for element in value if isinstance(value, list) else [value]:
        text = "" if element is None else str(element).strip().casefold()
        texts.add(text)
        if isinstance(element, list):  # whole: `- [1/2]` is the same value to YAML, and is no note named 2
            texts.add(_link_path(_as_link(element)))
        elif path := _link_path(text):
            texts |= {path, path.rpartition("/")[2].strip()}
        elif key in _TAG_KEYS and isinstance(element, str):
            # shortcut: 16 ancestors, then the tag whole; more at a vault whose tags go deeper. Each is as long
            # as its depth, so 60 KB of `a/a/a/…` would be 0.9 GB of them.
            texts.update(accumulate(text.removeprefix("#").split("/", 16), "{}/{}".format))
    return frozenset(texts - {""})


def _accepted(key: str, value: str) -> frozenset[str]:
    """The texts that answer a criterion's value: itself and, for a link, its
    path, for a tag, itself without the `#`. Never a link's name or a tag's
    ancestors: `[[A/Mario]]` would find `[[B/Mario]]`, `a/b` would find `a/c`."""
    return frozenset({value, _link_path(value) or (value.removeprefix("#") if key in _TAG_KEYS else value)})


def holds(props: Mapping[Any, Any], key: str, value: str) -> bool | None:
    """Whether `props` gives `value` to `key`, both as `parse_criterion` returns
    them; None when it carries no such key, or carries it empty."""
    have = next((_texts(key, v) for k, v in props.items() if str(k).casefold() == key), None)
    return not _accepted(key, value).isdisjoint(have) if have else None


# Half of a character as an escape: `json.dumps` writes an emoji as two of them.
_HALF = re.compile(r"\\(?:u|U0000)[dD][89a-fA-F]")


def _read_block(full: str | Path) -> dict[Any, Any] | None:
    """The note's properties, {} when it has none, None when its block is not a mapping or `split` refuses it."""
    with open(full, encoding="utf-8", errors="replace") as fh:
        text = fh.read(_HEAD)
        props, raw, _body = split(text)
        if raw is None and text.startswith("---") and len(text) == _HEAD:
            props, raw, _body = split(text + fh.read())  # the block closes further on, or never does
    try:
        str(props)
    except (ValueError, RecursionError):  # a hexadecimal of over 4,300 digits, which YAML reads and Python does not write
        return None
    if raw is not None and _HALF.search(raw):
        props = _joined(props, {})
    return {} if raw is None else props


def _joined(value: Any, seen: dict[int, Any]) -> Any:
    """`value` with every character written as two halves whole, and a half alone
    as U+FFFD: neither is UTF-8, and no reply could hold it. `seen`, by id, for an alias."""
    if isinstance(value, str):
        return value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    if id(value) in seen:
        return seen[id(value)]
    if isinstance(value, dict):
        whole: Any = seen.setdefault(id(value), {})
        whole.update((_joined(k, seen), _joined(v, seen)) for k, v in value.items())
    elif isinstance(value, list):
        whole = seen.setdefault(id(value), [])
        whole.extend(_joined(element, seen) for element in value)
    elif isinstance(value, (tuple, set)):  # a key that is a list, a `!!pairs`, a `!!set`
        whole = type(value)(_joined(element, seen) for element in value)
    else:
        return value
    return whole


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
                yield rel, _Note(0, 0, None)
                continue
            kept = _Note(st.st_mtime_ns, st.st_size, props)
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
    accepted = [(key, _accepted(key, value)) for key, value in asked]
    paths, unreadable = [], 0
    for rel, note in _notes(walked):
        unreadable += note.props is None
        if unknown:
            unknown -= {key for key in unknown if note.texts(key)}
        if all(not values.isdisjoint(note.texts(key)) for key, values in accepted):
            paths.append(rel)
    return Matched(frozenset(paths), list(dict.fromkeys(key for key, _ in asked if key in unknown)), unreadable)
