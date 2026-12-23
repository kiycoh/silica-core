# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""The properties of every note, its frontmatter as it is on disk now, and the
notes that carry a value.

Fresh on every call: the caller walks the tree, and a note is read again when
its time or size moved. What was read stays in this process and is written
nowhere, so a search that asks for no property pays nothing for this.
"""
from __future__ import annotations

import datetime
import math
import operator
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping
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

# `key <op> value`: no colon before the operator, which is the first in the text.
_COMPARISON = re.compile(r"([^:<>]+)(<=|>=|<|>)(.*)", re.DOTALL)
_OPERATORS: dict[str, Callable[[Any, Any], bool]] = {
    "<=": operator.le, ">=": operator.ge, "<": operator.lt, ">": operator.gt}
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[Tt ].+)?")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(\.[0-9]*)?|(\.[0-9]+))([eE][+-]?[0-9]+)?")  # `float` alone takes 1_000, nan and １


_Readings = tuple[tuple[datetime.datetime, ...], tuple[int | float, ...]]


class _Note:
    """A note as it was read. What a filter compares of a key is made when it
    is first asked and kept: every note is asked at every search, and of one key or two."""
    __slots__ = ("mtime_ns", "size", "props", "_given", "_texts", "_readings")

    def __init__(self, mtime_ns: int, size: int, props: dict[Any, Any] | None) -> None:
        self.mtime_ns, self.size = mtime_ns, size
        self.props = props  # None: the block is there and is not a mapping
        self._given: dict[Any, Any] = props or {}  # by casefolded key, most often the same
        if any(type(k) is not str or k != k.casefold() for k in self._given):
            self._given = {}
            for k, v in (props or {}).items():
                self._given.setdefault(str(k).casefold(), v)  # `Due` beside `due`: the first is the note's
        self._texts: dict[str, frozenset[str]] | None = None
        self._readings: dict[str, _Readings] | None = None

    def texts(self, key: str) -> frozenset[str]:
        """What `holds` compares; none for a key the note has not, or has empty."""
        if key not in self._given:
            return _NOTHING
        if self._texts is None:
            self._texts = {}
        if (kept := self._texts.get(key)) is None:
            kept = self._texts[key] = _texts(key, self._given[key])
        return kept

    def readings(self, key: str) -> _Readings:
        """The dates and the numbers among a key's values, for a comparison and an order."""
        if key not in self._given:
            return _NO_READINGS
        if self._readings is None:
            self._readings = {}
        if (kept := self._readings.get(key)) is None:
            given = self._given[key]
            elements = given if isinstance(given, list) else [given]
            kept = self._readings[key] = (tuple(when for element in elements if (when := _as_date(element)) is not None),
                                          tuple(n for element in elements if (n := _as_number(element)) is not None))
        return kept


_NOTHING: frozenset[str] = frozenset()
_NO_READINGS: _Readings = ((), ())

# By absolute path. shortcut: nothing leaves it, 2.3 KB a note with four properties
# (2026-12-13); reopen at a process that serves 100k notes over its life, 230 MB.
_MEMO: dict[str, _Note] = {}
# A note this young is read again: two writes inside one tick of the disk's
# clock, 2 s on exFAT, leave one time, and `open` and `shut` are one size.
_SETTLED_NS = 2_000_000_000


class Comparison(NamedTuple):
    key: str
    op: str
    bound: datetime.datetime | int | float
    whole_day: bool  # the bound is a day with no time


def _as_date(value: Any) -> datetime.datetime | None:
    """A date, as YAML read it or in a text; None for any other value. The
    clock as it is written, the zone dropped: Python orders no zoned time
    against a plain one, and one key holds both. A day is its midnight."""
    if isinstance(value, str):
        text = value.strip()
        if not _DATE.fullmatch(text):  # `fromisoformat` alone takes 20261223, a number here
            return None
        try:
            value = datetime.datetime.fromisoformat(text)
        except ValueError:
            return None
    if isinstance(value, datetime.datetime):
        return value.replace(tzinfo=None)
    return datetime.datetime.combine(value, datetime.time()) if isinstance(value, datetime.date) else None


def _as_number(value: Any) -> int | float | None:
    """A finite number, as YAML read it or in a text; None for any other value, `true` included."""
    if isinstance(value, str):
        parts = _NUMBER.fullmatch(value.strip())
        if not parts:
            return None
        try:
            value = float(value) if any(parts.groups()) else int(value)  # an int stays exact past 2**53
        except ValueError:  # more digits than Python turns into an int
            return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if isinstance(value, int) or math.isfinite(value) else None


def _comparable(note: _Note, asked: Comparison) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    """The property's values that are of the bound's kind, and those of the other."""
    dates, numbers = note.readings(asked.key)
    return (dates, numbers) if isinstance(asked.bound, datetime.datetime) else (numbers, dates)


def _compares(values: tuple[Any, ...], asked: Comparison) -> bool:
    """Whether any of a property's values, all of the bound's kind, is on the asked side of it."""
    holds_for, bound = _OPERATORS[asked.op], asked.bound
    if asked.whole_day and isinstance(bound, datetime.datetime):
        return any(holds_for(when.date(), bound.date()) for when in values)
    return any(holds_for(value, bound) for value in values)


def parse_criterion(text: str) -> tuple[str, str]:
    """`key: value` as both halves casefolded, the quotes around the value
    dropped. Raises ValueError naming the text when a half is missing."""
    key, _, value = text.partition(":")
    key, value = key.strip(), value.strip().strip("\"'").strip()
    if not (key and value):
        raise ValueError('a property is asked for as "key: value", or compared with a date or a number '
                         f'as "due >= 2026-12-23", not {text!r}')
    return key.casefold(), value.casefold()


