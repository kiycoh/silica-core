# SPDX-License-Identifier: AGPL-3.0-only
"""An index built while the parsers could not be downloaded names no function:
`doctor` says it (onboarding/checks.py), and the files are cut again once they can."""
import contextlib

import pytest

import silica_core.core as core
from silica_core.config import CONFIG
from silica_core.kernel.code.codeast import definitions
from silica_core.kernel.recall import paths
from silica_core.onboarding.checks import check_parsers

GO = "package a\n\nfunc Retry(x int) int {\n\treturn x\n}\n"


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(CONFIG, "index_code", True)
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    forget()
    yield tmp_path
    forget()


def forget():
    """What a new process does not know."""
    definitions._UNAVAILABLE.clear()
    core._section_cache.clear()


@contextlib.contextmanager
def offline(monkeypatch):
    """No parser on the disk and none to be had; gives the names asked for."""
    pack = pytest.importorskip("tree_sitter_language_pack")
    asked = []
    with monkeypatch.context() as patched:
        patched.setattr(pack, "get_parser", lambda name: asked.append(name) or 1 / 0)
        patched.setattr(pack, "downloaded_languages", lambda: [])
        yield asked


def build_with_no_parser(monkeypatch):
    with offline(monkeypatch):
        core.build_index()
    forget()


def named(query: str) -> list[str]:
    return [hit["section"] for hit in core.search(query)["hits"]]


def test_doctor_names_the_languages_whose_parser_was_not_had(root, monkeypatch):
    for name in ("a.go", "b.go", "gone.go"):
        (root / name).write_text(GO, encoding="utf-8")
    (root / "b.py").write_text("def retry(x):\n    y = x\n    return y\n", encoding="utf-8")
    (root / "empty.rb").write_text("", encoding="utf-8")  # nothing in it to name
    build_with_no_parser(monkeypatch)
    said = check_parsers(CONFIG)
    assert said.status == "warn" and "go (3 files), python (1 file)" in said.detail and "ruby" not in said.detail
    assert "`silica-core index`" in said.hint
    (root / "gone.go").unlink()
    with offline(monkeypatch):
        core.build_index()
        assert "go (2 files), python (1 file)" in check_parsers(CONFIG).detail


@pytest.mark.parametrize("same_process", [True, False])
def test_the_files_are_cut_again_at_the_next_search_once_the_parser_is_on_the_disk(root, monkeypatch, same_process):
    """A server that began with no network goes on to be the one that is asked."""
    (root / "a.go").write_text(GO, encoding="utf-8")
    (root / "flat.go").write_text("package flat\n", encoding="utf-8")  # nothing to name with a parser either
    with offline(monkeypatch) as asked:
        core.build_index()
        assert named("retry") == [""]
        asked.clear()
        assert named("retry") == [""] and asked == [], "a search does not wait for a network that may never answer"
    if not same_process:
        forget()
    assert named("retry") == ["Retry"]
    assert check_parsers(CONFIG).status == "ok"
    built = core._load_meta()["built_at"]
    assert named("retry") == ["Retry"] and core._load_meta()["built_at"] == built, "cut again once"


def test_an_index_asked_for_downloads_the_parsers_and_cuts_the_files_again(root, monkeypatch):
    pack = pytest.importorskip("tree_sitter_language_pack")
    (root / "a.go").write_text(GO, encoding="utf-8")
    build_with_no_parser(monkeypatch)
    here, real = set(), pack.get_parser
    monkeypatch.setattr(pack, "downloaded_languages", lambda: sorted(here))
    monkeypatch.setattr(pack, "get_parser", lambda name: here.add(name) or real(name))
    core.build_index(wait=False)
    assert not here and named("retry") == [""], "a search's own refresh asks nobody"
    core.build_index()
    assert here == {"go"} and named("retry") == ["Retry"]


def test_a_parser_on_the_disk_that_does_not_load_is_not_tried_at_every_search(root, monkeypatch):
    pack = pytest.importorskip("tree_sitter_language_pack")
    (root / "a.go").write_text(GO, encoding="utf-8")
    monkeypatch.setattr(pack, "get_parser", lambda _name: 1 / 0)
    monkeypatch.setattr(pack, "downloaded_languages", lambda: ["go"])
    core.build_index()
    built = core._load_meta()["built_at"]
    assert named("retry") == [""] and named("retry") == [""]
    assert core._load_meta()["built_at"] == built and check_parsers(CONFIG).status == "warn"


def test_code_with_nothing_to_name_is_no_warning(root):
    (root / "flat.rb").write_text("puts 1\n", encoding="utf-8")
    core.build_index()
    (root / "flat.rb").write_text("def late\n  1\nend\n", encoding="utf-8")
    assert check_parsers(CONFIG).status == "ok", "changed since the index: a refresh is enough"
    (root / "flat.rb").unlink()
    assert check_parsers(CONFIG).status == "ok"


def test_a_folder_of_documents_needs_no_parser(root, monkeypatch):
    (root / "a.go").write_text(GO, encoding="utf-8")
    monkeypatch.setattr(CONFIG, "index_code", False)
    core.build_index()
    assert check_parsers(CONFIG).status == "ok"
