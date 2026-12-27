# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""A pattern scanned over a whole note must not start again inside a run it has
already read to its end: a pasted block of data then costs the square of its
length, under the lock every search waits for. Each pattern anchored for that
is held to the matches of the plain one it replaced."""
import random
import re
import time

from silica_core.kernel.link import ast
from silica_core.kernel.recall import lexical

LONG = 64_000


def seconds(call, text):
    start = time.monotonic()
    call(text)
    return time.monotonic() - start


def spans(pattern, text):
    return [(m.span(), m.groups()) for m in pattern.finditer(text)]


def random_texts(pieces, count=20_000, longest=14):
    rng = random.Random(20261228)
    return ["".join(rng.choices(pieces, k=rng.randint(0, longest))) for _ in range(count)]


def test_one_soft_break_in_a_note_does_not_make_its_long_word_slow():
    # The break is needed: without one in the text the pattern is not run at all.
    assert seconds(lexical._tokens, "us\ufffeing " + "a" * LONG) < 1
    assert seconds(lambda text: spans(lexical._SOFT_BREAK, text), "a" * LONG) < 1


# U+0301 is a combining mark: no letter to the pattern, so it ends a word.
SOFT_BREAK_PIECES = ["\ufffe", "\ufffe", "\ufffe", "a", "b", "Z", "é", "漢", "ß", "1", "٣", "²", "_", "\u0301", " ", "\n", "-", "."]


def test_the_anchored_soft_break_finds_what_the_plain_one_found():
    plain = re.compile(r"([^\W_]+)\ufffe([^\W_]+)")
    by_hand = ["ab\ufffecd", "_ab\ufffecd", "1ab\ufffecd", "\u0301ab\ufffecd", "\ufffeab\ufffecd", "a\ufffeb\ufffec",
               "a\ufffeb\ufffec\ufffed", "a\ufffe\ufffeb", "\ufffe", "a\ufffe", "a_\ufffeb", "a\ufffe_b", "é\ufffe漢"]
    texts = by_hand + random_texts(SOFT_BREAK_PIECES)
    assert sum(bool(plain.search(text)) for text in texts) > 3_000, "too few of the strings hold a break to compare"
    for text in texts:
        assert spans(lexical._SOFT_BREAK, text) == spans(plain, text), ascii(text)


def test_a_long_run_of_digits_that_are_not_ascii_is_cut_in_no_time():
    assert seconds(lexical._tokens, "٣" * LONG) < 1


ATOM_PIECES = ["٣", "٣", "٣", "٣٣", "٣٣٣٣-٣٣-٣٣", "٣٣:٣٣", "2026-09-08", "T14:30", ":٣٣", "1", "2", "-", ".", ".٣", ":", " ", "v1.2",
               "v٣.٣", "ms", "GB", "a", "é", "_", "/", "ab/cd/ef", "ab/cd.md"]


def test_the_anchored_quantity_finds_what_the_plain_one_found():
    anchor = r"(?:(?<!\d)|(?<=[A-Za-z0-9._/-]\d)|(?<=[-:]\d\d))"
    assert lexical._ATOM.pattern.count(anchor) == 1
    plain = re.compile(lexical._ATOM.pattern.replace(anchor, ""), lexical._ATOM.flags)
    by_hand = ["٣ms", "a٣٣ms", "12٣٣ms", "٣٣٣٣-٣٣-٣٣٣٣ms", "2026-09-08T14:٣٣٣٣ms", "٣٣2026-09-08", "٣٣.٣٣ms", "٣٣.٣٣٣ ms"]
    texts = by_hand + random_texts(ATOM_PIECES)
    assert sum(bool(re.search(r"\d٣[A-Za-z]", text)) for text in texts) > 3_000, "too few of the strings reach the anchor"
    for text in texts:
        assert spans(lexical._ATOM, text) == spans(plain, text), ascii(text)


def test_a_long_run_of_open_brackets_is_read_for_links_in_little_time():
    assert seconds(ast.extract_links, "[" * LONG) < 10  # 1 s here, all of it the CommonMark parser's


def test_the_anchored_wikilink_finds_what_the_plain_one_found():
    plain = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")
    texts = ["[[a]]", "[[[a]]", "[[[[a|b]]]]", "[[]]", "[[[]]", "[[a]][[b]]", "[[a [[b]]"]
    texts += random_texts(["[", "[[", "[[", "]", "]]", "]]", "|", "a", "b", " ", "#", "!", "\n"])
    assert sum(bool(plain.search(text)) for text in texts) > 3_000, "too few of the strings hold a link to compare"
    for text in texts:
        assert spans(ast._WIKILINK_WHOLE_RE, text) == spans(plain, text), ascii(text)
