"""Backlog UI server package.

The ONE gclib bootstrap site: gclib is imported from
this checkout's own lib/, never from the served data tree — UI code and
library are always the same commit. Every srv module and every test
imports through this package, so the path setup is spelled exactly once.
"""
import sys
from pathlib import Path

_LIB = str(Path(__file__).resolve().parent.parent.parent / "lib")
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)
