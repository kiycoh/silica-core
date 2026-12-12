# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""Which YAML reader opens a note's properties, and that the choice does not
move the line between a note whose properties parse and one left alone."""
from __future__ import annotations

import pytest
import yaml

from silica_core.kernel.write import frontmatter


@pytest.mark.skipif(not yaml.__with_libyaml__, reason="this PyYAML was built without libyaml")
def test_properties_are_read_by_libyaml(monkeypatch):
    # The index, the calendar and the link graph each parse every note's block:
    # with libyaml a 2,357-note vault opens its calendar in 15 s, not 21, in a
    # process that has read nothing yet (2026-12-12).
    def refuse(*_a, **_k):
        raise AssertionError("read by the Python loader")
    monkeypatch.setattr(yaml.SafeLoader, "__init__", refuse)
    note = "---\ntitle: Perché\ntags: [a, b]\naliases: [c]\ndocuments: [d.py]\n---\nbody\n"
    assert frontmatter.split(note) == (
        {"title": "Perché", "tags": ["a", "b"], "aliases": ["c"], "documents": ["d.py"]},
        "title: Perché\ntags: [a, b]\naliases: [c]\ndocuments: [d.py]", "body\n")
    assert frontmatter.aliases_of(note) == ["c"] and frontmatter.documents_in(note) == ["d.py"]


@pytest.mark.parametrize("raw", ["tags:\n- Lezi\tne 10", "a: 1\n﻿b: 2", "a: [1", "\tb: 1", "tags: [a, b-c:]"])
def test_a_block_the_two_readers_disagree_on_keeps_the_answer_it_had(raw):
    # libyaml takes a tab the Python reader refuses, and a note whose block does
    # not parse is left alone by every writer: the faster reader must not decide
    # that such a note may now be written.
    try:
        want = yaml.safe_load(raw)
    except yaml.YAMLError:
        want = None
    assert frontmatter.split(f"---\n{raw}\n---\nbody\n")[0] == want