def _parse_comparison(text: str) -> Comparison | None:
    """`key <op> value` when the value is a date or a number; None for any other text,
    which is an equality or nothing."""
    parts = _COMPARISON.fullmatch(text)
    if not parts or not (key := parts[1].strip()):
        return None
    value = parts[3].strip().strip("\"'").strip()
    date = _as_date(value)
    bound = _as_number(value) if date is None else date
    return None if bound is None else Comparison(key.casefold(), parts[2], bound, date is not None and len(value) == 10)


def parse_criteria(prop: list[str] | None) -> list[tuple[str, str] | Comparison]:
    """Each text as what `matching` asks, its key first. No list and an empty
    one are no filter: models send `[]` for an argument they do not use."""
    return [_parse_comparison(text) or parse_criterion(text) for text in prop or []]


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
    uncomparable: int = 0  # notes that carry a key asked by comparison, with no value of the bound's kind
    notes: Mapping[str, _Note] = {}  # those of `paths`, for `in_order`
    hints: tuple[str, ...] = ()  # what to write instead of a criterion that was read as something else


def matching(walked: Iterable[Walked], asked: list[tuple[str, str] | Comparison], order_key: str = "") -> Matched:
    """The notes among `walked` for which every criterion `holds`, or compares.
    `order_key` narrows nothing and is named among `unknown` as theirs are."""
    keys = [criterion[0] for criterion in asked] + [order_key] * bool(order_key)
    unknown = set(keys)
    compared = [(at, c) for at, c in enumerate(asked) if isinstance(c, Comparison)]
    with_operator = [(at, c) for at, c in enumerate(asked) if not isinstance(c, Comparison) and c[1][0] in "<>"]
    passed_by, own_kind, other_kind = [0] * len(asked), [0] * len(asked), [0] * len(asked)  # notes, by criterion
    accepted = [(c[0], _accepted(c[0], c[1])) for c in asked if not isinstance(c, Comparison)]
    passing: dict[str, _Note] = {}
    unreadable = uncomparable = 0
    for rel, note in _notes(walked):
        unreadable += note.props is None
        compares, lacking = True, False
        for at, c in compared:
            own, other = _comparable(note, c)
            passes = _compares(own, c)
            compares = compares and passes
            lacking = lacking or (not own and bool(note.texts(c.key)))
            passed_by[at] += passes
            own_kind[at] += bool(own)
            other_kind[at] += bool(other)
        uncomparable += lacking
        for at, equality in with_operator:
            passed_by[at] += not _accepted(*equality).isdisjoint(note.texts(equality[0]))
        if unknown:
            unknown -= {key for key in unknown if note.texts(key)}
        if compares and all(not values.isdisjoint(note.texts(key)) for key, values in accepted):
            passing[rel] = note
    hints = [_misread(c, c[0] in unknown, other_kind[at] > own_kind[at]) for at, c in enumerate(asked) if not passed_by[at]]
    return Matched(frozenset(passing), list(dict.fromkeys(key for key in keys if key in unknown)), unreadable,
                   uncomparable, passing, tuple(hint for hint in hints if hint))


def _misread(asked: tuple[str, str] | Comparison, key_is_unknown: bool, holds_the_other_kind: bool) -> str:
    """What to write instead of a criterion no note passed, when it was read as
    something its writer did not mean; "" otherwise. A kind, never a value."""
    if isinstance(asked, Comparison):
        if not holds_the_other_kind:
            return ""
        by_date = isinstance(asked.bound, datetime.datetime)
        return (f"`{asked.key}` holds numbers: write `{asked.key} {asked.op}` and a number" if by_date
                else f"`{asked.key}` holds dates: write `{asked.key} {asked.op} YYYY-MM-DD`")
    key, value = asked
    needs = "a comparison is `key >= YYYY-MM-DD`, or a number in place of the date"
    if key_is_unknown and ("<" in key or ">" in key):
        return f"`{key}` was read as a key: {needs}"
    return f"`{value}` was read as a value: {needs}" if value[0] in "<>" else ""


def parse_order(text: str) -> tuple[str, bool]:
    """The key a listing is ordered by, "" for none, and whether from the last value to the first."""
    asked = text.strip()
    key = asked.removeprefix("-").strip().casefold()
    if asked and not key:
        raise ValueError(f'an order is a property\'s key, "due" or from the last "-due", not {text!r}')
    return key, asked.startswith("-")


def in_order(notes: Mapping[str, _Note], key: str, descending: bool = False) -> dict[str, Any]:
    """Each note's path and what places it, in the order of `key`'s values; then
    the notes with none to compare, by path, and None. The values are dates or
    numbers, whichever more notes give: neither orders against the other."""
    dates = {rel: days for rel, note in notes.items() if (days := note.readings(key)[0])}
    numbers = {rel: amounts for rel, note in notes.items() if (amounts := note.readings(key)[1])}
    values: Mapping[str, tuple[Any, ...]] = dates if len(dates) >= len(numbers) else numbers
    end = max if descending else min
    placed = {rel: end(of_note) for rel, of_note in values.items()}
    by_value = sorted(sorted(placed), key=placed.__getitem__, reverse=descending)  # stable: ties stay by path
    return {rel: placed[rel] for rel in by_value} | dict.fromkeys(sorted(notes.keys() - placed.keys()))


def written(note: _Note, key: str, placed: Any) -> Any:
    """The property's value that reads as `placed`, as YAML gives it; a date in
    ISO, which JSON has no type for."""
    if placed is None:
        return None
    read = _as_date if isinstance(placed, datetime.datetime) else _as_number
    given = next(v for k, v in (note.props or {}).items() if str(k).casefold() == key)
    value = next(v for v in (given if isinstance(given, list) else [given]) if read(v) == placed)
    return value.isoformat() if isinstance(value, datetime.date) else value
