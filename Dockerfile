
FROM python:3.11-slim AS build
RUN apt-get update \
 && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY . .
# The escape hatch for a context without .git (see .dockerignore): declared
# so setuptools-scm can read it as an env var during the wheel build.
ARG SETUPTOOLS_SCM_PRETEND_VERSION_FOR_SILICA_CORE
RUN pip wheel --no-deps --no-cache-dir . -w /wheels

FROM python:3.11-slim
# Path.home() resolves through os.path.expanduser, which reads $HOME — so this
# single line relocates all ~14 hardcoded `~/.silica` call sites (ledger.db,
# checkpoints.db, undo_journal.db, index/, runs/, cache/) onto one volume,
# without the codebase needing a SILICA_HOME of its own. Set explicitly and not
# inherited: under `--user 1000:1000` with no /etc/passwd entry, an unset HOME
# sends expanduser to the pwd module and it raises.
ENV HOME=/data \
    PYTHONUNBUFFERED=1
COPY --from=build /wheels /wheels
# By the wheel's path, not by name: between two tags the local version is a
# .dev one, which pip passes over for the last release on PyPI, and the image
# held that release instead of this tree (until 2026-12-14, with CI green).
# Dependencies still resolve from PyPI.
RUN pip install --no-cache-dir "$(ls /wheels/*.whl)[mcp]" \
 && rm -rf /wheels \
 && mkdir -p /data /vault
# Not installed: git, ffmpeg, soffice, whisper-cli, yt-dlp, mineru. Every one is
# reached through shutil.which and its absence disables that converter lane
# instead of crashing — `silica-core doctor` reports which ones are missing. Add them
# to this image only for the lanes you actually run.
WORKDIR /vault
ENTRYPOINT ["silica-core"]
CMD ["mcp"]
