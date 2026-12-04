"""Deterministic, zero-API command resolution.

Anything that can be decided from the sentence alone is decided here, before a
provider is contacted.  The router is deliberately conservative: it only
returns a resolution when the command is unambiguous, and it never invents an
application name, site or path - candidates come from :mod:`core.decision.candidates`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from core.decision.candidates import KNOWN_APPS, CandidateResolver
from core.intelligence.intent import normalize_utterance

_VOLUME = r"(?:volume|awaaz|sound|aawaz)"
_OPEN_LEAD = re.compile(r"^(?:open|launch|start|run)\s+(?P<target>.+)$")
_OPEN_TAIL = re.compile(
    r"^(?P<target>.+?)\s+(?:kholo|khol\s+do|khol\s+de|kholo\s+na|open\s+karo|"
    r"chalao|chalu\s+karo|launch\s+karo|start\s+karo)$"
)
_BARE_NOISE = re.compile(r"\s+(?:please|pls|abhi|now|for\s+me|kar\s+do)$", re.I)
_STOPWORDS = frozenset({"the", "a", "an", "is", "are", "was", "and", "or", "of", "in", "on", "to", "my", "me"})

_MEDIA = {
    "play pause": "media_play_pause", "playpause": "media_play_pause",
    "pause music": "media_play_pause", "pause video": "media_play_pause",
    "play music": "media_play_pause", "resume music": "media_play_pause",
    "next track": "media_next", "next song": "media_next", "next video": "media_next",
    "agla gaana": "media_next", "previous track": "media_prev", "previous song": "media_prev",
    "pichla gaana": "media_prev", "stop music": "media_stop",
}
_KEYS = {
    "copy": "copy", "select all": "select_all", "undo": "undo", "redo": "redo",
}
_GESTURE = {
    "enable gesture mouse": "enable", "enable hand gesture mouse": "enable",
    "turn on gesture mouse": "enable", "turn on hand gesture mouse": "enable",
    "start gesture mouse": "enable", "gesture mouse on": "enable",
    "disable gesture mouse": "disable", "disable hand gesture mouse": "disable",
    "turn off gesture mouse": "disable", "turn off hand gesture mouse": "disable",
    "stop gesture mouse": "disable", "gesture mouse off": "disable",
    "toggle gesture mouse": "toggle",
    "increase mouse sensitivity": "sensitivity_up", "decrease mouse sensitivity": "sensitivity_down",
    "enable drag mode": "drag_on", "disable drag mode": "drag_off",
}
_CAMERA_OFF = {
    "camera off", "camera band", "camera band karo", "camera off karo", "camera close",
    "turn camera off", "turn off camera", "close camera", "stop camera",
    "webcam off", "webcam band karo", "camera bujha do",
}
_CAMERA_ON = {
    "camera on", "camera chalu karo", "turn camera on", "turn on camera",
    "open camera", "start camera", "webcam on", "camera kholo",
}
_STATUS = {"status", "provider status", "ka status", "runtime status", "mark status"}
_SYSTEM_STATUS = {"system status", "system information", "system info", "system status batao",
                  "system ka status"}
_WINDOWS = {"list windows", "show windows", "khuli windows dikhao", "open windows"}
_LIST_FOLDER = re.compile(r"^(?:list|show)\s+(?P<folder>desktop|downloads|documents|pictures|music|videos)"
                          r"(?:\s+files)?$")
_FIND_FOLDER = re.compile(r"^find (?P<name>[\w .-]{1,80}) in (?P<path>downloads|documents|pictures|desktop)$")
_SET_VOLUME = re.compile(rf"^(?:set )?{_VOLUME}(?: to)? (?P<value>100|[1-9]?[0-9])\s*%?(?: karo| kar do| set karo)?$")
_SET_BRIGHT = re.compile(r"^(?:set )?(?:brightness|screen brightness)(?: to)? (?P<value>100|[1-9]?[0-9])"
                         r"\s*%?(?: karo| kar do| set karo)?$")


@dataclass(frozen=True)
class LocalResolution:
    tool: str
    args: dict
    source: str = "local"
    candidates: tuple[str, ...] = ()

    @property
    def call(self) -> tuple[str, dict]:
        return self.tool, self.args


class LocalFirstRouter:
    def __init__(self, resolver: CandidateResolver | None = None) -> None:
        self.resolver = resolver or CandidateResolver()

    # -- helpers ---------------------------------------------------------
    @staticmethod
    def _clean(text: str) -> str:
        value = normalize_utterance(text)
        value = re.sub(r"^(?:please|pls)\s+", "", value)
        value = re.sub(r",?\s+(?:please|pls)$", "", value)
        return _BARE_NOISE.sub("", value).strip(" ,!?.")

    def _app(self, target: str) -> str | None:
        target = target.strip(" .!?,")
        if not target or len(target.split()) > 4:
            return None
        if set(target.split()) & _STOPWORDS:
            return None
        if target in KNOWN_APPS:
            return target
        return self.resolver.app(target)

    # -- resolution ------------------------------------------------------
    def resolve(self, text: str) -> LocalResolution | None:
        raw = (text or "").strip()
        if not raw:
            return None
        command = self._clean(raw)
        if not command:
            return None

        # Exact deterministic vocabulary first.
        if command in _STATUS:
            return LocalResolution("runtime_status", {}, "status")
        if command in _SYSTEM_STATUS:
            return LocalResolution("system_status", {}, "status")
        if command in _CAMERA_OFF:
            return LocalResolution("close_camera", {}, "camera")
        if command in _CAMERA_ON:
            return LocalResolution("vision_start", {}, "camera")
        if command in _WINDOWS:
            return LocalResolution("window_manager", {"action": "list"}, "window")
        if command in _GESTURE:
            return LocalResolution("gesture_mouse", {"action": _GESTURE[command]}, "gesture")
        if command in _MEDIA:
            return LocalResolution("computer_settings", {"action": _MEDIA[command]}, "media")
        if command in _KEYS:
            return LocalResolution("computer_settings", {"action": _KEYS[command]}, "keyboard")

        mute = re.fullmatch(rf"(mute|unmute)\s+{_VOLUME}|{_VOLUME}\s+(mute|unmute)", command)
        if mute:
            muted = "on" if "unmute" not in command else "off"
            return LocalResolution("hardware_control", {"action": "mute", "mode": muted}, "volume")
        if command in {"mute volume", "mute sound", "awaaz band karo", "aawaz band karo"}:
            return LocalResolution("hardware_control", {"action": "mute", "mode": "on"}, "volume")
        if command in {"unmute volume", "unmute sound", "awaaz chalu karo", "aawaz chalu karo"}:
            return LocalResolution("hardware_control", {"action": "mute", "mode": "off"}, "volume")
        if command in {"volume up", "volume badhao", "increase volume", "awaaz badhao", "sound up"}:
            return LocalResolution("computer_settings", {"action": "volume_up"}, "volume")
        if command in {"volume down", "volume kam karo", "decrease volume", "awaaz kam karo", "sound down"}:
            return LocalResolution("computer_settings", {"action": "volume_down"}, "volume")
        if command in {"brightness up", "increase brightness", "brightness badhao"}:
            return LocalResolution("computer_settings", {"action": "brightness_up"}, "brightness")
        if command in {"brightness down", "decrease brightness", "brightness kam karo"}:
            return LocalResolution("computer_settings", {"action": "brightness_down"}, "brightness")

        match = _SET_VOLUME.fullmatch(command)
        if match:
            return LocalResolution("computer_settings",
                                   {"action": "volume_set", "value": match.group("value")}, "volume")
        match = _SET_BRIGHT.fullmatch(command)
        if match:
            return LocalResolution("computer_settings",
                                   {"action": "brightness_set", "value": int(match.group("value"))}, "brightness")

        match = _FIND_FOLDER.fullmatch(command)
        if match:
            return LocalResolution("file_controller",
                                   {"action": "find", "name": match.group("name"), "path": match.group("path")},
                                   "file")
        match = _LIST_FOLDER.fullmatch(command)
        if match:
            return LocalResolution("file_controller", {"action": "list", "path": match.group("folder")}, "file")

        # Window management of a named app.
        window = re.fullmatch(r"(minimize|maximize|restore|close|focus|switch to)\s+(?P<app>.+)", command)
        if window:
            action = {"focus": "focus", "switch to": "switch"}.get(window.group(1), window.group(1))
            target = window.group("app").strip()
            if target:
                return LocalResolution("window_manager", {"action": action, "app": target}, "window")

        # Launching an application or opening a site.
        target = None
        match = _OPEN_LEAD.fullmatch(command) or _OPEN_TAIL.fullmatch(command)
        if match:
            target = match.group("target").strip(" .!?,")
        if target:
            site = self.resolver.site(target)
            if site:
                name, url = site
                browser = None
                browser_match = re.search(r"\b(?:in|with|using)\s+(chrome|edge|firefox|brave|opera)$", target)
                if browser_match:
                    browser = browser_match.group(1)
                return LocalResolution("open_app",
                                       {"app_name": "browser", "url": url, **({"browser": browser} if browser else {})},
                                       "site", (name,))
            app = self._app(target)
            if app:
                return LocalResolution("open_app", {"app_name": app}, "app", (app,))

        # "go to <domain>" is deterministic browser navigation.
        goto = re.fullmatch(r"(?:go to|visit)\s+(?P<url>[a-z0-9][a-z0-9.-]{2,80}\.[a-z]{2,10})", command)
        if goto:
            return LocalResolution("browser_control", {"action": "go_to", "url": goto.group("url")}, "browser")
        return None

    def explain(self) -> str:
        return ("Local commands: open/launch apps and known sites, volume and brightness, media keys, "
                "window list/minimize/maximize/close/focus, camera on/off, gesture mouse on/off, "
                "clipboard keys, folder listing and file search, runtime and system status.")


LOCAL_FIRST = LocalFirstRouter()
