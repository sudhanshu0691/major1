import pytest

from core.decision.candidates import CandidateResolver
from core.decision.local_first import LocalFirstRouter
from core.intent import match_local_command

APPS = ["Notepad", "Google Chrome", "Microsoft Edge", "Spotify", "Calculator"]


@pytest.fixture
def router():
    return LocalFirstRouter(CandidateResolver(apps=lambda: APPS, windows=lambda: [], folders=lambda: []))


@pytest.mark.parametrize(("text", "tool", "args"), [
    ("open Chrome", "open_app", {"app_name": "chrome"}),
    ("launch notepad", "open_app", {"app_name": "notepad"}),
    ("Notepad kholo", "open_app", {"app_name": "notepad"}),
    ("notepad open karo", "open_app", {"app_name": "notepad"}),
    ("open YouTube", "open_app", {"app_name": "browser", "url": "https://www.youtube.com/"}),
    ("volume up", "computer_settings", {"action": "volume_up"}),
    ("volume badhao", "computer_settings", {"action": "volume_up"}),
    ("volume 40", "computer_settings", {"action": "volume_set", "value": "40"}),
    ("brightness 30 karo", "computer_settings", {"action": "brightness_set", "value": 30}),
    ("mute sound", "hardware_control", {"action": "mute", "mode": "on"}),
    ("pause music", "computer_settings", {"action": "media_play_pause"}),
    ("next track", "computer_settings", {"action": "media_next"}),
    ("camera off karo", "close_camera", {}),
    ("close camera", "close_camera", {}),
    ("enable hand gesture mouse", "gesture_mouse", {"action": "enable"}),
    ("disable gesture mouse", "gesture_mouse", {"action": "disable"}),
    ("list windows", "window_manager", {"action": "list"}),
    ("minimize chrome", "window_manager", {"action": "minimize", "app": "chrome"}),
    ("list downloads", "file_controller", {"action": "list", "path": "downloads"}),
    ("copy", "computer_settings", {"action": "copy"}),
    ("status", "runtime_status", {}),
])
def test_deterministic_commands_resolve_without_a_provider(router, text, tool, args):
    resolution = router.resolve(text)
    assert resolution is not None, text
    assert (resolution.tool, resolution.args) == (tool, args)


@pytest.mark.parametrize("text", [
    "what is the capital of France",
    "write a Python function that sorts a list",
    "search for Arijit Singh on YouTube",
    "play the second video",
    "open source is a good model",
    "make me feel better",
    "how are you",
    "why is the sky blue",
    "tell me about black holes",
    "open",
])
def test_ambiguous_or_conversational_input_is_never_guessed(router, text):
    assert router.resolve(text) is None


def test_unknown_application_is_not_invented(router):
    assert router.resolve("open zzzz-nonexistent-app") is None


def test_match_local_command_uses_the_same_router():
    assert match_local_command("open Chrome") == ("open_app", {"app_name": "chrome"})
    assert match_local_command("camera off karo") == ("close_camera", {})
    assert match_local_command("enable hand gesture mouse") == (
        "gesture_mouse", {"action": "enable"})
    assert match_local_command("tell me a story") is None


def test_reminders_stay_deterministic():
    command = match_local_command("remind me at 9pm to call mom")
    assert command is not None and command[0] == "reminder"
    assert command[1]["time"] == "21:00"
