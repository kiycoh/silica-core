# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""The properties of every note, its frontmatter as it is on disk now, and the
notes that carry a value.

Fresh on every call: the caller walks the tree, and a note is read again when
its time or size moved. What was read stays in this process and is written
nowhere, so a search that asks for no property pays nothing for this.
"""
from __future__ import annotations

import copy
import datetime
import json
import math
import operator
import os
import re
import time
from collections import Counter
from collections.abc import Callable, Container, Iterable, Mapping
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
    __slots__ = ("mtime_ns", "size", "props", "given", "_texts", "_readings")

    def __init__(self, mtime_ns: int, size: int, props: dict[Any, Any] | None) -> None:
        self.mtime_ns, self.size = mtime_ns, size
        self.props = props  # None: the block is there and is not a mapping
        self.given: dict[Any, Any] = props or {}  # by casefolded key, most often the same
        if any(type(k) is not str or k != k.casefold() for k in self.given):
            self.given = {}
            for k, v in (props or {}).items():
                self.given.setdefault(str(k).casefold(), v)  # `Due` beside `due`: the first is the note's
        self._texts: dict[str, frozenset[str]] | None = None
        self._readings: dict[str, _Readings] | None = None

    def texts(self, key: str) -> frozenset[str]:
        """What `holds` compares; none for a key the note has not, or has empty."""
        if key not in self.given:
            return _NOTHING
        if self._texts is None:
            self._texts = {}
        if (kept := self._texts.get(key)) is None:
            kept = self._texts[key] = _texts(key, self.given[key])
        return kept

    def readings(self, key: str) -> _Readings:
        """The dates and the numbers among a key's values, for a comparison and an order."""
        if key not in self.given:
            return _NO_READINGS
        if self._readings is None:
            self._readings = {}
        if (kept := self._readings.get(key)) is None:
            given = self.given[key]
            elements = given if isinstance(given, list) else [given]
            kept = self._readings[key] = (tuple(when for element in elements if (when := _as_date(element)) is not None),
                                          tuple(n for element in elements if (n := _as_number(element)) is not None))
        return kept


_NOTHING: frozenset[str] = frozenset()
_NO_READINGS: _Readings = ((), ())

# By absolute path. shortcut: nothing leaves it, 0.7 KB a note with four properties
# (2026-12-23), and more for each key asked; reopen at a process that serves 100k
# notes over its life.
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


def _bare(value: str) -> str:
    """`value` without any quote at either end, paired or not."""
    return value.strip().strip("\"'").strip()


def parse_criterion(text: str) -> tuple[str, str]:
    """`key: value` as both halves casefolded, a pair of quotes around the value
    dropped: one with no partner may be the value's own, and `_accepted` reads it
    both ways. Raises ValueError naming the text when a half is missing."""
    key, _, value = text.partition(":")
    key, value = key.strip(), value.strip()
    if value[:1] in ("'", '"') and value[-1] == value[0]:
        value = value[1:-1].strip()
    if not (key and _bare(value)):
        raise ValueError('a property is asked for as "key: value", or compared with a date or a number '
                         f'as "due >= 2026-12-23", not {text!r}')
    return key.casefold(), value.casefold()


def _parse_comparison(text: str) -> Comparison | None:
    """`key <op> value` when the value is a date or a number; None for any other text,
    which is an equality or nothing."""
    parts = _COMPARISON.fullmatch(text)
    if not parts or not (key := parts[1].strip()):
        return None
    value = _bare(parts[3])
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
    return "" if inner is None or isinstance(inner, (list, dict)) else f"[[{inner}]]"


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
            texts.add(_link_path(_as_link(element)).casefold())
        elif path := _link_path(text):
            texts |= {path, path.rpartition("/")[2].strip()}
        elif key in _TAG_KEYS and isinstance(element, str):
            # shortcut: 16 ancestors, then the tag whole; more at a vault whose tags go deeper. Each is as long
            # as its depth, so 60 KB of `a/a/a/…` would be 0.9 GB of them.
            texts.update(accumulate(text.removeprefix("#").split("/", 16), "{}/{}".format))
    return frozenset(texts - {""})


