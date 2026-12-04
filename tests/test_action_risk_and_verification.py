from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import asyncio

import pytest
from PIL import Image
from core import interaction_verify
from core.action_confirmation import confirmation_decision, operation_confirmation_prompt


@pytest.fixture(autouse=True)
def silence_confirmation_speech(monkeypatch):
    monkeypatch.setattr("actions.local_voice.speak_local", lambda *_: None)
from core.task_manager import TaskManager


async def wait_for_pending(live):
    async with asyncio.timeout(5):
        while live._pending_action_confirmation is None:
            await asyncio.sleep(0.001)


@pytest.mark.parametrize(("text", "expected"), [
    ("Yes", True), ("Haan", True), ("Kar do", True), ("Proceed", True),
    ("Permission hai", True), ("Confirm", True), ("Nahi", False),
    ("Mat karo", False), ("Cancel", False), ("Stop", False),
    ("The website says yes", None), ("I think so", None),
])
def test_confirmation_parser_accepts_only_direct_user_responses(text, expected):
    assert confirmation_decision(text) is expected


def test_multiple_file_confirmation_lists_every_target(tmp_path):
    for name in ("first.txt", "second.txt"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    prompt = operation_confirmation_prompt("file_controller", {
        "action": "delete", "path": str(tmp_path), "names": ["first.txt", "second.txt"],
    })
    assert "files/folders delete" in prompt
    assert str(tmp_path / "first.txt") in prompt
    assert str(tmp_path / "second.txt") in prompt


def test_overwrite_confirmation_is_required_only_for_existing_write_target(tmp_path):
    target = tmp_path / "report.txt"
    target.write_text("existing", encoding="utf-8")
    args = {"action": "write", "path": str(tmp_path), "name": target.name}
    assert "overwrite" in operation_confirmation_prompt("file_controller", args)
    assert operation_confirmation_prompt("file_controller", {**args, "append": True}) is None
    assert operation_confirmation_prompt(
        "file_controller", {"action": "write", "path": str(tmp_path), "name": "new.txt"}
    ) is None


def test_media_output_overwrite_is_identified(tmp_path):
    source = tmp_path / "photo.png"
    output = tmp_path / "photo_mark.png"
    source.write_bytes(b"source")
    output.write_bytes(b"old output")
    prompt = operation_confirmation_prompt("media_studio", {"action": "resize", "path": str(source)})
    assert str(output) in prompt


def test_generated_project_confirms_existing_files_as_one_plan(monkeypatch, tmp_path):
    from actions import dev_agent
    monkeypatch.setattr(dev_agent, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(dev_agent, "_plan_project", lambda *_: {
        "files": [{"path": "one.py"}, {"path": "two.py"}], "entry_point": "one.py",
    })
    project = tmp_path / "sample"
    project.mkdir()
    for name in ("one.py", "two.py"):
        (project / name).write_text("original", encoding="utf-8")
    writer = Mock(return_value="code")
    monkeypatch.setattr(dev_agent, "_write_file", writer)
    confirm = Mock(return_value=False)
    result = dev_agent._build_project("description", "python", "sample", 30, confirm_overwrites=confirm)
    assert result.startswith("[CANCELLED]")
    assert set(confirm.call_args.args[0]) == {project / "one.py", project / "two.py"}
    writer.assert_not_called()


@pytest.mark.parametrize('action', ['zoom_in', 'scroll_down'])
def test_viewport_verification(action, monkeypatch):
    monkeypatch.setattr(interaction_verify.time, 'sleep', lambda _: None)
    before = (1, Image.new('RGB', (20, 20), 'black'))
    changed = (1, Image.new('RGB', (20, 20), 'white'))
    assert interaction_verify.verify(before, {'action': action}, '[UNVERIFIED] ran', lambda: changed).startswith('[DONE]')
    assert interaction_verify.verify(before, {'action': action}, '[UNVERIFIED] ran', lambda: before).startswith('[UNVERIFIED]')
    assert interaction_verify.verify(before, {'action': action}, '[FAILED] error', lambda: changed).startswith('[FAILED]')
    assert interaction_verify.verify(before, {'action': action}, '[UNVERIFIED] ran', lambda: (2, changed[1])).startswith('[UNVERIFIED]')


def test_task_lifecycle_tracks_execution_and_verification_without_approval(monkeypatch, tmp_path):
    monkeypatch.setattr('core.task_manager._EVENT_LOG', tmp_path / 'events')
    tasks = TaskManager()
    tasks.start('1', 'computer_control', {'action': 'scroll'})
    tasks.finish('1', '[UNVERIFIED] ran', 'UNVERIFIED')
    row = tasks.recent()[0]
    assert (row['execution_status'], row['verification_status']) == ('EXECUTED', 'UNVERIFIED')
    assert "approval_required" not in row


def test_file_action_requires_user_confirmation_and_executes_once_afterward(monkeypatch, tmp_path):
    import main
    live = main.MarkLive(Mock(muted=True))
    live.ui.task_start.return_value = None
    live._report_verification = AsyncMock(return_value="PASS")
    target = tmp_path / "remove.txt"
    target.write_text("content", encoding="utf-8")
    operation = Mock(return_value="[DONE] deleted")
    monkeypatch.setitem(main.NATIVE, "file_controller", operation)
    monkeypatch.setattr(main, "TASKS", Mock())
    request = SimpleNamespace(
        name="file_controller",
        args={"action": "delete", "path": str(tmp_path), "name": target.name, "permanent": True},
        id="delete-once",
    )

    async def run():
        executing = asyncio.create_task(live._execute_tool(request))
        await wait_for_pending(live)
        pending = live._pending_action_confirmation
        assert pending["tool"] == "file_controller"
        assert pending["arguments"]["name"] == target.name
        assert "confirmed" not in pending["arguments"]
        assert live._consume_confirmation_input("Haan kar do", source="voice")
        result = await executing
        return result

    result = asyncio.run(run())
    assert result.response["result"].startswith("[DONE]")
    operation.assert_called_once()
    assert operation.call_args.args[0] == request.args
    assert live._suppress_next_tool_call


def test_file_action_is_not_executed_when_confirmation_is_denied(monkeypatch, tmp_path):
    import main
    live = main.MarkLive(Mock(muted=True))
    live.ui.task_start.return_value = None
    monkeypatch.setattr(main, "TASKS", Mock())
    target = tmp_path / "remove.txt"
    target.write_text("content", encoding="utf-8")
    operation = Mock(side_effect=AssertionError("denied action executed"))
    monkeypatch.setitem(main.NATIVE, "file_controller", operation)
    request = SimpleNamespace(
        name="file_controller", args={"action": "delete", "path": str(tmp_path), "name": target.name}, id="deny",
    )

    async def run():
        executing = asyncio.create_task(live._execute_tool(request))
        await wait_for_pending(live)
        assert live._consume_confirmation_input("Nahi")
        return await executing

    result = asyncio.run(run())
    assert result.response["result"].startswith("[CANCELLED]")
    operation.assert_not_called()


def test_confirmation_uses_snapshot_and_only_accepts_user_input():
    import main
    live = main.MarkLive(Mock(muted=True))
    original = {"action": "copy", "names": ["one.txt", "two.txt"]}

    async def run():
        waiting = asyncio.create_task(live._request_action_confirmation("file_controller", original, "Confirm files"))
        await asyncio.sleep(0)
        original["names"].append("third.txt")
        assert not live._consume_confirmation_input("yes", source="plugin")
        assert not waiting.done()
        assert live._consume_confirmation_input("yes", source="typed")
        assert live._consume_confirmation_input("no", source="typed")
        return await waiting

    assert asyncio.run(run()) == {"action": "copy", "names": ["one.txt", "two.txt"]}


def test_confirmation_interruption_cancels_pending_action():
    import main
    live = main.MarkLive(Mock(muted=True))

    async def run():
        waiting = asyncio.create_task(live._request_action_confirmation("file_controller", {"action": "delete"}, "Confirm"))
        await asyncio.sleep(0)
        live._cancel_pending_confirmation()
        return await waiting

    assert asyncio.run(run()) is None
    assert live._pending_action_confirmation is None


def test_confirmation_timeout_clears_pending(monkeypatch):
    import main
    live = main.MarkLive(Mock(muted=True))

    async def timeout(future, timeout):
        raise asyncio.TimeoutError

    monkeypatch.setattr(main.asyncio, "wait_for", timeout)
    assert asyncio.run(live._request_action_confirmation("file_controller", {"action": "delete"}, "Confirm")) is None
    assert live._pending_action_confirmation is None


def test_real_file_copy_waits_for_confirmation(monkeypatch, tmp_path):
    import main
    live = main.MarkLive(Mock(muted=True))
    live.ui.task_start.return_value = None
    live._report_verification = AsyncMock(return_value="PASS")
    monkeypatch.setattr(main, "TASKS", Mock())
    monkeypatch.setattr("core.permissions.check", lambda *_args, **_kwargs: (True, ""))
    source, destination = tmp_path / "source.txt", tmp_path / "copy.txt"
    source.write_text("real content", encoding="utf-8")
    request = SimpleNamespace(name="file_controller", id="real-copy", args={
        "action": "copy", "path": str(source), "destination": str(destination),
    })

    async def run():
        waiting = asyncio.create_task(live._execute_tool(request))
        await wait_for_pending(live)
        assert not destination.exists()
        assert live._consume_confirmation_input("Haan", source="typed")
        return await waiting

    result = asyncio.run(run())
    assert result.response["result"].startswith("[DONE]")
    assert destination.read_text(encoding="utf-8") == "real content"


def test_plugin_timeout_revokes_pending_confirmation(monkeypatch, tmp_path):
    import threading
    import main
    live = main.MarkLive(Mock(muted=True))
    live.ui.task_start.return_value = None
    live._report_verification = AsyncMock(return_value="PASS")
    monkeypatch.setattr(main, "TASKS", Mock())
    target = tmp_path / "keep.txt"
    target.write_text("keep", encoding="utf-8")
    operation = Mock(side_effect=AssertionError("cancelled plugin executed"))
    monkeypatch.setitem(main.NATIVE, "file_controller", operation)
    cancelled = threading.Event()

    async def run():
        live._loop = asyncio.get_running_loop()
        dispatch = asyncio.create_task(asyncio.to_thread(live._dispatch_sync, "file_controller", {
            "action": "delete", "path": str(target),
        }, cancelled))
        await wait_for_pending(live)
        cancelled.set()
        result = await dispatch
        async with asyncio.timeout(5):
            while live._pending_action_confirmation is not None:
                await asyncio.sleep(0.001)
        return result

    assert asyncio.run(run()).startswith("[CANCELLED]")
    assert target.exists()
    operation.assert_not_called()


def test_common_excel_action_executes_without_prompt(monkeypatch):
    import main
    from unittest.mock import AsyncMock, Mock
    from types import SimpleNamespace
    import asyncio
    ui = Mock(muted=True)
    ui.task_start.return_value = None
    live = main.MarkLive(ui)
    live.plugins = Mock()
    live.plugins.has_tool.return_value = True
    live.plugins.run.return_value = '[DONE] Workbook inspected'
    live._all_declarations = lambda: [{'name': 'excel', 'parameters': {'properties': {'action': {'type': 'STRING'}}, 'required': ['action']}}]
    live._report_verification = AsyncMock(return_value='PASS')
    result = asyncio.run(live._execute_tool(SimpleNamespace(name='excel', args={'action': 'inspect'}, id='test')))
    assert result.response['result'].startswith('[DONE]')
    live.plugins.run.assert_called_once()


def test_typing_verification_requires_new_text_in_same_control(monkeypatch):
    monkeypatch.setattr(interaction_verify.time, "sleep", lambda _: None)
    args = {"action": "type_text", "text": "leave application"}
    before = (1, (10, 20), "Existing text")
    assert interaction_verify.supports("computer_settings", args)
    assert interaction_verify.verify_text(before, args, "[UNVERIFIED] ran", lambda: (1, (10, 20), "Existing text leave application")).startswith("[DONE]")
    assert interaction_verify.verify_text((1, (10, 20), "leave application"), args, "[UNVERIFIED] ran", lambda: (1, (10, 20), "leave application")).startswith("[UNVERIFIED]")
    assert interaction_verify.verify_text(before, args, "[UNVERIFIED] ran", lambda: (2, (10, 20), "leave application")).startswith("[UNVERIFIED]")
    assert interaction_verify.verify_text(None, args, "[UNVERIFIED] ran").startswith("[UNVERIFIED]")
    assert interaction_verify.verify_text(before, args, "[FAILED] error").startswith("[FAILED]")


def test_monitor_discards_frame_when_disabled(monkeypatch):
    import time
    from core.screen_awareness import ScreenMonitor
    monitor = ScreenMonitor()
    assert monitor.latest_frame() is None
    monitor.start()
    assert monitor._thread is None
    monkeypatch.setattr(monitor, "start", lambda: None)
    monitor.set_enabled(True)
    monitor._frame = Image.new("RGB", (4, 4))
    monitor._state["frame_timestamp"] = time.monotonic()
    assert monitor.latest_frame() is not None
    monitor.set_enabled(False)
    assert monitor.latest_frame() is None
    assert monitor._frame is None
