# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""Suite-wide isolation: no test touches the developer's ~/.silica, real
vault, or the tool registry another test sees."""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

# Before anything imports silica_core: config reads SILICA_HOME/.env as it is imported,
# and a developer's SILICA_STT_PROVIDER reached the suite and failed a test
# (2026-12-12). Subprocesses inherit this too.
_SUITE_HOME = tempfile.mkdtemp(prefix="silica-core-suite-home-")
os.environ["SILICA_HOME"] = _SUITE_HOME
atexit.register(shutil.rmtree, _SUITE_HOME, ignore_errors=True)

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _restore_tools_registry() -> None:
    """Snapshot the global TOOLS dict around each test: a fake registered by
    a test is dropped afterwards, a real `silica.*` tool that registered
    lazily during the test stays (the import is cached for the session)."""
    from silica_core.tools import TOOLS
    snapshot = dict(TOOLS)
    yield
    TOOLS.update(snapshot)
    for name in set(TOOLS) - set(snapshot):
        if not getattr(TOOLS[name].fn, "__module__", "").startswith("silica_core"):
            del TOOLS[name]


@pytest.fixture(autouse=True)
def _isolate_silica_home(tmp_path_factory, monkeypatch: pytest.MonkeyPatch):
    """Every ~/.silica default (index dirs, tmp) lands under a per-test dir."""
    import silica_core.kernel.recall.paths as paths_mod
    monkeypatch.setattr(paths_mod, "_SILICA_HOME", tmp_path_factory.mktemp("silica-home"))


@pytest.fixture(autouse=True)
def _reset_retrieval_mode() -> None:
    from silica_core import embeddings
    embeddings.set_retrieval("lexical")  # no warm-up state leaks between tests


@pytest.fixture(autouse=True)
def _no_word_table_is_downloaded(monkeypatch: pytest.MonkeyPatch) -> None:
    from silica_core import codewords
    monkeypatch.setattr(codewords, "_table", lambda: "not downloaded in tests")


@pytest.fixture(autouse=True)
def _reset_manifest_cache() -> None:
    import silica_core.kernel.vault_manifest as manifest_mod
    manifest_mod.reset_manifest_cache()


@pytest.fixture(autouse=True)
def _clear_store_singletons() -> None:
    """Index stores are path-keyed singletons; a test that changes the vault
    must not see the previous test's store."""
    import silica_core.kernel.recall.lexical as lex
    lex._STORE_CACHE.clear()
    yield
    lex._STORE_CACHE.clear()