def _accepted(key: str, value: str) -> frozenset[str]:
    """The texts that answer a criterion's value: itself, with the quotes left at
    its ends and without, and, for a link, its path, for a tag, itself without the `#`. Never a link's name or a tag's
    ancestors: `[[A/Mario]]` would find `[[B/Mario]]`, `a/b` would find `a/c`."""
    texts = {value, _bare(value)}
    return frozenset(texts | {_link_path(text) or (text.removeprefix("#") if key in _TAG_KEYS else text) for text in texts})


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


def read_notes(walked: Iterable[Walked]) -> dict[str, _Note]:
    """The notes among `walked`, by path, for `matching` and `vocabulary`."""
    return dict(_notes(walked))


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
    barren: tuple[str, ...] = ()  # the keys notes carry whose criterion no note passed, with nothing in `hints`


def matching(notes: Mapping[str, _Note], asked: list[tuple[str, str] | Comparison], order_key: str = "") -> Matched:
    """Those of `notes` for which every criterion `holds`, or compares.
    `order_key` narrows nothing and is named among `unknown` as theirs are."""
    keys = [criterion[0] for criterion in asked] + [order_key] * bool(order_key)
    unknown = set(keys)
    compared = [(at, c) for at, c in enumerate(asked) if isinstance(c, Comparison)]
    passed_by, own_kind, other_kind = [0] * len(asked), [0] * len(asked), [0] * len(asked)  # notes, by criterion
    accepted = [(c[0], _accepted(c[0], c[1])) for c in asked if not isinstance(c, Comparison)]
    passing: dict[str, _Note] = {}
    unreadable = uncomparable = 0
    for rel, note in notes.items():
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
        if unknown:
            unknown -= {key for key in unknown if note.texts(key)}
        if compares and all(not values.isdisjoint(note.texts(key)) for key, values in accepted):
            passing[rel] = note
    failed: list[tuple[int, tuple[str, str] | Comparison]] = []
    if not passing:  # else a note passed each criterion
        equalities = iter(accepted)
        for at, criterion in enumerate(asked):
            if not isinstance(criterion, Comparison):
                key, values = next(equalities)
                passed_by[at] = sum(not values.isdisjoint(note.texts(key)) for note in notes.values())
            if not passed_by[at]:
                failed.append((at, criterion))
    hints = {at: _misread(criterion, criterion[0] in unknown, other_kind[at] > own_kind[at]) for at, criterion in failed}
    return Matched(frozenset(passing), list(dict.fromkeys(key for key in keys if key in unknown)), unreadable,
                   uncomparable, passing, tuple(hint for hint in hints.values() if hint),
                   tuple(dict.fromkeys(criterion[0] for at, criterion in failed if not hints[at] and criterion[0] not in unknown)))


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
    return f"`{value}` was read as a value: {needs}" if _bare(value)[0] in "<>" else ""


def parse_order(text: str) -> tuple[str, bool]:
    """The key a listing is ordered by, "" for none, and whether from the last value to the first."""
    asked = text.strip()
    key = asked.removeprefix("-").strip().casefold()
    if asked and not key:
        raise ValueError(f'an order is a property\'s key, "due" or from the last "-due", not {text!r}')
    return key, asked.startswith("-")


def _placing(dates: Mapping[str, tuple[Any, ...]], numbers: Mapping[str, tuple[Any, ...]]) -> Mapping[str, tuple[Any, ...]]:
    """The values that order a key's notes, both by path: dates or numbers, whichever more notes give."""
    return dates if len(dates) >= len(numbers) else numbers


def in_order(notes: Mapping[str, _Note], key: str, descending: bool = False) -> dict[str, Any]:
    """Each note's path and what places it, in the order of `key`'s values; then
    the notes with none to compare, by path, and None. The values are dates or
    numbers, whichever more notes give: neither orders against the other."""
    dates = {rel: days for rel, note in notes.items() if (days := note.readings(key)[0])}
    numbers = {rel: amounts for rel, note in notes.items() if (amounts := note.readings(key)[1])}
    end = max if descending else min
    placed = {rel: end(of_note) for rel, of_note in _placing(dates, numbers).items()}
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


# What a vocabulary lists of a key and of a folder, and its size as JSON; a text over _LONG is cut when that is passed.
_VALUES, _KEYS, _SIZE, _LONG = 20, 40, 4096, 40


# The last vocabulary and the notes it is of, which a search may ask for at every call.
_TOLD: tuple[Mapping[str, _Note], bool, dict[str, Any]] | None = None


