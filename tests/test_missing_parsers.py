# SPDX-License-Identifier: AGPL-3.0-only
"""An index built while the parsers could not be downloaded names no function,
and goes on so once they can: `doctor` says it (onboarding/checks.py)."""
import pytest

import silica_core.core as core
from silica_core.config import CONFIG
from silica_core.kernel.code.codeast import definitions
from silica_core.kernel.recall import paths
from silica_core.onboarding.checks import check_parsers


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / "a.go").write_text("package a\n\nfunc Retry(x int) int {\n\treturn x\n}\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("def retry(x):\n    y = x\n    return y\n", encoding="utf-8")
    (tmp_path / "flat.rb").write_text("puts 1\nputs 2\n", encoding="utf-8")  # no function to name
    monkeypatch.setattr(CONFIG, "vault_path", str(tmp_path))
    monkeypatch.setattr(CONFIG, "index_code", True)
    monkeypatch.setattr(paths, "index_dir_for", lambda vault, _d=tmp_path / ".idx": _d)
    monkeypatch.setattr(definitions, "_UNAVAILABLE", set())
    core._section_cache.clear()


def test_an_index_built_without_parsers_is_told_until_it_is_rebuilt(root, monkeypatch):
    pack = pytest.importorskip("tree_sitter_language_pack")
    with monkeypatch.context() as offline:
        offline.setattr(pack, "get_parser", lambda _name: 1 / 0)
        offline.setattr(pack, "downloaded_languages", lambda: [])
        core.build_index()
        said = check_parsers(CONFIG)
        assert said.status == "warn" and "go, python" in said.detail and "--rebuild" in said.hint
    definitions._UNAVAILABLE.clear()
    core._section_cache.clear()
    core.build_index()
    said = check_parsers(CONFIG)
    assert said.status == "warn" and "go, python" in said.detail and "ruby" not in said.detail
    core.build_index(rebuild=True)
    assert check_parsers(CONFIG).status == "ok"


def test_a_folder_of_documents_needs_no_parser(root, monkeypatch):
    monkeypatch.setattr(CONFIG, "index_code", False)
    core.build_index()
    assert check_parsers(CONFIG).status == "ok"
