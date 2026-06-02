"""Thin shim so `uv run main.py` and `python main.py` keep working.

The real entry point lives in :mod:`diffplot.cli`.
"""
import sys
from pathlib import Path

# Allow running straight from a checkout without an editable install.
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from diffplot.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