class _Key:
    """What the notes say under one key."""

    def __init__(self) -> None:
        self.notes = 0
        self.kinds: Counter[str] = Counter()  # of values, a list being each of its elements
        self.spelled: Counter[str] = Counter()  # values as written -> notes, a note giving one spelling of each
        self.links: Counter[str] = Counter()  # the names its links have, casefolded -> notes
        self.dates: dict[str, tuple[Any, ...]] = {}  # by the note's path
        self.numbers: dict[str, tuple[Any, ...]] = {}

    def values(self) -> dict[str, tuple[str, int]]:
        """Each value, casefolded as a criterion compares it -> as most notes write it, and in how many notes."""
        out: dict[str, tuple[str, int]] = {}
        for text, count in _commonest(self.spelled):
            fold = text.casefold()
            spelling, notes = out.get(fold, (text, 0))
            out[fold] = spelling, notes + count
        return out


class _Gathered:
    """What some notes say, counted in and out a note at a time. `links_reach`
    when the notes the links name are among them: then `to` can be told."""

    def __init__(self, links_reach: bool) -> None:
        self.links_reach = links_reach
        self.keys: dict[str, _Key] = {}
        self.types: dict[str, tuple[str, ...]] = {}  # by path, the values of `type`, casefolded
        self.notes = self.with_properties = self.unreadable = 0
        self.told: dict[str, Any] | None = None  # the vocabulary and the hint, until a note changes
        self.hint: list[str] | None = None

    def count(self, rel: str, note: _Note, said: Iterable[tuple[str, list[tuple[str, str, Any]]]], by: int) -> None:
        """One note in (`by` 1) or out (-1)."""
        self.told = self.hint = None
        self.notes += by
        self.unreadable += by * (note.props is None)
        any_key = False
        for name, values in said:
            any_key = True
            key = self.keys.setdefault(name, _Key())
            key.notes += by
            shown: dict[str, str] = {}
            for _, text, _ in values:
                if text:
                    shown.setdefault(text.casefold(), text)
            _add(key.kinds, Counter(kind for kind, _, _ in values), by)
            _add(key.spelled, dict.fromkeys(shown.values(), 1), by)
            if self.links_reach:
                _add(key.links, dict.fromkeys((text.casefold() for kind, text, _ in values if kind == "link"), 1), by)
                if name == "type":
                    self.types[rel] = tuple(shown)
            for kind, readings in (("date", key.dates), ("number", key.numbers)):
                if of_kind := tuple(reading for of, _, reading in values if of == kind):
                    readings[rel] = of_kind
                if by < 0:
                    readings.pop(rel, None)
            if not key.notes:
                del self.keys[name]
        self.with_properties += by * any_key
        if by < 0:
            self.types.pop(rel, None)


def _add(counts: Counter[str], of_note: Mapping[str, int], by: int) -> None:
    for what, times in of_note.items():
        counts[what] += by * times
        if not counts[what]:
            del counts[what]


def _commonest(counts: Counter[str]) -> list[tuple[str, int]]:
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def _said(key: str, element: Any) -> tuple[str, str, Any]:
    """The kind of one value, the text that asks for it, "" for a mapping, which
    nothing asks for, and the date or the number it reads as, else None."""
    if isinstance(element, dict):
        return "mapping", "", None
    if isinstance(element, list) and (path := _link_path(_as_link(element))):
        return "link", path, None  # whole, as `_texts` has it
    if isinstance(element, str) and (path := _link_path(element.strip())):
        return "link", path.rpartition("/")[2].strip() or path, None
    text = str(element).strip()
    if key in _TAG_KEYS:
        text = text.removeprefix("#")
    if (day := _as_date(element)) is not None:
        return "date", text, day
    amount = _as_number(element)
    return "text" if amount is None else "number", text, amount


def _each_key(note: _Note, only: Container[str] | None = None) -> Iterable[tuple[str, list[tuple[str, str, Any]]]]:
    """Each key a note gives a value, casefolded, and what `_said` makes of its values, a list being each of its elements."""
    for name, given in note.given.items():
        if only is not None and name not in only:
            continue
        if said := [_said(name, element) for element in (given if isinstance(given, list) else [given])
                    if element is not None and str(element).strip()]:
            yield name, said


