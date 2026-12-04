"""Application-aware context with focus continuity.

Alfred-style follow-ups ("search for Arijit Singh", then "play the second
video") only work when the assistant remembers *where* the previous command
ran and *what* came back.  This module records that from real execution
evidence - tool arguments and tool output - never from model prose.
"""
from __future__ import annotations

import re
import threading
from collections import deque
from dataclasses import dataclass, field

_APP_FOR_TOOL = {
    "browser_control": "browser",
    "open_app": "app",
    "youtube_video": "youtube",
    "whatsapp": "whatsapp",
    "excel": "excel",
    "ppt_studio": "powerpoint",
    "screen_read": "screen",
}
_URL = re.compile(r"https?://[^\s\"'<>)]+")
_ORDINALS = {
    "first": 0, "1st": 0, "one": 0, "pehla": 0, "pehli": 0,
    "second": 1, "2nd": 1, "two": 1, "dusra": 1, "doosra": 1, "dusri": 1,
    "third": 2, "3rd": 2, "three": 2, "teesra": 2, "tisra": 2,
    "fourth": 3, "4th": 3, "four": 3,
    "fifth": 4, "5th": 4, "five": 4,
}


@dataclass
class Focus:
    app: str = ""
    window: str = ""
    url: str = ""
    candidates: tuple[str, ...] = ()
    last_tool: str = ""
    last_arguments: dict = field(default_factory=dict)
    last_result: str = ""

    def snapshot(self) -> dict:
        return {"app": self.app, "window": self.window, "url": self.url,
                "candidates": list(self.candidates[:8]), "last_tool": self.last_tool,
                "last_result": self.last_result[:160]}


class ApplicationContext:
    def __init__(self, *, history: int = 20) -> None:
        self._lock = threading.RLock()
        self._focus = Focus()
        self._recent_apps: deque[str] = deque(maxlen=8)
        self._turns: deque[str] = deque(maxlen=max(1, history))

    # -- observation -----------------------------------------------------
    def observe(self, tool: str, arguments: dict, result: str, *, candidates=()) -> None:
        """Record one executed step and derive the new focus."""
        with self._lock:
            focus = self._focus
            focus.last_tool = tool
            focus.last_arguments = dict(arguments or {})
            focus.last_result = str(result or "")[:2000]
            if candidates:
                focus.candidates = tuple(str(c) for c in candidates)[:12]
            app = _APP_FOR_TOOL.get(tool)
            if app:
                if app == "app":
                    app = str((arguments or {}).get("app_name") or "").strip() or "app"
                focus.app = app
                self._recent_apps.append(app)
            url = _URL.search(str(result or ""))
            if url and (tool in {"browser_control", "open_app", "youtube_video"} or focus.app == "browser"):
                focus.url = url.group(0).rstrip(".,)")
            if tool == "window_manager" and str((arguments or {}).get("action")) in {"active", "focus", "switch"}:
                focus.window = str((arguments or {}).get("app") or focus.window)

    def record_turn(self, text: str) -> None:
        with self._lock:
            self._turns.append(str(text or "")[:500])

    # -- reading ---------------------------------------------------------
    def focus(self) -> Focus:
        with self._lock:
            return Focus(**self._focus.__dict__)

    def recent_apps(self) -> list[str]:
        with self._lock:
            return list(self._recent_apps)

    def turns(self) -> list[str]:
        with self._lock:
            return list(self._turns)

    def prompt_block(self) -> str:
        focus = self.focus()
        lines = []
        if focus.app:
            lines.append(f"active application: {focus.app}")
        if focus.window:
            lines.append(f"active window: {focus.window}")
        if focus.url:
            lines.append(f"current page: {focus.url}")
        if focus.last_tool:
            lines.append(f"previous action: {focus.last_tool} (verified from execution)")
        if focus.candidates:
            lines.append("previous results (use these exact values): " + "; ".join(focus.candidates[:8]))
        if self.turns():
            lines.append("previous request: " + self.turns()[-1][:200])
        return "\n".join(lines)

    # -- follow-ups ------------------------------------------------------
    def select_candidate(self, text: str) -> tuple[int, str] | None:
        """Resolve 'the second video' / 'option 2' against real prior results."""
        lowered = " ".join((text or "").casefold().split())
        with self._lock:
            candidates = tuple(self._focus.candidates)
        if not candidates:
            return None
        index = None
        for word, position in _ORDINALS.items():
            if re.search(rf"\b{re.escape(word)}\b", lowered):
                index = position
                break
        if index is None:
            match = re.search(r"\b(?:option|number|no\.?|video|result|item)\s*(\d{1,2})\b", lowered)
            if match:
                index = int(match.group(1)) - 1
        if index is None:
            match = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\b", lowered)
            if match:
                index = int(match.group(1)) - 1
        if index is None or not 0 <= index < len(candidates):
            return None
        return index, candidates[index]

    def resolve_followup(self, text: str) -> tuple[str, dict] | None:
        """Deterministically continue a focused browser/YouTube session."""
        selected = self.select_candidate(text)
        if selected is None:
            return None
        _, value = selected
        if value.startswith(("http://", "https://")):
            return "browser_control", {"action": "go_to", "url": value}
        return None
