# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""The languages with no walker of their own (codeast.definitions): each
definition is a unit with its qualified name and its exact lines."""
from __future__ import annotations

import pytest

from silica_core.kernel.code.codeast.base import is_source
from silica_core.kernel.code.codeunits import outline, units

CASES = {
    "a.go": ("package a\n\ntype Router struct {\n\tn int\n}\n\ntype Handler interface {\n\tServe()\n}\n\n"
             "func (r *Router) Get(p string) int {\n\treturn r.n\n}\n\nfunc New() *Router { return nil }\n",
             [("Router", 3, 5), ("Handler", 7, 9), ("Router.Get", 11, 13), ("New", 15, 15)]),
    "a.rs": ("struct A {\n    n: i32,\n}\n\nimpl A {\n    fn go(&self) -> i32 {\n        self.n\n    }\n}\n\n"
             "impl std::fmt::Display for A {\n    fn fmt(&self) {}\n}\n\ntrait T {\n    fn f();\n}\n",
             [("A", 1, 3), ("A", 5, 9), ("A.go", 6, 8), ("A", 11, 13), ("A.fmt", 12, 12), ("T", 15, 17), ("T.f", 16, 16)]),
    "a.rb": ("module M\n  class A\n    def go(x)\n      x\n    end\n\n    def self.make\n    end\n  end\nend\n",
             [("M", 1, 10), ("M.A", 2, 9), ("M.A.go", 3, 5), ("M.A.make", 7, 8)]),
    "a.php": ("<?php\nnamespace App;\n\nclass A\n{\n    public function go()\n    {\n    }\n}\n\nfunction free()\n{\n}\n",
              [("A", 4, 9), ("A.go", 6, 8), ("free", 11, 13)]),
    "a.kt": ("package a.b\n\nclass A {\n    fun go() {\n    }\n}\n\nobject O {\n    fun z() = 1\n}\n\nfun free() {\n}\n",
             [("A", 3, 6), ("A.go", 4, 5), ("O", 8, 10), ("O.z", 9, 9), ("free", 12, 13)]),
    "a.swift": ("struct S {\n    init(n: Int) {\n    }\n    func go() {\n    }\n}\n\nextension S {\n    func z() {}\n}\n",
                [("S", 1, 6), ("S.init", 2, 3), ("S.go", 4, 5), ("S", 8, 10), ("S.z", 9, 9)]),
    "a.scala": ("object O {\n  def f: Int = {\n    2\n  }\n}\n\ntrait T {\n  def g: Int\n}\n",
                [("O", 1, 5), ("O.f", 2, 4), ("T", 7, 9), ("T.g", 8, 8)]),
    "a.sh": ("foo() {\n  echo 1\n}\nfunction bar {\n  echo 2\n}\n", [("foo", 1, 3), ("bar", 4, 6)]),
    "a.lua": ("local function f()\nend\n\nfunction M.go()\nend\n\nfunction M:me()\nend\n\nM.z = function()\nend\n",
              [("f", 1, 2), ("M.go", 4, 5), ("M.me", 7, 8), ("M.z", 10, 11)]),
    "a.cs": ("namespace N\n{\n    public class A\n    {\n        public A() { }\n        public int P { get; set; }\n"
             "        public void Go()\n        {\n        }\n    }\n    interface I { }\n}\n",
             [("A", 3, 10), ("A.A", 5, 5), ("A.P", 6, 6), ("A.Go", 7, 9), ("I", 11, 11)]),
    "a.ex": ("defmodule A.B do\n  def go(x), do: x\n\n  defp hidden(y) when y > 0 do\n    y\n  end\n\n  defmacro m, do: 1\nend\n",
             [("A.B", 1, 9), ("A.B.go", 2, 2), ("A.B.hidden", 4, 6), ("A.B.m", 8, 8)]),
    "a.hs": ("module A where\n\ndata T = T Int\n\nclass C a where\n  f :: a -> Int\n\ngo :: Int -> Int\ngo 0 = 1\ngo x = x\n",
             [("T", 3, 3), ("C", 5, 6), ("go", 8, 10)]),
    "a.zig": ("const std = @import(\"std\");\n\npub fn go(n: u8) void {\n    _ = n;\n}\n\npub const S = struct {\n    n: u8,\n"
              "    pub fn z() void {}\n};\n",
              [("go", 3, 5), ("S", 7, 10), ("S.z", 9, 9)]),
    "list.zig": ("pub fn List(comptime T: type) type {\n    return struct {\n        pub fn append(x: T) void {\n            _ = x;\n"
                 "        }\n    };\n}\n", [("List", 1, 7), ("List.append", 3, 5)]),
}


@pytest.mark.parametrize("name", CASES)
def test_a_definition_is_named_and_its_lines_are_exact(name):
    source, expected = CASES[name]
    assert [(h["title"], h["line"], h["end_line"]) for h in outline(name, source)] == expected
    named = {title for _off, _part, title in units(name, source)}
    assert {title for title, first, last in expected if last > first} <= named


def test_what_a_unit_holds_adds_up_to_the_file():
    for name, (source, _expected) in CASES.items():
        got = units(name, source)
        assert all(source.startswith(part, off) for off, part, _title in got), name
        assert "".join(source.split()) == "".join("".join(part.split()) for _off, part, _title in got), name


def test_source_with_no_parser_here_is_read_in_windows():
    assert is_source("a.dart") and is_source("a.sql")
    assert [title for _off, _part, title in units("a.dart", "void f() {}\n" * 200)] == [""] * 3
    assert outline("a.dart", "void f() {}\n") == []


def test_source_a_parser_cannot_read_falls_back_to_windows(monkeypatch):
    import tree_sitter_language_pack

    def no_grammar(_language):
        raise RuntimeError("no network, no grammar")
    monkeypatch.setattr("silica_core.kernel.code.codeast.definitions._UNAVAILABLE", set())
    monkeypatch.setattr(tree_sitter_language_pack, "get_parser", no_grammar)
    assert [title for _off, _part, title in units("a.go", CASES["a.go"][0])] == [""]


def test_a_parser_that_cannot_be_had_is_asked_for_once(monkeypatch):
    """Behind a proxy that never answers each try is a minute, and it was one a file."""
    import tree_sitter_language_pack

    from silica_core.kernel.code.codeast import definitions
    asked: list[str] = []

    def no_grammar(language):
        asked.append(language)
        raise RuntimeError("timed out")
    monkeypatch.setattr(definitions, "_UNAVAILABLE", set())
    monkeypatch.setattr(tree_sitter_language_pack, "get_parser", no_grammar)
    for _ in range(3):
        assert outline("a.go", CASES["a.go"][0]) == []
    assert asked == ["go"]


def test_a_mind_map_is_no_source():
    assert not is_source("ideas.mm")