def _gathered(notes: Mapping[str, _Note], links_reach: bool, only: Container[str] | None = None) -> _Gathered:
    gathered = _Gathered(links_reach)
    for rel, note in notes.items():
        gathered.count(rel, note, _each_key(note, only), 1)
    return gathered


def _kind(kinds: Mapping[str, int]) -> str:
    if kinds.keys() <= {"text", "mapping"}:
        return "text"
    return "mixed" if len(kinds) > 1 else next(iter(kinds))


def _entry(name: str, key: _Key, notes: Mapping[str, _Note], to: Counter[str]) -> dict[str, Any]:
    kinds, kind = dict(_commonest(key.kinds)), _kind(key.kinds)
    entry: dict[str, Any] = {"key": name, "kind": kind, "notes": key.notes}
    if kinds.keys() != {kind}:
        entry["kinds"] = kinds
    if to:
        entry["to"] = dict(_commonest(to))
    placing = _placing(key.dates, key.numbers)
    if key.kinds["date" if placing is key.dates else "number"] * 2 > key.kinds.total():  # 5 numbers in 3,130 are no range
        readings = [(reading, rel) for rel, given in placing.items() for reading in given]
        entry["min"], entry["max"] = (written(notes[rel], name, reading) for reading, rel in (min(readings), max(readings)))
    if kind in ("date", "number"):
        return entry
    values = key.values()
    if len(values) > _VALUES:
        return {**entry, "distinct": len(values)}
    by_count = sorted(values.items(), key=lambda item: (-item[1][1], item[0]))
    return {**entry, "values": [[spelling, count] for _, (spelling, count) in by_count], "more": 0}


def _reached(key: _Key, types: Mapping[str, set[str]], spelling: Mapping[str, tuple[str, int]]) -> Counter[str]:
    """How many of a key's links reach a note of each type, "" for no note or no type;
    none when links are not most of its values. A name several notes have counts under each of their types."""
    if key.kinds["link"] * 2 <= key.kinds.total():
        return Counter()
    return Counter(spelling[kind][0] if kind else "" for name in key.links for kind in types.get(name) or ("",))


def _narrowed(entry: Mapping[str, Any], values: int, cut: list[str]) -> dict[str, Any]:
    """An entry with its long texts cut, each added to `cut`, and the first `values` of its values and types."""
    def short(said: Any) -> Any:
        text = str(said)
        if len(text) <= _LONG:
            return said
        cut.append(text)
        return text[:_LONG - 1] + "…"

    out = {field: short(said) if field in ("key", "min", "max") else said for field, said in entry.items()}
    if "to" in entry:
        to: Counter[str] = Counter()  # adds up two types that are one once cut
        for kind, count in list(entry["to"].items())[:values]:
            to[short(kind)] += count
        out["to"] = dict(to)
        if len(entry["to"]) > values:
            out["to_more"] = len(entry["to"]) - values
    if "values" in entry:
        out["values"] = [[short(text), count] for text, count in entry["values"][:values]]
        out["more"] = len(entry["values"]) - len(out["values"])
    return out


def vocabulary(notes: Mapping[str, _Note], links_reach: bool = True) -> dict[str, Any]:
    """What `_vocabulary` tells of every key, kept until a note changes."""
    global _TOLD
    kept = _TOLD
    # by identity: a note not read again is the same object, and one whose list holds itself cannot be compared
    if kept is not None and kept[1] == links_reach and kept[0].keys() == notes.keys() \
            and all(note is kept[0][rel] for rel, note in notes.items()):
        return copy.deepcopy(kept[2])
    told = _vocabulary(_gathered(notes, links_reach), notes)
    _TOLD = (notes, links_reach, told)
    return copy.deepcopy(told)


def values_of(notes: Mapping[str, _Note], keys: Container[str]) -> list[dict[str, Any]]:
    """The vocabulary's entries of `keys`, for the criteria that found nothing under them."""
    return _vocabulary(_gathered(notes, links_reach=False, only=keys), notes)["keys"]


