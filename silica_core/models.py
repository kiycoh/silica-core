# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""`silica-core models install`: the embedder and the reranker on this machine's
GPU, behind one command that says what it downloads and asks.

llama.cpp runs them, each in a process of its own, one for the machine: loaded
inside this process they would be a copy of the weights for each open client,
fetched at somebody's first search without a question. The build and the weights
are pinned by checksum, because the rankings were measured on these weights and
the build runs with the user's rights.

Both or neither: the two together were shown to help and the reranker alone was
not (400 questions over 100,019 passages, 2026-12-13).

What was installed is recorded in `models.json` and not in `~/.silica/.env`:
silica-agent reads that file too, and its own models would change with it.

Never on the processor. On Linux x86-64 the card is the NVIDIA one; another runs
when the user names it with `--device`, and never by default: on a laptop
without a GPU llama.cpp lists the integrated one, alone. On an Apple Silicon Mac
it is Metal's, and that was never run on a real one (2026-12-13).
"""
from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, NamedTuple

import orjson

from silica_core.config import CONFIG
from silica_core.kernel.recall import paths as _paths
from silica_core.kernel.vault_manifest import searched_as_code


class Download(NamedTuple):
    what: str
    url: str
    sha256: str
    size: int


class Gpu(NamedTuple):
    name: str
    total_mib: int
    free_mib: int


class Model(NamedTuple):
    weights: Download
    port: int
    needs_mib: int  # of GPU memory
    flags: tuple[str, ...]
    path: str
    trial: tuple[dict, ...]  # the largest request a search or a build makes, then one of each size (_each_size)


# A bNNNN build: llama.cpp's stable releases carry no binaries (v1.1.1, 2026-12-04).
_RELEASE = "https://github.com/ggml-org/llama.cpp/releases/download/b13171/llama-b13171-bin-"
RUNTIMES = {
    ("linux", "x86_64"): Download(
        "llama.cpp b13171, official Vulkan build, MIT", _RELEASE + "ubuntu-vulkan-x64.tar.gz",
        "40233e459624654c2d05cc4e43df51c3072be4ac255e3d83e69380fe1a2708b0", 36_947_787),
    # Not the Intel Mac's: that build has no Metal, and the models would run on the processor.
    ("darwin", "arm64"): Download(
        "llama.cpp b13171, official macOS build, MIT", _RELEASE + "macos-arm64.tar.gz",
        "2aabc6be47f7287c30c734c6af2118a765b8e1db17bde84af3a34c134561d84b", 17_281_988)}
_PASSAGE = "A creditor may object to the plan within thirty days of its publication. "


def _each_size(most: int, own: int) -> list[str]:
    """Texts that make requests of 4, 5, 8, 9, 16, 17 ... `most` tokens, `own`
    of which the model adds itself; "a" is one token to both.

    The driver compiles a request's programs when it first sees one of its size,
    and the sizes part at the powers of two (measured 2026-12-13 on b13171 and
    driver 595.112, request by request up to 3,296 tokens). With the largest
    tried alone, the first question of 32 tokens took 15.7 s, past the 10 s a
    search waits."""
    edges = [edge + over for edge in (2 ** n for n in range(2, 13)) if edge <= most for over in (0, 1)]
    return [" ".join(["a"] * (tokens - own)) for tokens in edges if own < tokens <= most]


# The names `models.json` records them under.
MODELS = {
    "embed": Model(
        Download("EmbeddingGemma 2, Apache 2.0",
                 "https://huggingface.co/ggml-org/embeddinggemma-2-GGUF/resolve/"
                 "6ea3e3a309d12a4779cfda98b8c19800d2d5da71/embeddinggemma-2-Q8_0.gguf",
                 "2188ac1deca4b77dffefd603c2776a9d76d9d74ec01841392982ebb840b09135", 309_855_456),
        12411, 1100,
        # Four texts at once, 4,096 tokens each: a section of 6,000 characters of prose is under 2,000, and the few
        # past it are shortened (embeddings._post). 8,192, the model's own limit, held 1,801 MiB against 1,099 and
        # made a build no faster (2026-12-13).
        ("--embeddings", "-c", "16384", "-b", "4096", "-ub", "4096", "-np", "4"),
        "/embeddings", ({"input": [_PASSAGE * 80] * 16}, *({"input": [text]} for text in _each_size(4096, own=2)))),
    "rerank": Model(
        Download("bge-reranker-v2-m3, Apache 2.0",
                 "https://huggingface.co/gpustack/bge-reranker-v2-m3-GGUF/resolve/"
                 "3093af03b1a635e67b084b1d8c03c5f5e020fd05/bge-reranker-v2-m3-Q8_0.gguf",
                 "a43c7c9b11a4c1517e5bf95151960e1621d1b72f7a493364b01e386cf1aaa1d3", 635_676_416),
        # The server held 345 MiB on this build and 556 on a CUDA one (2026-12-13).
        12410, 600,
        # a question and its passage go in one pass, and the default 512 tokens refuse a long pair
        ("--reranking", "-b", "1024", "-ub", "1024"),
        "/rerank", ({"query": "when may a creditor object", "documents": [_PASSAGE * 11] * 20},
                    *({"query": "a", "documents": [text]} for text in _each_size(1024, own=4))))}
# What the embedder answers to in an index, and what its card wants in front of a section and of a question. The name
# the README gave it before this command did: vectors made with a server of the user's own stay good.
EMBEDDING_MODEL, DOC_PREFIX, QUERY_PREFIX = "embeddinggemma-2", "title: none | text: ", "task: search result | query: "
USE_POLICY = "https://ai.google.dev/gemma/prohibited_use_policy"

_LOAD_S = 60.0
# On a machine that never ran them the driver compiles its shaders at the first
# requests and keeps them on disk, in one cache with a display and another
# without: 13.5 s for the reranker, then 0.2 (2026-12-13).
_FIRST_ANSWER_S = 120.0
# After this long without a search the server gives the card back, the two
# 1,489 MiB to 395, and the next search takes 3.2 s instead of 0.2 (2026-12-13). 15 minutes: a
# pause inside a working session should not pay it.
_SLEEP_AFTER_S = 900
_RESPAWN_S = 60.0

_PROCESSES: dict[str, subprocess.Popen] = {}  # by model, those this process started
_SPAWNED: dict[str, float] = {}
_SPAWN = threading.Lock()


class _Held(NamedTuple):
    why: str
    failed_at: float | None  # None while it is being brought up


# The servers this process sends nothing to yet, by address: one that has not
# answered it once. `/health` says 200 while the driver still compiles, so the
# first search of a session waited its 10 s and lost the reranker (2026-12-13).
_HELD: dict[str, _Held] = {}
_BRINGING: dict[str, threading.Thread] = {}
_BRING = threading.Lock()


def _system() -> tuple[str, str]:
    return sys.platform, platform.machine()


def folder() -> Path:
    return _paths._SILICA_HOME / "models"


def _record() -> Path:
    return _paths._SILICA_HOME / "models.json"


def installed() -> dict[str, dict] | None:
    """What `install` recorded, by model, while every file of both is there."""
    try:
        record = orjson.loads(_record().read_bytes())
        entries = {kind: record[kind] for kind in MODELS}
        there = all(entry["card"] and Path(entry[file]).is_file() for entry in entries.values() for file in ("binary", "model"))
        return entries if there else None
    except (OSError, ValueError, KeyError, TypeError):
        return None  # never installed, or deleted by hand: the search is the one without them


def base_url(entry: dict) -> str:
    return f"http://127.0.0.1:{entry['port']}/v1"


def gpu() -> Gpu | None:
    """The NVIDIA card with the most memory, or None."""
    try:
        said = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
                              capture_output=True, text=True, timeout=20, check=True).stdout
        cards = [Gpu(name.strip(), int(total), int(free))
                 for name, total, free in (line.rsplit(",", 2) for line in said.splitlines() if line.strip())]
    except (OSError, subprocess.SubprocessError, ValueError):
        return None  # no driver, or one that does not answer: a card nobody can use
    return max(cards, key=lambda c: c.total_mib, default=None)


def _status(port: int) -> int | None:
    """What `/health` says there: 503 while llama-server loads its model, 200 after, None when nobody answers."""
    import httpx

    try:
        # trust_env: httpx sends 127.0.0.1 to HTTP_PROXY as well, and a proxy has no server of ours behind it
        return httpx.get(f"http://127.0.0.1:{port}/health", timeout=2.0, trust_env=False).status_code
    except httpx.HTTPError:
        return None


def ready(port: int) -> bool:
    return _status(port) == 200


def _fetch(item: Download, to: Path) -> None:
    """`item` at `to`, whole and checked, or an exception and nothing there."""
    import httpx

    part = to.with_name(f"{to.name}.{os.getpid()}.part")
    digest = hashlib.sha256()
    try:
        with httpx.stream("GET", item.url, follow_redirects=True, timeout=60.0) as reply, part.open("wb") as out:
            reply.raise_for_status()
            for block in reply.iter_bytes(1 << 20):
                digest.update(block)
                out.write(block)
        if digest.hexdigest() != item.sha256:
            raise ValueError(f"the checksum of {item.what} is not the expected one; the file was deleted")
        part.replace(to)
    finally:
        part.unlink(missing_ok=True)


def _path(item: Download) -> Path:
    """Where `item` lives, named by its checksum: pinning another one downloads it."""
    return folder() / f"{item.sha256[:12]}-{item.url.rsplit('/', 1)[1]}"


def _binary() -> Path | None:
    return next(iter(_path(RUNTIMES[_system()]).glob("*/llama-server")), None)


def _unpack() -> None:
    """The runtime, downloaded and unpacked. In a folder beside its own until it
    is whole: half an archive has a llama-server too, without its libraries."""
    runtime = RUNTIMES[_system()]
    with tempfile.TemporaryDirectory(dir=folder()) as scratch:
        archive, unpacked = Path(scratch, "archive"), Path(scratch, "unpacked")
        _fetch(runtime, archive)
        with tarfile.open(archive) as t:
            t.extractall(unpacked, filter="data")
        shutil.rmtree(_path(runtime), ignore_errors=True)  # there without its llama-server, or nobody would unpack it
        unpacked.replace(_path(runtime))


def _listed(binary: Path) -> dict[str, str]:
    """The cards llama.cpp sees: its name for each, and the card's own."""
    said = subprocess.run([str(binary), "--list-devices"], capture_output=True, text=True, timeout=60)
    if said.returncode:
        raise RuntimeError(f"llama.cpp does not run here: {(said.stderr or said.stdout).strip()[-400:] or said.returncode}")
    lines = (line.strip().partition(": ") for line in (said.stdout + said.stderr).splitlines() if " MiB free)" in line)
    return {name: card.rpartition(" (")[0] for name, _, card in lines}


