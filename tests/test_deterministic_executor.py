import json

import pytest

from core import verify
from core.decision.executor import DeterministicExecutor
from core.decision.planner import ExecutionPlan, PlanStep
from core.decision.schema import IntentCategory, TaskState
from core.tool_registry import ToolSpec, build_registry


DECLARATIONS = [
    {"name": "web_search", "description": "Search the web.",
     "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}},
                    "required": ["query"]}},
    {"name": "open_app", "description": "Open an app or site.",
     "parameters": {"type": "OBJECT", "properties": {
         "app_name": {"type": "STRING"}, "url": {"type": "STRING"}}, "required": ["app_name"]}},
    {"name": "excel", "description": "Actions: create, write, recalculate",
     "parameters": {"type": "OBJECT", "properties": {
         "action": {"type": "STRING"}, "path": {"type": "STRING"}, "content": {"type": "STRING"}},
         "required": ["action"]}},
]


@pytest.fixture(autouse=True)
def no_os_verification(monkeypatch):
    monkeypatch.setattr(verify, "default_deps", lambda dispatch=None: verify.Deps(dispatch=dispatch))
    monkeypatch.setattr(verify, "verify_step",
                        lambda *a, **k: verify.Verdict(verify.PASS, "test", "assumed"))


def plan(*steps, deadline=180.0):
    return ExecutionPlan(IntentCategory.COMPOUND_ACTION, tuple(steps), deadline)


def step(step_id, tool, arguments, depends_on=(), verify_step=True):
    return PlanStep(id=step_id, tool=tool, arguments=arguments,
                    depends_on=list(depends_on), verify=verify_step)


def test_dependent_arguments_use_real_previous_output():
    calls = []

    def dispatch(tool, args):
        calls.append((tool, args))
        if tool == "web_search":
            return json.dumps({"result": "https://example.com/report"})
        return "[DONE] wrote file"

    executor = DeterministicExecutor(build_registry(DECLARATIONS), dispatch)
    outcome = executor.execute(plan(
        step("search", "web_search", {"query": "report"}),
        step("write", "excel", {"action": "write", "path": "{{search.result}}"},
             depends_on=["search"]),
    ))
    assert outcome.status == TaskState.COMPLETED
    assert calls[1][1]["path"] == "https://example.com/report"
    assert [item.status for item in outcome.steps] == ["DONE", "DONE"]


def test_unresolved_reference_fails_without_dispatching():
    calls = []
    executor = DeterministicExecutor(build_registry(DECLARATIONS),
                                     lambda tool, args: calls.append(tool) or "[DONE]")
    outcome = executor.execute(plan(
        step("write", "excel", {"action": "write", "path": "{{missing.result}}"}),))
    assert outcome.status == TaskState.FAILED
    assert "no result yet" in outcome.steps[0].message
    assert calls == []


def test_duplicate_side_effect_is_never_executed_twice():
    calls = []

    def dispatch(tool, args):
        calls.append(tool)
        return "[DONE] ok"

    executor = DeterministicExecutor(build_registry(DECLARATIONS), dispatch)
    outcome = executor.execute(plan(
        step("a", "excel", {"action": "create", "path": "a.xlsx"}),
        step("b", "excel", {"action": "create", "path": "a.xlsx"}),
    ))
    assert calls == ["excel"]
    assert [item.status for item in outcome.steps] == ["DONE", "SKIPPED"]


def test_failure_stops_dependents_and_replans_independent_tail_once():
    calls = []

    def dispatch(tool, args):
        calls.append(args.get("path") or tool)
        if args.get("path") == "bad.xlsx":
            return "[FAILED] permission denied"
        return "[DONE] ok"

    executor = DeterministicExecutor(build_registry(DECLARATIONS), dispatch, max_replans=1)
    outcome = executor.execute(plan(
        step("a", "excel", {"action": "create", "path": "bad.xlsx"}),
        step("b", "excel", {"action": "write", "path": "depends.xlsx"}, depends_on=["a"]),
        step("c", "excel", {"action": "create", "path": "independent.xlsx"}),
    ))
    assert outcome.status == TaskState.PARTIAL
    assert "bad.xlsx" in calls and "independent.xlsx" in calls
    assert "depends.xlsx" not in calls
    assert outcome.replans == 1


def test_second_failure_does_not_replan_again():
    executor = DeterministicExecutor(build_registry(DECLARATIONS),
                                     lambda tool, args: "[FAILED] nope", max_replans=1)
    outcome = executor.execute(plan(
        step("a", "excel", {"action": "create", "path": "a"}),
        step("b", "excel", {"action": "create", "path": "b"}),
        step("c", "excel", {"action": "create", "path": "c"}),
    ))
    assert outcome.replans <= 1
    assert outcome.status == TaskState.FAILED


def test_read_only_step_retries_a_transient_failure_but_a_write_does_not():
    attempts = {"web_search": 0, "open_app": 0}

    def dispatch(tool, args):
        attempts[tool] += 1
        if tool == "web_search" and attempts[tool] == 1:
            return "[FAILED] timeout"
        if tool == "open_app" and attempts[tool] == 1:
            return "[FAILED] timeout"
        return "[DONE] ok"

    executor = DeterministicExecutor(build_registry(DECLARATIONS), dispatch)
    search = executor.run("web_search", {"query": "x"})
    assert search.status == TaskState.COMPLETED
    assert attempts["web_search"] == 2
    opened = executor.run("open_app", {"app_name": "notepad"})
    assert opened.status == TaskState.FAILED
    assert attempts["open_app"] == 1


def test_independent_verification_can_downgrade_a_done(monkeypatch):
    monkeypatch.setattr(verify, "verify_step",
                        lambda *a, **k: verify.Verdict(verify.FAIL, "screen", "window missing"))
    executor = DeterministicExecutor(build_registry(DECLARATIONS),
                                     lambda tool, args: "[DONE] opened")
    outcome = executor.run("open_app", {"app_name": "notepad"})
    assert outcome.status == TaskState.FAILED
    assert "verification" in outcome.steps[0].message.lower()


def test_timeout_is_bounded_and_reported(monkeypatch):
    import time

    registry = build_registry(DECLARATIONS)
    registry.register(ToolSpec(name="slow_tool", description="slow", parameters={
        "type": "OBJECT", "properties": {}}, timeout_s=0.05))
    executor = DeterministicExecutor(registry, lambda tool, args: time.sleep(2) or "[DONE]")
    started = time.monotonic()
    outcome = executor.run("slow_tool", {})
    assert time.monotonic() - started < 1.5
    assert outcome.status != TaskState.COMPLETED
    assert "timed out" in outcome.steps[0].message


def test_cancellation_reaches_every_remaining_step():
    calls = []
    executor = DeterministicExecutor(build_registry(DECLARATIONS),
                                     lambda tool, args: calls.append(tool) or "[DONE]")
    outcome = executor.execute(plan(
        step("a", "excel", {"action": "create", "path": "a"}),
        step("b", "excel", {"action": "create", "path": "b"}),
    ), cancelled=lambda: True)
    assert outcome.status == TaskState.CANCELLED
    assert calls == []