@pytest.fixture(autouse=True)
def _isolate_vault_path(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CONFIG.vault_path points at a per-test dir by default; `tmp_vault` and
    in-test monkeypatches still win. Not created: tests assert on tmp_path."""
    import silica_core.config as config_mod
    monkeypatch.setattr(config_mod.CONFIG, "vault_path", str(tmp_path / "isolated_vault"))
    monkeypatch.setattr(config_mod.CONFIG, "embedding_base_url", "")  # the extension is off unless a test turns it on
    monkeypatch.setattr(config_mod.CONFIG, "rerank_base_url", "")  # so is the rerank pass, whatever ~/.silica/.env names
    import silica_core.rerank as rerank_mod
    monkeypatch.setattr(rerank_mod, "_off", "")  # one test's timed-out reranker must not turn off the next one's


@pytest.fixture(scope="session")
def synthetic_vault() -> Path:
    from tests.fixtures.vault_factory import _resolve_root, build_synthetic_vault
    return build_synthetic_vault(_resolve_root())


@pytest.fixture
def tmp_vault(tmp_path, monkeypatch):
    """A temporary filesystem vault: .note(rel, content) -> abs path,
    .read(path), .write(path, content)."""
    import silica_core.config
    import silica_core.driver

    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    monkeypatch.setattr(silica_core.config.CONFIG, "vault_path", str(vault_dir))
    silica_core.driver._driver = None

    class _VaultHelper:
        root = vault_dir

        def note(self, rel: str, content: str = "") -> str:
            p = vault_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            return str(p)

        def read(self, path: str) -> str:
            return Path(path).read_text(encoding="utf-8")

        def write(self, path: str, content: str) -> None:
            Path(path).write_text(content, encoding="utf-8")

    yield _VaultHelper()
    silica_core.driver._driver = None


# The two roots of the scoped-reply tests: `full` holds a/ and b/, `alone` only
# what an allow-list of ["a"] admits. A scoped reply over `full` must equal the
# plain reply over `alone` (spec decision 3), so every test compares the two.
SOURCED = '---\nsource_file: "b/orig.pdf"\nsource_sha256: ' + "ab" * 32 + "\n---\n"
FILES = {
    "a/one.md": "memtable compaction leveled",
    "a/two.md": "memtable flush",
    "b/three.md": "compaction rossi tiered",
    "b/four.md": "rossetti appeal " + "filler " * 20,
    "a/long.md": "# Long A\n\n## Write path\n\nWrites land in a memtable before any flush.\n\n"
                 "## Compaction\n\nLeveled compaction merges sorted runs; tiered compaction "
                 "trades read amplification for write amplification.\n\n## Flush\n\nA tiered flush "
                 "writes the memtable out as one sorted run.\n",
    "b/long.md": "# Long B\n\n## Rossi\n\nThe rossi file holds the compaction schedule.\n\n"
                 "## Tiering\n\nTiered flush and tiered compaction, again and again.\n",
    # Two parts of one source outside `a/`: their `documents` row and their
    # hits must not name it, stat it or hash it.
    "a/conv.md": SOURCED + "# Part one\n\ncompaction notes from the scanned report\n",
    "a/conv2.md": SOURCED + "# Part two\n\nmore compaction notes, memtable sizing\n",
}
BINARY = {"a/scan.pdf": b"%PDF-1.4\0binary", "a/memo.docx": b"PK\0junk", "b/orig.pdf": b"%PDF-1.4\0other",
          "b/memo.docx": b"PK\0other"}


class TwoRoots:
    def __init__(self, full, alone, monkeypatch):
        import silica_core.core as core
        from silica_core.config import CONFIG

        self.full, self.alone, self.core, self._config, self._mp = full, alone, core, CONFIG, monkeypatch

    def at(self, root) -> None:
        self._mp.setattr(self._config, "vault_path", str(root))

    def add(self, rel: str, data: str | bytes) -> None:
        """A file in `full`, and in `alone` when it sits under a/."""
        for root in (self.full, self.alone) if rel.startswith("a/") else (self.full,):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))

    def search_full(self, q, **kw) -> dict:
        self.at(self.full)
        return self.core._run_search(q, **kw)

    def search_alone(self, q, **kw) -> dict:
        self.at(self.alone)
        return self.core._run_search(q, **kw)

    def read_full(self, path, **kw) -> dict:
        self.at(self.full)
        return self.core._run_read(path, **kw)

    def read_alone(self, path, **kw) -> dict:
        self.at(self.alone)
        return self.core._run_read(path, **kw)

    def files_full(self, **kw) -> dict:
        self.at(self.full)
        return self.core._run_files(**kw)

    def files_alone(self, **kw) -> dict:
        self.at(self.alone)
        return self.core._run_files(**kw)

    def walk_full(self, **kw) -> list:
        self.at(self.full)
        return list(self.core.walk(**kw))

    def walk_alone(self, **kw) -> list:
        self.at(self.alone)
        return list(self.core.walk(**kw))

    def unreadable_full(self, **kw) -> dict:
        self.at(self.full)
        return self.core.unreadable(**kw)

    def unreadable_alone(self, **kw) -> dict:
        self.at(self.alone)
        return self.core.unreadable(**kw)

    def version_of_full(self, path, **kw):
        self.at(self.full)
        return self.core.version_of(path, **kw)

    def version_of_alone(self, path, **kw):
        self.at(self.alone)
        return self.core.version_of(path, **kw)


@pytest.fixture
def two_roots(tmp_path, monkeypatch):
    import silica_core.core as core
    from silica_core.kernel.recall import paths

    full, alone = tmp_path / "full", tmp_path / "alone"
    for root, keep in ((full, lambda p: True), (alone, lambda p: p.startswith("a/"))):
        for rel, text in FILES.items():
            if keep(rel):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text, encoding="utf-8")
        for rel, data in BINARY.items():
            if keep(rel):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_bytes(data)
    core._section_cache.clear()
    # Each root its own index through the per-vault digest: one shared dir
    # would let each build prune the other's entries.
    assert paths.index_dir_for(str(full)) != paths.index_dir_for(str(alone))
    return TwoRoots(full, alone, monkeypatch)