def _vocabulary(gathered: _Gathered, notes: Mapping[str, _Note]) -> dict[str, Any]:
    """The keys the notes carry, those more notes carry first, each with its
    kind and its values or its range. Over its size the long texts are cut,
    then the values, then the keys, and each cut is counted: every key has one
    value before the first keys have more. `notes` are those gathered, or more."""
    types: dict[str, set[str]] = {}  # what a link may name, a note's name or its path as `[[a/b]]` without quotes is read
    for rel, of_note in gathered.types.items():
        path = rel[:-3].casefold()
        for target in {path, path.rpartition("/")[2]}:
            types.setdefault(target, set()).update(of_note)
    type_names = gathered.keys["type"].values() if types else {}
    keys = sorted(gathered.keys.items(), key=lambda item: (-item[1].notes, item[0]))
    entries = [_entry(name, key, notes, _reached(key, types, type_names) if gathered.links_reach else Counter())
               for name, key in keys[:_KEYS]]
    counts = {"notes": gathered.notes, "with_properties": gathered.with_properties, "unreadable": gathered.unreadable}

    def showing(values: list[int]) -> dict[str, Any]:
        """The first keys, one for each of `values`: how many each shows."""
        cut: list[str] = []
        shown = [_narrowed(entry, most, cut) for entry, most in zip(entries, values)]
        return {**counts, "keys": shown, "more_keys": len(keys) - len(shown), **({"cut": len(cut)} if cut else {})}

    def fits(told: Mapping[str, Any]) -> bool:
        return len(json.dumps(told, ensure_ascii=False)) <= _SIZE

    told: dict[str, Any] = {**counts, "keys": entries, "more_keys": len(keys) - len(entries)}
    if not fits(told) and not fits(told := showing([_VALUES] * len(entries))):
        values = [1] * len(entries)
        if not fits(showing(values)):
            values = [0] * len(entries)
        while not fits(told := showing(values)):
            values.pop()
        for at, entry in enumerate(entries[:len(values)]):
            has = min(_VALUES, max(len(entry.get(field, ())) for field in ("values", "to")))
            while values[at] < has and fits(more := showing([*values[:at], values[at] + 1, *values[at + 1:]])):
                values[at], told = values[at] + 1, more
    return told


# What the hint of a search names: a key this many notes carry, a text of at most so many values.
_HINT_NOTES, _HINT_VALUES, _HINT_KEYS, _HINT_SIZE = 3, 12, 6, 600
# A key that can be written in a criterion and in an `order` as it is.
_WRITABLE = re.compile(r"\w[\w .-]*")


class Tally:
    """What the notes say, for every folder, kept up to date a note at a time:
    a search and a listing carry what is made of it, and gathering 5,451 notes
    anew is 0.3 s. shortcut: 6 MB for them beside `_MEMO`; reopen at a server of 100k notes."""

    def __init__(self) -> None:
        self._seen: dict[str, float] = {}  # the last whole walk, to know at once that nothing moved
        self._times: dict[str, float] = {}  # by note
        self._unsettled: set[str] = set()  # notes too young to be known by their time
        self._closed: set[str] = set()  # notes that could not be opened: their permission may come back and move no time
        self._notes: dict[str, _Note] = {}
        self._folders: dict[str, _Gathered] = {}

    def changed(self, seen: Mapping[str, float], folder: str = "") -> set[str]:
        """The notes to read before this is of the walk `seen`, path -> mtime, of the root or of one folder; those that
        could not be opened apart."""
        inside = folder and folder + "/"
        young = {rel for rel in self._unsettled if rel.startswith(inside)}
        if not folder and seen == self._seen:
            return young
        return young | {rel for rel, mtime in seen.items() if self._times.get(rel) != mtime and rel.lower().endswith(".md")} \
            | {rel for rel in self._times if rel not in seen and rel.startswith(inside)}

    def update(self, seen: dict[str, float], where: Callable[[str], Walked | None], folder: str = "") -> None:
        """Brings this to the walk `seen`; `where` gives a note's place and stat, None when it has none now."""
        inside = folder and folder + "/"
        moved = self.changed(seen, folder)
        for rel in moved | {rel for rel in self._closed if rel.startswith(inside)}:
            if (old := self._notes.pop(rel, None)) is not None:
                self._count(rel, old, -1)
            self._times.pop(rel, None)
            self._unsettled.discard(rel)
            self._closed.discard(rel)
            if rel not in seen:
                continue
            self._times[rel] = seen[rel]
            if (at := where(rel)) is None:
                self._closed.add(rel)
                continue
            for _, note in _notes([at]):
                self._notes[rel] = note
                self._count(rel, note, 1)
                if _MEMO.get(os.fspath(at[1])) is not note:
                    (self._unsettled if note.mtime_ns else self._closed).add(rel)
        if not folder:
            self._seen = seen
        elif moved:
            self._seen = {}  # a time may have gone back to what the last whole walk saw

    def _count(self, rel: str, note: _Note, by: int) -> None:
        said = list(_each_key(note))
        for folder in accumulate(rel.split("/")[:-1], "{}/{}".format, initial=""):
            folder = folder.lstrip("/")
            self._folders.setdefault(folder, _Gathered(links_reach=not folder)).count(rel, note, said, by)

    def vocabulary(self, folder: str) -> dict[str, Any]:
        """As `vocabulary` tells it of the notes under `folder`; {} when none has a property."""
        gathered = self._folders.get(folder)
        if gathered is None or not gathered.with_properties:
            return {}
        if gathered.told is None:
            gathered.told = _vocabulary(gathered, self._notes)
        return copy.deepcopy(gathered.told)

    def hint(self, folder: str) -> list[str]:
        """The keys worth asking by under `folder`, each with its kind and how many notes carry it and no value; then the
        calls that ask, and where the other keys are. [] when no key is worth it."""
        folder = folder.strip("/").lower()  # as `in_folder` has it, which is what narrows a search
        named = [name for name in self._folders if name.lower() == folder] if folder else [""]
        if len(named) != 1:  # none, or two that differ in case, which a search takes together
            return []
        gathered = self._folders[named[0]]
        # and a folder's own note, `Rossi.md` beside `Rossi/`, is in it
        beside = [(rel, note) for rel, note in self._notes.items() if rel.lower() == folder + ".md"] if folder else []
        for rel, note in beside:
            gathered.count(rel, note, _each_key(note), 1)
        if gathered.hint is None:
            gathered.hint = _hint(gathered.keys, named[0])
        hint = gathered.hint
        for rel, note in beside:
            gathered.count(rel, note, _each_key(note), -1)
        return list(hint)


