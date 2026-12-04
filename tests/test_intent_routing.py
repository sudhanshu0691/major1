import pytest

from core.agents import orchestrator
from core.intelligence.intent import Intent, classify_intent
from core.intent import match_local_command


@pytest.mark.parametrize("text", [
    "hi", "hy", "hi mark", "hy mark how are you", "hello mark",
    "good morning mark", "how are you", "kaise ho mark", "kya kar rahe ho",
])
def test_greetings_and_small_talk_route_to_fast_conversation(text):
    route = orchestrator.select_route(text)
    assert (route.kind, route.role, route.complexity) == ("conversation", "fast", "low")
    assert not route.requires_execution


@pytest.mark.parametrize(("text", "kind", "role"), [
    ("what can you do", "knowledge", "fast"),
    ("explain artificial intelligence", "knowledge", "fast"),
    ("write a Python program", "code", "code"),
    ("create an Excel file with marks and calculate percentages", "task", "planning"),
])
def test_non_greeting_intents_are_separated_without_defaulting_to_actions(text, kind, role):
    route = orchestrator.select_route(text)
    assert (route.kind, route.role) == (kind, role)
    assert route.requires_execution is (kind == "task")


@pytest.mark.parametrize(("text", "tool", "args"), [
    ("open Chrome", "open_app", {"app_name": "chrome"}),
    ("hi mark, open Chrome", "open_app", {"app_name": "chrome"}),
    ("camera off karo", "close_camera", {}),
    ("enable hand gesture mouse", "gesture_mouse", {"action": "enable"}),
])
def test_clear_hardware_and_app_commands_are_deterministic(text, tool, args):
    route = orchestrator.select_route(text)
    assert route.kind == "direct"
    assert route.command == (tool, args)
    assert route.requires_execution
    assert match_local_command(text) == (tool, args)


@pytest.mark.parametrize("text", [
    "hi", "hy", "hi mark", "hy mark how are you", "hello mark",
    "good morning mark", "how are you", "kaise ho mark", "kya kar rahe ho",
    "what can you do", "explain artificial intelligence", "write a Python program",
])
def test_non_execution_requests_never_enter_planner_tools_dispatch_or_verification(monkeypatch, text):
    monkeypatch.setattr(orchestrator.llm, "load_config", lambda: {})
    monkeypatch.setattr(orchestrator, "build_turn_context", lambda *a, **k: ([], ""))
    monkeypatch.setattr(orchestrator, "recall_local", lambda *a, **k: None)
    monkeypatch.setattr(orchestrator.llm, "chat_raw", lambda *a, **k: {"content": "I'm doing great, sir! How are you?"})
    monkeypatch.setattr(orchestrator.brain, "run_goal", lambda **_: pytest.fail("planner was called"))
    monkeypatch.setattr(orchestrator, "SpecialistExecutor", lambda *a, **k: pytest.fail("specialist was created"))
    monkeypatch.setattr(orchestrator.llm, "chat_tools", lambda *a, **k: pytest.fail("tools were exposed"))
    dispatch = lambda *a: pytest.fail("external dispatcher was called")
    planned = []
    result = orchestrator.MasterOrchestrator().execute(
        text, dispatch=dispatch, declarations=lambda: [],
        on_plan=lambda: planned.append(True),
    )
    assert result == "I'm doing great, sir! How are you?"
    assert not planned
    assert not any(token in result.upper() for token in ("RESULT:", "DONE:", "NOT DONE:", "PARTIAL"))


def test_contextual_ambiguous_request_uses_semantic_classifier_without_tools(monkeypatch):
    from core import llm

    calls = []
    def classify(messages, **kwargs):
        calls.append((messages, kwargs))
        return {"content": "action"}
    monkeypatch.setattr(llm, "chat_raw", classify)
    intent, _, _ = classify_intent("do that", semantic=True, context="User previously asked to open Chrome.")
    assert intent == Intent.ACTION
    assert calls and calls[0][1]["role"] == "fast"
    assert "tools" not in calls[0][1]


def test_ambiguous_classifier_failure_fails_safe_to_conversation(monkeypatch):
    from core import llm

    monkeypatch.setattr(llm, "chat_raw", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))
    route = orchestrator.select_route("that one sounds interesting")
    assert route.kind == "conversation"
    assert not route.requires_execution


def test_conversation_reply_never_exposes_execution_report_wrappers(monkeypatch):
    monkeypatch.setattr(orchestrator.llm, "load_config", lambda: {})
    monkeypatch.setattr(orchestrator, "build_turn_context", lambda *a, **k: ([], ""))
    monkeypatch.setattr(orchestrator, "recall_local", lambda *a, **k: None)
    monkeypatch.setattr(orchestrator.llm, "chat_raw", lambda *a, **k: {
        "content": "RESULT: PARTIAL\nNOT DONE: I am doing great! How are you?",
    })
    route = orchestrator.select_route("how are you")
    result = orchestrator.MasterOrchestrator().execute(
        "how are you", dispatch=lambda *a: pytest.fail("dispatcher was called"),
        declarations=lambda: [], route=route, history=[], context="",
    )
    assert result == "I am doing great! How are you?"
    assert not any(label in result.upper() for label in ("RESULT:", "DONE:", "PARTIAL", "NOT DONE:"))
