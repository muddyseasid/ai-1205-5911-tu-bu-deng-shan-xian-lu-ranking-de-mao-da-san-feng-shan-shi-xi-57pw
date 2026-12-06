"""Pytest bootstrap: make the ``src`` layout importable without exporting PYTHONPATH.

The canonical unit-test command is ``PYTHONPATH=src python3 -m unittest discover``;
this conftest additionally lets a plain ``pytest`` invocation from the repository
root collect the src-layout package (the optional .venv editable install already
provides the same path).
"""

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent / "src"
if _SRC_DIR.is_dir() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
