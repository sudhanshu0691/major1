"""Run the regression suite and propagate its actual exit status."""
import subprocess
import sys
import tempfile
from pathlib import Path

if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    # Give the session its own scratch root: a stale, locked junction in the
    # system TEMP folder otherwise aborts pytest during teardown.
    basetemp = Path(tempfile.gettempdir()) / "mark-pytest"
    raise SystemExit(subprocess.call(
        [sys.executable, "-m", "pytest", "tests", "-q",
         f"--basetemp={basetemp}", "-p", "no:cacheprovider", *sys.argv[1:]],
        cwd=root,
    ))
