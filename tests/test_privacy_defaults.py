"""Privacy defaults: the camera and gesture mouse must stay off at startup."""
from unittest.mock import Mock


def test_startup_does_not_touch_the_camera_or_enable_gestures(monkeypatch):
    from actions.camera_source import CAMERA
    from main import MarkLive

    subscribed = []
    monkeypatch.setattr(CAMERA, "subscribe", lambda *a, **k: subscribed.append(a))

    live = MarkLive(Mock())
    live._start_default_camera_features()

    assert subscribed == []
    assert live.gesture_mouse._enabled is False


def test_gesture_tool_documents_that_it_is_off_by_default():
    from main import TOOL_DECLARATIONS

    declaration = next(item for item in TOOL_DECLARATIONS if item["name"] == "gesture_mouse")
    description = declaration["description"].lower()
    assert "off at startup" in description
    assert "enabled at startup" not in description


def test_camera_and_gesture_have_explicit_local_commands():
    from core.intent import match_local_command

    assert match_local_command("camera off") == ("close_camera", {})
    assert match_local_command("camera on") == ("vision_start", {})
    assert match_local_command("enable gesture mouse") == (
        "gesture_mouse", {"action": "enable"})
    assert match_local_command("disable gesture mouse") == (
        "gesture_mouse", {"action": "disable"})
