"""Candidate values generated from the real machine.

The decision model may only choose from identifiers that exist here.  Nothing
is invented: applications come from installed Start-Menu entries (with a small
alias table for apps MARK already launches), windows from the live desktop,
folders from the user profile and sites from a fixed public map.

Every source is injectable so the resolver is fully testable off-Windows.
"""
from __future__ import annotations

import difflib
import os
import re
import threading
from pathlib import Path
from typing import Callable, Iterable

# Apps MARK already knows how to launch, used only to *name* a candidate; the
# launcher still resolves the executable itself.
KNOWN_APPS: tuple[str, ...] = (
    "notepad", "calculator", "paint", "chrome", "edge", "firefox", "spotify",
    "explorer", "cmd", "powershell", "terminal", "word", "excel", "powerpoint",
    "outlook", "teams", "whatsapp", "vlc", "code", "settings", "task manager",
    "snipping tool", "camera", "photos", "store", "discord", "telegram",
)

SITES: dict[str, str] = {
    "youtube": "https://www.youtube.com/",
    "google": "https://www.google.com/",
    "gmail": "https://mail.google.com/",
    "google maps": "https://maps.google.com/",
    "maps": "https://maps.google.com/",
    "github": "https://github.com/",
    "chatgpt": "https://chat.openai.com/",
    "gemini": "https://gemini.google.com/",
    "wikipedia": "https://www.wikipedia.org/",
    "stackoverflow": "https://stackoverflow.com/",
    "stack overflow": "https://stackoverflow.com/",
    "linkedin": "https://www.linkedin.com/",
    "instagram": "https://www.instagram.com/",
    "facebook": "https://www.facebook.com/",
    "x": "https://x.com/",
    "twitter": "https://x.com/",
    "netflix": "https://www.netflix.com/",
    "amazon": "https://www.amazon.com/",
    "flipkart": "https://www.flipkart.com/",
    "spotify web": "https://open.spotify.com/",
    "whatsapp web": "https://web.whatsapp.com/",
    "drive": "https://drive.google.com/",
}

FOLDERS = ("desktop", "downloads", "documents", "pictures", "music", "videos")


def _normalise(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (text or "").casefold()).strip()


def _start_menu_apps() -> list[str]:
    """Installed Start-Menu entries (Windows). Empty elsewhere."""
    roots = []
    for env in ("ProgramData", "APPDATA"):
        base = os.environ.get(env)
        if base:
            roots.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    names: set[str] = set()
    for root in roots:
        try:
            for path in root.rglob("*.lnk"):
                stem = path.stem.strip()
                if stem and not stem.casefold().startswith(("uninstall", "readme")):
                    names.add(stem)
        except OSError:
            continue
    return sorted(names)


def _open_window_titles() -> list[str]:
    try:
        import pygetwindow as gw

        return [str(title) for title in gw.getAllTitles() if str(title).strip()]
    except Exception:
        return []


class CandidateResolver:
    """Bounded, cached candidate values for one decision request."""

    def __init__(
        self,
        *,
        apps: Callable[[], Iterable[str]] | None = None,
        windows: Callable[[], Iterable[str]] | None = None,
        folders: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        self._apps_loader = apps
        self._windows_loader = windows
        self._folders = tuple(folders() if folders else FOLDERS)
        self._lock = threading.RLock()
        self._apps_cache: list[str] | None = None

    # -- sources ---------------------------------------------------------
    def apps(self) -> list[str]:
        with self._lock:
            if self._apps_cache is not None:
                return list(self._apps_cache)
            loaded: set[str] = set(KNOWN_APPS)
            loader = self._apps_loader or _start_menu_apps
            try:
                loaded.update(str(name).strip() for name in loader() if str(name).strip())
            except Exception:
                pass
            ordered = sorted(loaded, key=lambda value: (len(value), value.casefold()))
            self._apps_cache = ordered
            return list(ordered)

    def windows(self) -> list[str]:
        loader = self._windows_loader or _open_window_titles
        try:
            return [str(title).strip()[:120] for title in loader() if str(title).strip()]
        except Exception:
            return []

    def folders(self) -> list[str]:
        return list(self._folders)

    # -- resolution ------------------------------------------------------
    def app(self, query: str, *, threshold: float = 0.72) -> str | None:
        wanted = _normalise(query)
        if not wanted:
            return None
        candidates = self.apps()
        exact = [name for name in candidates if _normalise(name) == wanted]
        if exact:
            return exact[0]
        tokens = set(wanted.split())
        scored = []
        for name in candidates:
            normalised = _normalise(name)
            score = difflib.SequenceMatcher(None, wanted, normalised).ratio()
            if tokens & set(normalised.split()):
                score = max(score, 0.86)
            if normalised.startswith(wanted) or wanted.startswith(normalised):
                score = max(score, 0.9)
            if score >= threshold:
                scored.append((score, -len(name), name))
        return max(scored)[2] if scored else None

    def window(self, query: str) -> str | None:
        wanted = _normalise(query)
        for title in self.windows():
            if wanted and wanted in _normalise(title):
                return title
        return None

    def site(self, query: str) -> tuple[str, str] | None:
        wanted = _normalise(query)
        if wanted in SITES:
            return wanted, SITES[wanted]
        for name, url in SITES.items():
            if wanted and (_normalise(name).startswith(wanted) or wanted.startswith(_normalise(name))):
                return name, url
        return None

    def files(self, limit: int = 12) -> list[str]:
        """Real paths under the user's standard folders (never invented)."""
        found: list[str] = []
        roots = {
            "desktop": Path.home() / "Desktop",
            "downloads": Path.home() / "Downloads",
            "documents": Path.home() / "Documents",
        }
        for label, root in roots.items():
            try:
                entries = sorted(root.iterdir())[:limit]
            except OSError:
                continue
            found.extend(f"{label}/{entry.name}" for entry in entries if not entry.name.startswith("."))
        return found[: limit * 2]

    def describe(self, *, limit: int = 60) -> str:
        """Bounded prompt block of things that actually exist right now."""
        apps = ", ".join(self.apps()[:limit])
        windows = ", ".join(self.windows()[:12])
        sites = ", ".join(sorted(SITES)[:20])
        folders = ", ".join(self.folders())
        lines = [f"Installed/known applications: {apps}", f"Folders: {folders}", f"Known sites: {sites}"]
        if windows:
            lines.append(f"Open windows: {windows}")
        return "\n".join(lines)[:2400]

    def for_tool(self, tool: str) -> list[str]:
        if tool == "open_app":
            return self.apps()
        if tool == "window_manager":
            return self.windows()
        if tool == "file_controller":
            return self.folders() + self.files()
        return []
