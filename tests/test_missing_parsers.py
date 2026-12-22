# SPDX-License-Identifier: AGPL-3.0-only
"""An index built while the parsers could not be downloaded names no function,
and goes on so once they can: `doctor` says it (onboarding/checks.py)."""
import pytest

import silica_core.core as core
from silica_core.config import CONFIG
from silica_core.kernel.code import codeunits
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
    codeunits.has_parser.cache_clear()
    core._section_cache.clear()


def build_with_no_parser(monkeypatch):
    pack = pytest.importorskip("tree_sitter_language_pack")
    with monkeypatch.context() as offline:
        offline.setattr(pack, "get_parser", lambda _name: 1 / 0)
        core.build_index()
    forget()


def test_an_index_built_without_parsers_is_told_until_it_is_rebuilt(root, monkeypatch):
    for name in ("a.go", "b.go", "gone.go"):
        (root / name).write_text(GO, encoding="utf-8")
    (root / "b.py").write_text("def retry(x):\n    y = x\n    return y\n", encoding="utf-8")
    (root / "empty.rb").write_text("", encoding="utf-8")  # nothing in it to name
    build_with_no_parser(monkeypatch)
    said = check_parsers(CONFIG)
    assert said.status == "warn" and "go (3 files), python (1 file)" in said.detail and "ruby" not in said.detail and "--rebuild" in said.hint
    (root / "a.go").write_text(GO + "\nfunc Again() {}\n", encoding="utf-8")
    (root / "gone.go").unlink()
    core.build_index()
    said = check_parsers(CONFIG)
    assert said.status == "warn" and "go (1 file), python (1 file)" in said.detail, "the file edited since has its names"
    core.build_index(rebuild=True)
    assert check_parsers(CONFIG).status == "ok"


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
