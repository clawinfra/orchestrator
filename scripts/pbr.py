#!/usr/bin/env python3
"""PBR Orchestrator CLI entry point."""

import sys
from pathlib import Path

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from pbr.cli import main

if __name__ == "__main__":
    main()
