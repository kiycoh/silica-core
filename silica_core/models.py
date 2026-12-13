# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""`silica-core models install`: the reranker on this machine's GPU, behind one
command that says what it downloads and asks.

llama.cpp runs it, in a process of its own, one for the machine: loaded inside
this process it would be a copy of the weights for each open client, fetched
at somebody's first search without a question. The build and the weights are
pinned by checksum, because the rankings were measured on these weights and the
build runs with the user's rights.

What was installed is recorded in `models.json` and not in `~/.silica/.env`:
silica-agent reads that file too, and its own reranker would change with it.

NVIDIA on Linux x86-64 only, the one machine this was tried on (2026-12-13).
Another card runs when the user names it with `--device`, and never by default:
on a laptop without a GPU llama.cpp lists the integrated one, alone.
"""
from __future__ import annotations

import hashlib
import os
import platform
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


class Download(NamedTuple):
    what: str
    url: str
    sha256: str
    size: int


class Gpu(NamedTuple):
    name: str
    total_mib: int
    free_mib: int


# A bNNNN build: llama.cpp's stable releases carry no binaries (v1.1.1, 2026-12-04).
RUNTIME = Download(
    "llama.cpp b13171, official Vulkan build, MIT",
    "https://github.com/ggml-org/llama.cpp/releases/download/b13171/llama-b13171-bin-ubuntu-vulkan-x64.tar.gz",
    "40233e459624654c2d05cc4e43df51c3072be4ac255e3d83e69380fe1a2708b0", 38_700_000)
RERANKER = Download(
    "bge-reranker-v2-m3, Apache 2.0",
    "https://huggingface.co/gpustack/bge-reranker-v2-m3-GGUF/resolve/"
    "3093af03b1a635e67b084b1d8c03c5f5e020fd05/bge-reranker-v2-m3-Q8_0.gguf",
    "a43c7c9b11a4c1517e5bf95151960e1621d1b72f7a493364b01e386cf1aaa1d3", 635_676_416)
PORT = 12410
# The server held 345 MiB on this build and 556 on a CUDA one (2026-12-13).
_NEEDS_MIB = 600
_LOAD_S = 60.0
# On a machine that never ran it the driver compiles its shaders at the first
# request and keeps them on disk: 13.5 s, then 0.2 (2026-12-13), and a search
# waits 10. shortcut: a driver update empties that cache, and the first session
# after it loses the reranker and says so; warm up in `start` if it is reported.
_FIRST_ANSWER_S = 120.0
# After this long without a search the server gives the card back, 374 MiB to
# 28, and the next search takes 2 s instead of 0.2 (2026-12-13). 15 minutes: a
# pause inside a working session should not pay it.
_SLEEP_AFTER_S = 900
_RESPAWN_S = 60.0

_PROCESS: subprocess.Popen | None = None
_spawned_at: float | None = None
_SPAWN = threading.Lock()


def folder() -> Path:
    return _paths._SILICA_HOME / "models"


def _record() -> Path:
    return _paths._SILICA_HOME / "models.json"


def installed() -> dict | None:
    """The reranker `install` recorded, while its files are there."""
    try:
        entry = orjson.loads(_record().read_bytes())["rerank"]
        return entry if Path(entry["binary"]).is_file() and Path(entry["model"]).is_file() else None
    except (OSError, ValueError, KeyError, TypeError):
        return None  # never installed, or deleted by hand: the search is the one without it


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


def ready(port: int | None = None) -> bool:
    """Whether the server answers with its model loaded: llama-server says 503 until then."""
    import httpx

    try:
        return httpx.get(f"http://127.0.0.1:{port or PORT}/health", timeout=2.0).status_code == 200
    except httpx.HTTPError:
        return False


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
    return next(iter(_path(RUNTIME).glob("*/llama-server")), None)


def _unpack() -> None:
    """The runtime, downloaded and unpacked. In a folder beside its own until it
    is whole: half an archive has a llama-server too, without its libraries."""
    with tempfile.TemporaryDirectory(dir=folder()) as scratch:
        archive, unpacked = Path(scratch, "archive"), Path(scratch, "unpacked")
        _fetch(RUNTIME, archive)
        with tarfile.open(archive) as t:
            t.extractall(unpacked, filter="data")
        unpacked.replace(_path(RUNTIME))


def _device(binary: Path, card: Gpu | None, named: str) -> str:
    """llama.cpp's name for `card`, or the `named` one if it lists it. Its own
    default spreads over what it finds, an integrated card included."""
    said = subprocess.run([str(binary), "--list-devices"], capture_output=True, text=True, timeout=60)
    listed = [line.strip() for line in (said.stdout + said.stderr).splitlines() if " MiB free)" in line]
    for line in listed:
        name, _, what = line.partition(":")
        if name == named if named else card is not None and card.name in what:
            return name
    raise RuntimeError(f"llama.cpp does not list {named or (card and card.name)}. "
                       + ("It lists, and --device takes the name before the colon:\n  " + "\n  ".join(listed) if listed
                          else "It lists no card: is the Vulkan driver installed?"))


def start(entry: dict) -> None:
    """Spawn the server unless it answers. Detached, with a log: it outlives this
    process, and the next one finds it up. Two at once are harmless, since the
    second finds the port taken and exits."""
    global _PROCESS, _spawned_at
    with _SPAWN:
        if ready(entry["port"]) or (_spawned_at is not None and time.monotonic() - _spawned_at < _RESPAWN_S):
            return
        _spawned_at = time.monotonic()
        log = _paths._SILICA_HOME / "logs" / "rerank-server.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("wb") as out:
            _PROCESS = subprocess.Popen(
                [entry["binary"], "-m", entry["model"], "--reranking", "--host", "127.0.0.1", "--port", str(entry["port"]),
                 "--device", entry["device"], "-ngl", "99",
                 # a question and its passage go in one pass, and the default 512 tokens refuse a long pair
                 "-b", "1024", "-ub", "1024",
                 # a server with no chat gains nothing from the prompt cache, 8 GiB of RAM by default
                 "--cache-ram", "0", "--sleep-idle-seconds", str(_SLEEP_AFTER_S)],
                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)


def _wait_ready(entry: dict) -> None:
    deadline = time.monotonic() + _LOAD_S
    while not ready(entry["port"]):
        if time.monotonic() > deadline or (_PROCESS is not None and _PROCESS.poll() is not None):
            raise RuntimeError(f"the server did not start; see {_paths._SILICA_HOME / 'logs' / 'rerank-server.log'}")
        time.sleep(0.1)


def use_installed() -> threading.Thread | None:
    """Point the rerank pass at the installed server and start it in the
    background. Left alone: a reranker the user named, and a folder whose code
    is indexed, where this one was not shown to help."""
    entry = installed()
    if entry is None or CONFIG.rerank_base_url.strip() or CONFIG.index_code:
        return None
    CONFIG.rerank_base_url = base_url(entry)
    return restart_if_ours()


def restart_if_ours() -> threading.Thread | None:
    """Start the installed server in the background, when it is the one the search asks."""
    entry = installed()
    if entry is None or CONFIG.rerank_base_url != base_url(entry):
        return None
    thread = threading.Thread(target=start, args=(entry,), name="silica-rerank-start", daemon=True)
    thread.start()
    return thread


def _size(item: Download) -> str:
    return f"{item.size / 1e6:,.0f} MB"


def install(ask: Callable[[str], bool], device: str = "") -> int:
    """The whole command, on the card `device` names for llama.cpp or the NVIDIA
    one. Returns the exit code; every refusal says that nothing changed."""
    import httpx

    if own := CONFIG.rerank_base_url.strip():
        print(f"SILICA_RERANK_BASE_URL already names a reranker, {own}, and it is the one used: nothing was installed")
        return 1
    if sys.platform != "linux" or platform.machine() != "x86_64":
        print("the build this installs runs on Linux x86-64 only: nothing was installed, search stays as it is")
        return 1
    card = None if device else gpu()
    if card is None and not device:
        print("no NVIDIA GPU found: nothing was installed, search stays as it is")
        return 1
    missing = [item for item, there in ((RUNTIME, _binary()), (RERANKER, _path(RERANKER).is_file())) if not there]
    if card is None:
        print(f"GPU: {device}, as you asked; only NVIDIA cards were tried. The reranker needs about {_NEEDS_MIB} MiB.")
    else:
        print(f"GPU: {card.name}, {card.total_mib:,} MiB, {card.free_mib:,} MiB free. The reranker needs about {_NEEDS_MIB} MiB.")
        if card.free_mib < _NEEDS_MIB and not ready():
            print("not enough free GPU memory: nothing was installed, search stays as it is")
            return 1
    if missing:
        print("To download:")
        for item in missing:
            print(f"  {item.what:<48} {item.size / 1e6:>5,.0f} MB")
        print(f"Into {folder()}. Your searches stay on this machine.")
        if not ask("Go on?"):
            print("nothing was installed")
            return 1
    try:
        folder().mkdir(parents=True, exist_ok=True)
        if RUNTIME in missing:
            _unpack()
        if RERANKER in missing:
            _fetch(RERANKER, _path(RERANKER))
        binary = _binary()
        if binary is None:
            raise RuntimeError("the llama.cpp archive holds no llama-server")
        entry = {"binary": str(binary), "model": str(_path(RERANKER)), "device": _device(binary, card, device), "port": PORT}
        start(entry)
        print("Trying it; the first time the card takes up to a minute to prepare.", flush=True)
        took = _try(entry)
        _paths.atomic_write_bytes(_record(), orjson.dumps({"rerank": entry}, option=orjson.OPT_INDENT_2))
    except (OSError, ValueError, RuntimeError, httpx.HTTPError, subprocess.SubprocessError, tarfile.TarError) as e:
        if _PROCESS is not None:
            _PROCESS.terminate()  # ours, and nothing would ever ask it anything
            _PROCESS.wait()
        print(f"not installed: {e}")
        return 1
    print(f"Ready: 20 passages reordered in {took:,.0f} ms. The Claude Code plugin uses it from the next session, "
          "in folders whose code is not indexed.")
    return 0


def _try(entry: dict) -> float:
    """Milliseconds the server takes over a search's worth of passages, the
    first answer aside: that one also prepares the card."""
    import httpx

    from silica_core import rerank

    question, passages = "how long does a creditor have to object", ["A creditor may object within thirty days. " * 18] * 20
    _wait_ready(entry)
    httpx.post(base_url(entry) + "/rerank", json={"model": CONFIG.rerank_model, "query": question, "documents": passages},
               timeout=_FIRST_ANSWER_S).raise_for_status()
    CONFIG.rerank_base_url = base_url(entry)
    try:
        started = time.perf_counter()
        rerank.scores(question, passages)
        return (time.perf_counter() - started) * 1000
    finally:
        CONFIG.rerank_base_url = ""
