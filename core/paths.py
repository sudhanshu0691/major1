"""Canonical paths for generated output and local runtime data."""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
PLUGIN_DIR = BASE_DIR / "plugins"
MEMORY_DIR = BASE_DIR / "memory"
ASSET_DIR = BASE_DIR / "assets"
DATA_DIR = BASE_DIR / "data"
PROOF_DIR = DATA_DIR / "proof"            # before/after screenshots used by the verifier
VIZ_DIR = DATA_DIR / "visualisations"     # diagrams and drawings
CALLS_DIR = DATA_DIR / "calls"            # call recordings, transcripts, summaries


def ensure(*dirs: Path) -> None:
    for d in dirs or (DATA_DIR, PROOF_DIR, VIZ_DIR, CALLS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def resolve_user_path(raw) -> Path:
    """Resolve a user-supplied path the same way for every tool and policy check.

    Shortcuts (desktop, downloads, documents, home, temp...) are expanded, a bare
    file name means the user's Desktop, and any other relative path belongs to the
    home folder - never to the MARK program folder, whose files the access policy
    protects. Policy checks and plugins must agree, otherwise a path the tool can
    write is refused by the guard (or the other way round).
    """
    text = str(raw or "").strip().strip('"')
    from actions.fs_full import resolve as _resolve      # heavy module, resolve lazily
    if text and not os.path.isabs(text) and not os.path.dirname(text.replace("\\", "/")):
        text = "desktop/" + text
    path = _resolve(text)
    if not path.is_absolute():
        path = Path.home() / path
    return path.expanduser()