def _device(binary: Path, card: Gpu | None, named: str) -> tuple[str, str]:
    """llama.cpp's name for `card`, or the `named` one if it lists it, and the
    card's own. Its default spreads over what it finds, an integrated card included."""
    listed = _listed(binary)
    for name, what in listed.items():
        if name == named if named else card is not None and card.name in what:
            return name, what
    raise RuntimeError(f"llama.cpp does not list {named or (card and card.name)}. "
                       + ("It lists, and --device takes the name before the colon:\n  " + "\n  ".join(map(": ".join, listed.items())) if listed
                          else "It lists no card: is its driver installed?"))


def _device_now(entry: dict) -> str:
    """llama.cpp's name today for the card the models were installed on. It is
    a place in a list, `Vulkan1`, and a driver that lists one card more, or an
    external one unplugged, gives it to another: the integrated one, maybe."""
    listed = _listed(Path(entry["binary"]))
    if listed.get(entry["device"]) == entry["card"]:  # first, for a machine with two of the same
        return entry["device"]
    for name, card in listed.items():
        if card == entry["card"]:
            return name
    raise RuntimeError(f"llama.cpp does not list {entry['card']}, the card the models were installed on")


def _log(kind: str) -> Path:
    return _paths._SILICA_HOME / "logs" / f"{kind}-server.log"


