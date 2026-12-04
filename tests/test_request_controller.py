import pytest

from core import verify
from core.decision.context import ApplicationContext
from core.decision.controller import RequestController
from core.decision.schema import ActionCall, Decision, IntentCategory, PlanStep, TaskState
from core.decision.tasks import TaskStore

DECLARATIONS = [
    {"name": "open_app", "description": "Open an app or site.",
     "parameters": {"type": "OBJECT", "properties": {
         "app_name": {"type": "STRING"}, "url": {"type": "STRING"}}, "required": ["app_name"]}},
    {"name": "excel", "description": "Actions: create, write, recalculate",
     "parameters": {"type": "OBJECT", "properties": {
         "action": {"type": "STRING"}, "path": {"type": "STRING"}}, "required": ["action"]}},
    {"name": "browser_control", "description": "Browser control.",
     "parameters": {"type": "OBJECT", "properties": {
         "action": {"type": "STRING", "enum": ["go_to", "search"]},
         "url": {"type": "STRING"}, "query": {"type": "STRING"}}, "required": ["action"]}},
]


@pytest.fixture(autouse=True)
def no_os_verification(monkeypatch):
    monkeypatch.setattr(verify, "default_deps", lambda dispatch=None: verify.Deps(dispatch=dispatch))
    monkeypatch.setattr(verify, "verify_step",
                        lambda *a, **k: verify.Verdict(verify.PASS, "test", "assumed"))


class FakeEngine:
    def __init__(self, decision=None, *, error=None, available=True):
        self.decision = decision
        self.error = error
        self.available_flag = available
        self.calls = []

    def available(self):
        return self.available_flag

    def decide(self, request, **kwargs):
        self.calls.append(request)
        if self.error is not None:
            raise self.error
        return self.decision


def make(engine=None, chat=None, application=None):
    recorder = {}

    def factory(registry, candidates):
        recorder["registry"] = registry
        recorder["engine"] = engine or FakeEngine(error=AssertionError("engine must not run"))
        return recorder["engine"]

    controller = RequestController(
        engine_factory=factory,
        chat=chat or (lambda *a, **k: {"content": "I'm doing great, sir!"}),
        application=application or ApplicationContext(),
        tasks=TaskStore(),
    )
    return controller, recorder


def dispatch_recorder(result="[DONE] Opened Notepad."):
    calls = []

    def dispatch(tool, args):
        calls.append((tool, args))
        return result

    return dispatch, calls


def test_greeting_is_conversational_and_never_touches_the_planner():
    controller, recorder = make()
    dispatch, calls = dispatch_recorder()
    result = controller.handle("hy mark how are you", dispatch=dispatch,
                               declarations=DECLARATIONS)
    assert result.status == TaskState.COMPLETED
    assert result.text == "I'm doing great, sir!"
    assert result.api_requests == 1
    assert calls == []
    assert "engine" not in recorder
    for banned in ("RESULT", "DONE", "PARTIAL", "NOT DONE"):
        assert banned not in result.text.upper()


def test_conversation_cannot_leak_execution_wrappers():
    controller, _ = make(chat=lambda *a, **k: {
        "content": "RESULT: PARTIAL\nNOT DONE: I am doing great! How are you?"})
    result = controller.handle("how are you", dispatch=lambda *a: "unused",
                               declarations=DECLARATIONS)
    assert result.text == "I am doing great! How are you?"
    assert "RESULT" not in result.text and "NOT DONE" not in result.text


def test_local_application_launch_makes_zero_api_calls():
    controller, recorder = make()
    dispatch, calls = dispatch_recorder()
    result = controller.handle("open notepad", dispatch=dispatch, declarations=DECLARATIONS)
    assert result.status == TaskState.COMPLETED
    assert result.api_requests == 0
    assert calls == [("open_app", {"app_name": "notepad"})]
    assert recorder == {}
    assert controller.counters["local"] == 1
    assert "Done" in result.text


def test_local_volume_control_makes_zero_api_calls():
    controller, _ = make()
    dispatch, calls = dispatch_recorder("[DONE] Volume increased.")
    result = controller.handle("volume up", dispatch=dispatch, declarations=DECLARATIONS)
    assert result.api_requests == 0
    assert calls[0][1] == {"action": "volume_up"}
    assert result.status == TaskState.COMPLETED


def test_structured_action_uses_exactly_one_decision_request():
    decision = Decision(intent=IntentCategory.DIRECT_ACTION,
                        action=ActionCall(tool="open_app", arguments={"app_name": "chrome"}))
    controller, recorder = make(engine=FakeEngine(decision))
    dispatch, calls = dispatch_recorder("[DONE] Opened Chrome.")
    result = controller.handle("launch the web browser chrome please", dispatch=dispatch,
                               declarations=DECLARATIONS)
    assert result.api_requests == 1
    assert len(recorder["engine"].calls) == 1
    assert calls == [("open_app", {"app_name": "chrome"})]
    assert result.status == TaskState.COMPLETED