def _most(kinds: Counter[str]) -> str:
    """The kind over half of a key's values are, of those that are more than a text; "" for none."""
    return next((kind for kind in ("date", "number", "link") if kinds[kind] * 2 > kinds.total()), "")


def _hint(keys: Mapping[str, _Key], folder: str) -> list[str]:
    named = []
    for name, key in sorted(keys.items(), key=lambda item: (-item[1].notes, item[0])):
        if key.notes < _HINT_NOTES:
            break
        kind = _kind(key.kinds)
        if kind == "mixed" and not _most(key.kinds):
            kind = "text"
        values: set[str] = set()
        for text in key.spelled if kind == "text" else ():
            values.add(text.casefold())
            if len(values) > _HINT_VALUES:  # a `title`: no need to go through all of them
                break
        if kind == "text" and not 0 < len(values) <= _HINT_VALUES:
            continue
        said = {"text": f"text, {len(values)} value{'s' * (len(values) > 1)}",
                "mixed": ", ".join(f"{part} {count:,}" for part, count in _commonest(key.kinds))}.get(kind, kind)
        short = name if len(name) <= _LONG else name[:_LONG - 1] + "…"
        named.append((name, key, f"{short} ({said}): {key.notes:,} notes"))
    for most in range(min(_HINT_KEYS, len(named)), 0, -1):
        lines = [line for _, _, line in named[:most]] + [_calls(named[:most], len(keys) > most, folder)]
        if len(json.dumps(lines, ensure_ascii=False)) <= _HINT_SIZE:
            return lines
    return []


def _calls(named: list[tuple[str, _Key, str]], more_keys: bool, folder: str) -> str:
    """How to ask, by a key of these that is a date or a number when there is one."""
    ask, order = '"key: value"', ""
    for name, key, _ in named:
        by_date = _most(key.kinds) == "date"
        if (by_date or _most(key.kinds) == "number") and len(name) <= _LONG and _WRITABLE.fullmatch(name):
            ask += f', "{name} >= {"2026-12-23" if by_date else 10}"'
            order = f'; in order: silica_files(prop=[...], order="{name}")'
            break
    inside = f"folder={json.dumps(folder, ensure_ascii=False)}" if folder else ""
    more = f"; more keys in silica_files({inside})" if more_keys else ""  # and not how many: a listing cuts them too
    return f"narrow with prop=[{ask}]{order}{more}"
