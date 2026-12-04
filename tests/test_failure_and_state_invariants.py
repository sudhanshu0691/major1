"""Task-store invariants and provider-failure handling."""
import pytest

from core.decision.controller import RequestController
from core.decision.engine import DecisionUnavailable
from core.decision.schema import TaskState
from core.decision.tasks import TaskStore


def test_task_store_reaches_terminal_state_and_ignores_late_transitions():
    store = TaskStore()
    record = store.begin("typed")
    store.transition(record.id, TaskState.EXECUTING)
    store.finish(record.id, TaskState.COMPLETED, "done")
    assert store.get(record.id).state == TaskState.COMPLETED
    store.transition(record.id, TaskState.EXECUTING)
    assert store.get(record.id).state == TaskState.COMPLETED
    assert store.active() == []


def test_task_store_requires_a_terminal_state_to_finish():
    store = TaskStore()
    record = store.begin()
    with pytest.raises(ValueError):
        store.finish(record.id, TaskState.EXECUTING)


class FailingEngine:
    def __init__(self, error):
        self.error = error

    def available(self):
        return True

    def decide(self, *_a, **_k):
        raise self.error


@pytest.mark.parametrize("error", [
    DecisionUnavailable("Gemini quota exhausted (HTTP 429)"),
    DecisionUnavailable("Gemini request timed out"),
    RuntimeError("malformed provider payload"),
])
def test_provider_failure_clears_the_working_state_without_dispatch(error):
    dispatched = []
    controller = RequestController(engine_factory=lambda registry, candidates: FailingEngine(error))
    result = controller.handle("install vlc on my pc",
                               dispatch=lambda tool, args: dispatched.append(tool) or "[DONE]",
                               declarations=[{"name": "open_app", "description": "open",
                                              "parameters": {"type": "OBJECT", "properties": {}}}])
    assert result.status == TaskState.FAILED
    assert dispatched == []
    assert result.text and "RESULT" not in result.text.upper()
    assert controller.tasks.recent(1)[-1]["state"] == "failed"


def test_cancelled_request_is_terminal_in_the_store():
    controller = RequestController()
    result = controller.handle("volume up", dispatch=lambda *a: "[DONE] ok",
                               declarations=[], cancelled=lambda: True)
    assert result.status == TaskState.CANCELLED
    assert controller.tasks.recent(1)[-1]["state"] == "cancelled"


def test_voice_and_typed_channels_share_local_resolution(monkeypatch):
    from core import verify

    monkeypatch.setattr(verify, "default_deps", lambda dispatch=None: verify.Deps(dispatch=dispatch))
    monkeypatch.setattr(verify, "verify_step",
                        lambda *a, **k: verify.Verdict(verify.PASS, "test", "assumed"))
    calls = []

    def dispatch(tool, args):
        calls.append((tool, args))
        return "[DONE] Volume increased."

    controller = RequestController()
    typed = controller.handle("volume up", dispatch=dispatch, declarations=[], channel="typed")
    voice = controller.handle("volume up", dispatch=dispatch, declarations=[], channel="voice")
    assert typed.api_requests == voice.api_requests == 0
    assert [call[1] for call in calls] == [{"action": "volume_up"}] * 2
    assert typed.status == voice.status == TaskState.COMPLETED