def test_unregistered_action_is_rejected_without_dispatch():
    from core.decision.schema import DecisionError

    controller, _ = make(engine=FakeEngine(error=DecisionError("unregistered action 'hack'")))
    dispatch, calls = dispatch_recorder()
    result = controller.handle("install vlc on my pc", dispatch=dispatch,
                               declarations=DECLARATIONS)
    assert result.status == TaskState.FAILED
    assert calls == []
    assert "rephrase" in result.text.lower() or "couldn't" in result.text.lower()


def test_clarification_request_never_dispatches():
    decision = Decision(intent=IntentCategory.CLARIFICATION, needs_clarification=True,
                        clarification="Which folder should I use?")
    controller, _ = make(engine=FakeEngine(decision))
    dispatch, calls = dispatch_recorder()
    result = controller.handle("delete that file", dispatch=dispatch,
                               declarations=DECLARATIONS)
    assert calls == []
    assert result.status == TaskState.PARTIAL
    assert result.clarification == "Which folder should I use?"
    assert result.text == "Which folder should I use?"


def test_engine_unavailable_fails_closed_without_dispatch():
    controller, _ = make(engine=FakeEngine(available=False))
    dispatch, calls = dispatch_recorder()
    result = controller.handle("delete that file", dispatch=dispatch,
                               declarations=DECLARATIONS)
    assert result.status == TaskState.FAILED
    assert calls == []
    assert "Gemini" in result.text


def test_compound_plan_executes_in_order_through_the_executor():
    decision = Decision(intent=IntentCategory.COMPOUND_ACTION, plan=[
        PlanStep(id="create", tool="excel", arguments={"action": "create", "path": "marks.xlsx"}),
        PlanStep(id="fill", tool="excel", arguments={"action": "write", "path": "marks.xlsx"},
                 depends_on=["create"]),
    ])
    controller, _ = make(engine=FakeEngine(decision))
    dispatch, calls = dispatch_recorder("[DONE] ok")
    result = controller.handle("make an excel file and fill it", dispatch=dispatch,
                               declarations=DECLARATIONS)
    assert result.status == TaskState.COMPLETED
    assert [call[1]["action"] for call in calls] == ["create", "write"]
    assert result.api_requests == 1


def test_cancellation_is_terminal_and_dispatches_nothing():
    controller, _ = make()
    dispatch, calls = dispatch_recorder()
    result = controller.handle("open notepad", dispatch=dispatch,
                               declarations=DECLARATIONS, cancelled=lambda: True)
    assert result.status == TaskState.CANCELLED
    assert calls == []
    record = controller.tasks.recent(1)[-1]
    assert record["state"] == "cancelled"


def test_unverified_action_is_reported_as_unconfirmed(monkeypatch):
    monkeypatch.setattr(verify, "verify_step",
                        lambda *a, **k: verify.Verdict(verify.SKIP, "none", "no check"))
    controller, _ = make()
    result = controller.handle("open notepad", dispatch=lambda *a: "[DONE] opened",
                               declarations=DECLARATIONS)
    assert result.status == TaskState.PARTIAL
    assert "confirm" in result.text.lower()
    assert "done" not in result.text.lower()


def test_every_request_ends_in_a_terminal_state():
    controller, _ = make()
    controller.handle("open notepad", dispatch=lambda *a: "[DONE] ok",
                      declarations=DECLARATIONS)
    controller.handle("how are you", dispatch=lambda *a: "unused",
                      declarations=DECLARATIONS)
    for record in controller.tasks.recent():
        assert record["state"] in {"completed", "partial", "failed", "cancelled"}


def test_unexpected_dispatch_crash_is_reported_not_raised():
    controller, _ = make()

    def explode(tool, args):
        raise RuntimeError("boom")

    result = controller.handle("open notepad", dispatch=explode, declarations=DECLARATIONS)
    assert result.status == TaskState.FAILED
    assert result.text and "RESULT" not in result.text


def test_application_aware_followup_uses_real_previous_results():
    application = ApplicationContext()
    application.observe("browser_control", {"action": "search"},
                        "Opened: https://www.youtube.com/results?search_query=arijit",
                        candidates=("https://youtu.be/one", "https://youtu.be/two"))
    controller, _ = make(application=application)
    dispatch, calls = dispatch_recorder("[DONE] Opened: https://youtu.be/two")
    result = controller.handle("play the second video", dispatch=dispatch,
                               declarations=DECLARATIONS)
    assert result.api_requests == 0
    assert calls == [("browser_control", {"action": "go_to", "url": "https://youtu.be/two"})]
    assert result.status == TaskState.COMPLETED


def test_followup_without_results_does_not_guess():
    controller, _ = make(engine=FakeEngine(error=AssertionError("no engine configured")))
    dispatch, calls = dispatch_recorder()
    controller.handle("play the second video", dispatch=dispatch, declarations=DECLARATIONS)
    assert calls == []
