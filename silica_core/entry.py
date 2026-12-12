# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Alessandro Carosia

"""`silica` console-script entry."""
from __future__ import annotations


def main() -> int:
    from silica_core.cli import main as cli_main
    return cli_main()
