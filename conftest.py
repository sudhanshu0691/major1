"""Project-wide pytest bootstrap.

On this Windows machine the system TEMP folder holds a stale ``pytest-current``
junction that cannot be read or deleted (WinError 5). pytest 9 stats that link
while cleaning up numbered temp dirs at session end and crashes, so a plain
``python -m pytest tests`` exits non-zero even when every test passed.

Pointing pytest at its own temp root keeps the run away from that junction, so
the documented command works without administrator rights. ``PYTEST_DEBUG_TEMPROOT``
is the only hook pytest offers for this and is read lazily when the first
``tmp_path`` is created, which is after this file is imported.
"""
import os
import tempfile
from pathlib import Path

_TEMPROOT = Path(tempfile.gettempdir()) / "mark-pytest-root"
_TEMPROOT.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("PYTEST_DEBUG_TEMPROOT", str(_TEMPROOT))