def start(kind: str, entry: dict) -> None:
    """Spawn the server unless it answers. Detached, with a log: it outlives this
    process, and the next one finds it up. Two at once are harmless, since the
    second finds the port taken and exits."""
    with _SPAWN:
        if ready(entry["port"]) or (kind in _SPAWNED and time.monotonic() - _SPAWNED[kind] < _RESPAWN_S):
            return
        _SPAWNED[kind] = time.monotonic()
        device = _device_now(entry)
        log = _log(kind)
        log.parent.mkdir(parents=True, exist_ok=True)
        # What the NVIDIA driver compiled, a minute's work, in a folder of this server's own. In ~/.cache/nvidia each
        # process up at the same time gets a file by its turn: at the second start the two servers had swapped theirs and
        # compiled it all again, and where ~/.cache is missing nothing is saved (both measured 2026-12-13).
        compiled = folder() / "driver-cache" / kind
        compiled.mkdir(parents=True, exist_ok=True)
        # Added to, up to 1 MiB: it may be the log of the other window's server, which is loading and will hold the port
        with log.open("ab" if log.exists() and log.stat().st_size < 1 << 20 else "wb") as out:
            _PROCESSES[kind] = subprocess.Popen(
                [entry["binary"], "-m", entry["model"], *MODELS[kind].flags, "--host", "127.0.0.1", "--port", str(entry["port"]),
                 "--device", device, "-ngl", "99",
                 # a server with no chat gains nothing from the prompt cache, 8 GiB of RAM by default
                 "--cache-ram", "0", "--sleep-idle-seconds", str(_SLEEP_AFTER_S)],
                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True,
                env={**os.environ, "__GL_SHADER_DISK_CACHE_PATH": str(compiled)})


