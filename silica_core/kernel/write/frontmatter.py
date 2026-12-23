# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

import re
import yaml

FM_RE = re.compile(r'^---\s*\n(.*?)\n---\s*\n', re.DOTALL)

# libyaml's reader, 6 times faster and the same value on 7,372 distinct blocks
# of real vaults (2026-12-12). A PyYAML built without it has the Python one alone.
_FAST_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


# Levels of brackets, dashes and indents a block may nest, and the characters its
# aliases may write out beyond its own. libyaml calls itself at each level: 40,000
# of them stop the process, where no `except` helps, and ten aliases of ten
# aliases, ten times over, are 200 characters that fill the memory (2026-12-23).
_DEEPEST, _WRITTEN_OUT = 200, 1_000_000


def _refuse_unbounded(raw, loader):
    """Raise YAMLError for a block over those limits. Its events are read, which
    calls nothing twice, only when it has the marks to be one."""
    aliased = "&" in raw and "*" in raw
    if not aliased and sum(map(raw.count, "[{-?")) <= 60 and " " * 60 not in raw:
        return  # each mark opens two levels at most, `[a: [b: 1]]`, and an indent one a space
    size_of = {}  # anchor -> what it writes out
    open_nodes = [[None, 0]]
    for event in yaml.parse(raw, Loader=loader):
        if isinstance(event, yaml.CollectionStartEvent):
            open_nodes.append([event.anchor, 1])
            if len(open_nodes) > _DEEPEST:
                raise yaml.YAMLError(f"nested over {_DEEPEST} levels")
            continue
        if isinstance(event, yaml.CollectionEndEvent):
            anchor, size = open_nodes.pop()
        elif isinstance(event, yaml.ScalarEvent):
            anchor, size = event.anchor, len(event.value) + 1
        elif isinstance(event, yaml.AliasEvent):
            anchor, size = None, size_of.get(event.anchor, 1)  # 1 for one inside its own anchor, which Python writes `[...]`
        else:
            continue
        if anchor:
            size_of[anchor] = size
        open_nodes[-1][1] += size
        if open_nodes[-1][1] > len(raw) + _WRITTEN_OUT:
            raise yaml.YAMLError("its aliases write out too much")


def _load(raw):
    # libyaml takes a tab the Python reader refuses, and whether a block parses
    # decides whether a writer may touch the note: those, and a byte order mark,
    # stay with the reader that has always decided it.
    if "\t" not in raw and "\ufeff" not in raw:
        try:
            _refuse_unbounded(raw, _FAST_LOADER)
            return yaml.load(raw, Loader=_FAST_LOADER)
        except yaml.YAMLError:
            pass  # `[a, b:]` is refused by libyaml alone: the note keeps the properties it had
    _refuse_unbounded(raw, yaml.SafeLoader)
    return yaml.safe_load(raw)

def split(content):
    """Return (data_dict_or_None, raw_fm_or_None, body).

    `data` is None whenever the block cannot be used as properties: a YAML
    error, or valid YAML that is not a mapping (a sequence, a bare scalar).
    Those are the same case for every caller — nothing here can round-trip them
    as a property dict — and `raw` stays non-None either way, so the standard
    `if data is None and raw is not None: leave the note alone` guard covers
    both. Returning the sequence instead crashed the first `data.get()`
    downstream; two call sites had grown their own `isinstance(data, dict)`
    check, which is the invariant belonging here.

    An EMPTY block is a mapping with no keys, not a failure: `{}`, not None.
    """
    m = FM_RE.match(content)
    if not m:
        return None, None, content
    raw = m.group(1)
    body = content[m.end():]
    try:
        data = _load(raw)
    except Exception:
        return None, raw, body
    if data is None:
        return {}, raw, body
    return (data if isinstance(data, dict) else None), raw, body

def aliases_of(content):
    """The frontmatter alias surfaces of a note, as a list of strings.

    Obsidian accepts `aliases:` (list or inline list), the singular `alias:`,
    and a CSV scalar; all three land here as a flat list.

    The `"alias" not in raw` guard is the point of the function: a note without
    the key never reaches the YAML parser, so harvesting the whole vault costs
    one head-of-file regex per note instead of one yaml.safe_load per note.
    Measured at ~12 us/note (2000-note synthetic vault, 5% declaring aliases),
    which is 0.5% of that vault's index build — cheap enough to sit in the scan.
    """
    m = FM_RE.match(content)
    if not m or "alias" not in m.group(1):
        return []
    try:
        data = _load(m.group(1)) or {}
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    raw = data.get('aliases') or data.get('alias')
    if not raw:
        return []
    if isinstance(raw, str):
        return [s.strip() for s in raw.split(',') if s.strip()]
    if not isinstance(raw, (list, tuple, set)):
        return []
    return [str(x).strip() for x in raw if str(x).strip()]

def documents_in(content):
    """The `documents:` paths of a note, as a flat list of strings.

    Same head-guard economics as aliases_of: a note without the key never
    reaches the YAML parser, so the backends can harvest the whole vault in
    their existing body pass. Only the SHAPE lives here — the semantic
    contract (repo-relative, validated at write, staleness vs code_ref) stays
    in kernel/code/codedocs.py, which the driver must not import: its module
    top pulls codeast, and with it tree-sitter.
    """
    m = FM_RE.match(content)
    if not m or "documents" not in m.group(1):
        return []
    try:
        data = _load(m.group(1)) or {}
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    raw = data.get("documents")
    if not raw:
        return []
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(x).strip() for x in raw if str(x).strip()]
