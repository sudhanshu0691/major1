"""Exercise desktop adapters without operating the user's desktop."""
import asyncio
import concurrent.futures
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from actions import browser_control as browser
from actions import computer_settings as settings
from actions import vision_assistant


@pytest.fixture
def audio_endpoint(monkeypatch):
    endpoint = Mock()
    state = {"volume": 0.7, "muted": False}
    endpoint.SetMasterVolumeLevelScalar.side_effect = lambda value, _: state.update(volume=value)
    endpoint.GetMasterVolumeLevelScalar.side_effect = lambda: state["volume"]
    endpoint.SetMute.side_effect = lambda value, _: state.update(muted=bool(value))
    endpoint.GetMute.side_effect = lambda: state["muted"]
    com = SimpleNamespace(CLSCTX_ALL=23, CoInitialize=Mock(), CoUninitialize=Mock())
    monkeypatch.setitem(sys.modules, "comtypes", com)
    monkeypatch.setitem(sys.modules, "pycaw.pycaw", SimpleNamespace(
        AudioUtilities=SimpleNamespace(GetSpeakers=lambda: SimpleNamespace(EndpointVolume=endpoint)),
        IAudioEndpointVolume=object(),
    ))
    monkeypatch.setattr(settings, "_OS", "Windows")
    monkeypatch.setattr(settings, "_PYAUTOGUI", False)
    return endpoint, state, com


def test_zero_volume_is_applied_with_current_pycaw_and_confirmed(audio_endpoint):
    endpoint, state, com = audio_endpoint
    result = settings.computer_settings({"action": "volume_set", "value": 0})
    assert result.startswith("[DONE]") and "0%" in result
    assert state["volume"] == 0
    endpoint.SetMasterVolumeLevelScalar.assert_called_once_with(0.0, None)
    com.CoInitialize.assert_called_once()
    com.CoUninitialize.assert_called_once()


def test_unconfirmed_volume_change_reports_failure(audio_endpoint):
    endpoint, _, com = audio_endpoint
    endpoint.GetMasterVolumeLevelScalar.side_effect = lambda: 0.7
    result = settings.computer_settings({"action": "volume_set", "value": 0})
    assert "Could not set volume" in result and "Windows reports 70%" in result
    com.CoUninitialize.assert_called_once()


def test_mute_and_unmute_are_idempotent(audio_endpoint):
    _, state, _ = audio_endpoint
    for action, expected in [("mute", True), ("mute", True), ("unmute", False), ("unmute", False)]:
        assert settings.computer_settings({"action": action}).startswith("[DONE]")
        assert state["muted"] is expected


def test_zero_brightness_is_not_replaced_with_fifty(monkeypatch):
    setter = Mock()
    monkeypatch.setattr(settings, "brightness_set", setter)
    monkeypatch.setattr(settings, "_PYAUTOGUI", False)
    assert "0%" in settings.computer_settings({"action": "brightness_set", "value": 0})
    setter.assert_called_once_with(0)


def test_vision_error_preserves_original_failure(monkeypatch):
    monkeypatch.setattr(vision_assistant.llm, "generate", Mock(side_effect=RuntimeError("provider unavailable")))
    assert "provider unavailable" in vision_assistant.analyze_image(b"image", "describe")


def test_browser_initialization_failure_reaches_caller(monkeypatch):
    monkeypatch.setattr(browser, "_resolve_browser", lambda _: {})
    session = browser._BrowserSession("chrome")
    session._async_init = AsyncMock(side_effect=RuntimeError("driver unavailable"))
    with pytest.raises(RuntimeError, match="driver unavailable"):
        session.start()
    session._thread.join(timeout=2)
    assert not session._thread.is_alive()
    assert session._loop.is_closed()


def test_browser_timeout_cancels_pending_action_and_close_stops_thread(monkeypatch):
    monkeypatch.setattr(browser, "_resolve_browser", lambda _: {})
    session = browser._BrowserSession("chrome")
    session._async_init = AsyncMock()
    cancelled = threading.Event()

    async def pending_action():
        try:
            await asyncio.sleep(30)
        finally:
            cancelled.set()

    session.start()
    try:
        with pytest.raises(concurrent.futures.TimeoutError):
            session.run(pending_action(), timeout=0.05)
        assert cancelled.wait(2)
    finally:
        session.close()
    assert not session._thread.is_alive()
    assert session._loop.is_closed()


def test_failed_navigation_does_not_claim_previous_page_opened(monkeypatch):
    monkeypatch.setattr(browser, "_resolve_browser", lambda _: {})
    session = browser._BrowserSession("chrome")
    page = SimpleNamespace(url="https://old.example", goto=AsyncMock(side_effect=RuntimeError("navigation failed")))
    session._get_page = AsyncMock(return_value=page)
    result = asyncio.run(session.go_to("https://requested.example"))
    assert result.startswith("[FAILED]") and "navigation failed" in result


def test_failed_page_resume_blocks_dependent_click(monkeypatch):
    session = SimpleNamespace(run=Mock(return_value="[FAILED] offline"), go_to=Mock(return_value="navigation"), click=Mock())
    registry = SimpleNamespace(get=lambda _: session, pop_native_url=lambda: "https://example.com", note_native_url=Mock())
    monkeypatch.setattr(browser, "_registry", registry)
    assert browser.browser_control({"action": "click", "text": "Submit"}).startswith("[UNVERIFIED]")
    session.click.assert_not_called()
    registry.note_native_url.assert_called_once_with("https://example.com")


def test_unknown_browser_command_does_not_launch_automation(monkeypatch):
    registry = Mock()
    monkeypatch.setattr(browser, "_registry", registry)
    assert browser.browser_control({"action": "invalid"}).startswith("[FAILED]")
    registry.get.assert_not_called()


def test_search_query_preserves_ampersands_and_unicode(monkeypatch):
    monkeypatch.setattr(browser, "_registry", SimpleNamespace(has=lambda _: False, note_native_url=Mock()))
    opener = Mock(return_value="Opened browser")
    monkeypatch.setattr(browser, "_open_native", opener)
    browser.browser_control({"action": "search", "query": "R&D + C++"})
    assert opener.call_args.args[0].endswith("R%26D+%2B+C%2B%2B")


def test_browser_close_accepts_same_alias_as_open():
    registry = browser._SessionRegistry()
    session = Mock()
    registry._sessions["chrome"] = session
    registry._active_browser = "chrome"
    registry.close_one("google chrome")
    session.close.assert_called_once()
    assert not registry.has()