def _first_answer(kind: str, entry: dict) -> None:
    """Return once the server has answered its trial, however long the driver
    takes to prepare the card; raise when it does not."""
    import httpx

    deadline = time.monotonic() + _LOAD_S
    while (status := _status(entry["port"])) != 200:
        # Our process gone and nobody at the port: it failed. Somebody there is another window's, still loading.
        gone = status is None and kind in _PROCESSES and _PROCESSES[kind].poll() is not None
        if gone or time.monotonic() > deadline:
            raise RuntimeError(f"the server did not start; see {_log(kind)}")
        time.sleep(0.1)
    # The port may be somebody else's: another embedder's vectors are of another space, and nothing in a search would say so
    said = httpx.get(base_url(entry) + "/models", timeout=10.0, trust_env=False)
    if Path(entry["model"]).name not in said.text:
        raise RuntimeError(f"port {entry['port']}, which this model needs, is another program's: stop that one. It answers {said.text[:200]}")
    for body in MODELS[kind].trial:
        httpx.post(base_url(entry) + MODELS[kind].path, json=body, timeout=_FIRST_ANSWER_S,
                   trust_env=False).raise_for_status()


def use_installed(embedder: bool) -> None:
    """Point the search at the installed servers and bring them up in the
    background; the embedder only in the mode that builds the vectors by itself.
    Left alone: a model the user named, and a folder searched as code, where
    neither was shown to help."""
    entries = installed()
    if entries is None or searched_as_code():
        return
    if embedder and not CONFIG.embedding_model:  # a static model the user named stays (embeddings.set_retrieval)
        CONFIG.embedding_base_url, CONFIG.embedding_model = base_url(entries["embed"]), EMBEDDING_MODEL
        CONFIG.embedding_doc_prefix, CONFIG.embedding_query_prefix = DOC_PREFIX, QUERY_PREFIX
        restart_if_ours(CONFIG.embedding_base_url)
    if not CONFIG.rerank_base_url.strip():
        CONFIG.rerank_base_url = base_url(entries["rerank"])
        restart_if_ours(CONFIG.rerank_base_url)


def is_ours(url: str) -> bool:
    return any(base_url(entry) == url for entry in (installed() or {}).values())


def restart_if_ours(url: str) -> None:
    """Bring the server at `url` up in the background, when it is an installed
    one: started if it is not there, and asked once before any search is."""
    for kind, entry in (installed() or {}).items():
        if base_url(entry) == url:
            _bring_up(kind, entry)


def _bring_up(kind: str, entry: dict) -> None:
    url = base_url(entry)

    def run() -> None:
        try:
            start(kind, entry)
            _first_answer(kind, entry)
        except Exception as e:  # whatever it was, the search goes on without this model and its reply says this
            _HELD[url] = _Held(f"the local model on port {entry['port']} is off, and is tried again in a minute: {e}",
                               time.monotonic())
        else:
            _HELD.pop(url, None)

    with _BRING:
        if (running := _BRINGING.get(url)) is not None and running.is_alive():
            return
        _HELD[url] = _Held(f"the local model on port {entry['port']} is starting; the next searches use it", None)
        _BRINGING[url] = threading.Thread(target=run, name=f"silica-{kind}-start", daemon=True)
        _BRINGING[url].start()


def waiting(url: str) -> str:
    """Why this process should not ask the server at `url` now, or "" when it
    may. One that did not come up is tried again, behind the searches: the card
    another program filled may be free ten minutes on."""
    held = _HELD.get(url)
    if held is None:
        return ""
    if held.failed_at is not None and time.monotonic() - held.failed_at >= _RESPAWN_S:
        restart_if_ours(url)
    return held.why


def wait_first_answer(url: str) -> None:
    """Block while the server at `url` is being brought up; raise with the reason when it did not come."""
    waiting(url)  # starts over one that failed over a minute ago
    if (thread := _BRINGING.get(url)) is not None:
        thread.join()
    if (held := _HELD.get(url)) is not None:
        raise RuntimeError(held.why)


