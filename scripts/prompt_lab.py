#!/usr/bin/env python3
"""Launch the XuanJi Generation Lab (thin wrapper around the package).

Usage:
    uv run --project shu python scripts/prompt_lab.py [--port 8080]

The lab is a local developer workbench: profile browsing, sandboxed page
preview, prompt lint and run history. It is not a production control plane.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "shu" / "src"))

from xuanji_shu.lab import main  # noqa: E402

if __name__ == "__main__":
    main()
