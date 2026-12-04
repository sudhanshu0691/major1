"""Compatibility entry points for the single request controller.

``execute_turn`` keeps returning a string for older callers.  New callers use
``execute_turn_result`` to get the terminal task state and the execution
evidence, which is what the dashboard needs to leave its Working state.
"""
from __future__ import annotations

from core.decision.controller import RequestController
from core.decision.schema import TaskState, TurnResult

_CONTROLLER: RequestController | None = None
_VERIFICATION = {
    TaskState.COMPLETED: "PASS",
    TaskState.FAILED: "FAIL",
    TaskState.CANCELLED: "FAIL",
}


def controller() -> RequestController:
    global _CONTROLLER
    if _CONTROLLER is None:
        _CONTROLLER = RequestController()
    return _CONTROLLER


def execute_turn_result(text, *, dispatch, declarations, conversation_id=None, route=None,
                        history=None, context="", cancelled=None, log=lambda _: None,
                        on_plan=None, recall=None, memory_write=None) -> TurnResult:
    if on_plan is not None and route is not None and getattr(route, "requires_execution", False):
        try:
            on_plan()
        except Exception:
            pass
    return controller().handle(
        text,
        dispatch=dispatch,
        declarations=list(declarations()) if callable(declarations) else list(declarations or ()),
        history=list(history or []),
        context=context or "",
        cancelled=cancelled,
        log=log,
        recall=recall,
        memory_write=memory_write,
        route=route,
    )


def execute_turn(text, **kwargs) -> str:
    return execute_turn_result(text, **kwargs).text


def verification_for(result: TurnResult) -> str:
    return _VERIFICATION.get(result.status, "UNVERIFIED")