def install(ask: Callable[[str], bool], device: str = "") -> int:
    """The whole command, on the card `device` names for llama.cpp, or the NVIDIA
    one, or the Mac's. Returns the exit code; every refusal says that nothing changed."""
    import httpx

    if own := CONFIG.rerank_base_url.strip():
        print(f"SILICA_RERANK_BASE_URL already names a reranker, {own}, and it is the one used: nothing was installed")
        return 1
    if _system() not in RUNTIMES:
        print("the builds this installs run on Linux x86-64 and on Apple Silicon Macs only: nothing was installed, "
              "search stays as it is")
        return 1
    if not hasattr(tarfile, "data_filter"):  # what keeps an archive's files inside its folder
        print("this needs Python 3.11.4 or later, to unpack a download safely: nothing was installed")
        return 1
    mac = _system()[0] == "darwin"
    if mac and not device:
        device = "MTL0"  # Metal's one card; its memory is the machine's
    card = None if device else gpu()
    if card is None and not device:
        print("no NVIDIA GPU found: nothing was installed, search stays as it is")
        return 1
    needs = sum(model.needs_mib for model in MODELS.values() if not ready(model.port))
    if card is None:
        print(f"GPU: {device}. " + ("This was never run on a real Mac" if mac else "Only NVIDIA cards were tried")
              + ": both models are tried before they are turned on.")
    else:
        print(f"GPU: {card.name}, {card.total_mib:,} MiB, {card.free_mib:,} MiB free. The models need about {needs:,} MiB.")
        if card.free_mib < needs:
            print("not enough free GPU memory: nothing was installed, search stays as it is")
            return 1
    runtime, weights = RUNTIMES[_system()], [model.weights for model in MODELS.values()]
    missing = [item for item, there in ((runtime, _binary()), *((w, _path(w).is_file()) for w in weights)) if not there]
    if missing:
        print("To download:")
        for item in missing:
            print(f"  {item.what:<48} {item.size / 1e6:>5,.0f} MB")
        print(f"Into {folder()}. Your files and your searches stay on this machine.\n"
              f"Google asks whoever runs EmbeddingGemma 2 to keep to {USE_POLICY}\n"
              "In each folder of documents the next session makes vectors with it; the ones there now are kept.")
        if not ask("Go on?"):
            print("nothing was installed")
            return 1
    try:
        folder().mkdir(parents=True, exist_ok=True)
        if runtime in missing:
            _unpack()
        for item in weights:
            if item in missing:
                _fetch(item, _path(item))
        binary = _binary()
        if binary is None:
            raise RuntimeError("the llama.cpp archive holds no llama-server")
        name, what = _device(binary, card, device)
        entries = {kind: {"binary": str(binary), "model": str(_path(model.weights)), "device": name, "card": what, "port": model.port}
                   for kind, model in MODELS.items()}
        for kind, entry in entries.items():
            start(kind, entry)
        print("Trying them; the first time the card takes a minute or two to prepare.", flush=True)
        for kind, entry in entries.items():
            _first_answer(kind, entry)
        sections, reordered = _timed(entries)
        _paths.atomic_write_bytes(_record(), orjson.dumps(entries, option=orjson.OPT_INDENT_2))
    except (OSError, ValueError, RuntimeError, httpx.HTTPError, subprocess.SubprocessError, tarfile.TarError) as e:
        for process in _PROCESSES.values():
            process.terminate()  # ours, and nothing would ever ask it anything
            process.wait()
        print(f"not installed: {e}")
        return 1
    print(f"Ready: {sections:,.0f} sections of 1,500 characters embedded a second, 20 passages reordered in {reordered:,.0f} ms. The Claude Code "
          "plugin uses them from the next session, in folders that hold no source code.")
    return 0


def _timed(entries: dict[str, dict]) -> tuple[float, float]:
    """Sections of 1,500 characters, the mean of a folder of statutes, embedded
    in a second, and the milliseconds a search's passages take: through the code
    a search runs, so a malformed answer fails here."""
    from silica_core import embeddings, rerank

    texts, passages = [_PASSAGE * 21] * 64, MODELS["rerank"].trial[0]["documents"]
    before = CONFIG.embedding_base_url, CONFIG.embedding_model
    CONFIG.embedding_base_url, CONFIG.embedding_model = base_url(entries["embed"]), EMBEDDING_MODEL
    CONFIG.rerank_base_url = base_url(entries["rerank"])
    try:
        started = time.perf_counter()
        if None in embeddings.embed_texts(texts):  # a search and a build go on without such a vector; an install does not
            raise ValueError(embeddings._NOT_NUMBERS)
        embedded = time.perf_counter()
        rerank.scores("when may a creditor object", passages)
        return len(texts) / (embedded - started), (time.perf_counter() - embedded) * 1000
    finally:
        CONFIG.embedding_base_url, CONFIG.embedding_model = before
        CONFIG.rerank_base_url = ""
