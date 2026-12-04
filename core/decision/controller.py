"""The one request controller.

Typed input and voice transcripts both arrive here.  The controller decides, in
order:

1. an unambiguous local command -> deterministic execution, zero API calls
2. a focused follow-up ("the second video") -> deterministic candidate action
3. ordinary conversation -> one chat request, never the planner
4. everything else -> one schema-constrained Gemini decision
5. a validated plan -> the deterministic executor with bounded replanning

Every path ends in a terminal :class:`TaskState`, and the returned
:class:`TurnResult` carries the natural reply plus the evidence it was based on.
"""
from __future__ import annotations

import threading
import time
from collections import Counter
from typing import Any, Callable

from core import llm
from core.decision.candidates import CandidateResolver
from core.decision.context import ApplicationContext
from core.decision.engine import DecisionUnavailable, GeminiDecisionEngine
from core.decision.executor import DeterministicExecutor
from core.decision.local_first import LocalFirstRouter
from core.decision.planner import PlanError, StructuredPlanner
from core.decision.reply import (conversation_messages, natural_reply, summarise_outcome)
from core.decision.schema import (
    DecisionError,
    IntentCategory,
    TaskState,
    TurnResult,
)
from core.decision.tasks import TASKS, TaskStore
from core.intelligence.intent import Intent as SemanticIntent
from core.intelligence.intent import classify_intent
from core.tool_registry import build_registry

_CATEGORY = {
    SemanticIntent.CONVERSATION: IntentCategory.CONVERSATION,
    SemanticIntent.KNOWLEDGE: IntentCategory.KNOWLEDGE,
    SemanticIntent.REASONING: IntentCategory.REASONING,
    SemanticIntent.ANALYSIS: IntentCategory.REASONING,
    SemanticIntent.CREATIVE: IntentCategory.REASONING,
    SemanticIntent.CODE: IntentCategory.CODE,
    SemanticIntent.MEMORY_QUERY: IntentCategory.MEMORY_RECALL,
    SemanticIntent.RESEARCH: IntentCategory.RESEARCH,
    SemanticIntent.VISION: IntentCategory.VISION,
    SemanticIntent.ACTION: IntentCategory.DIRECT_ACTION,
    SemanticIntent.AUTOMATION: IntentCategory.DIRECT_ACTION,
    SemanticIntent.FILE_OP: IntentCategory.DIRECT_ACTION,
    SemanticIntent.PRODUCTIVITY: IntentCategory.DIRECT_ACTION,
    SemanticIntent.SYSTEM_MGMT: IntentCategory.DIRECT_ACTION,
    SemanticIntent.SETTINGS: IntentCategory.DIRECT_ACTION,
    SemanticIntent.TASK: IntentCategory.COMPLEX_TASK,
    SemanticIntent.COMMAND: IntentCategory.CONVERSATION,
    SemanticIntent.VOICE: IntentCategory.CONVERSATION,
}

_CONVERSATIONAL = frozenset({
    IntentCategory.CONVERSATION, IntentCategory.KNOWLEDGE, IntentCategory.REASONING,
    IntentCategory.CODE, IntentCategory.MEMORY_RECALL,
})


class RequestController:
    def __init__(
        self,
        *,
        router: LocalFirstRouter | None = None,
        candidates: CandidateResolver | None = None,
        application: ApplicationContext | None = None,
        tasks: TaskStore | None = None,
        engine_factory: Callable[[object, object], GeminiDecisionEngine] | None = None,
        chat: Callable[..., dict] | None = None,
        log: Callable[[str], None] = lambda _: None,
    ) -> None:
        self.candidates = candidates or (router.resolver if router else CandidateResolver())
        self.router = router or LocalFirstRouter(self.candidates)
        self.application = application or ApplicationContext()
        self.tasks = tasks or TASKS
        self._engine_factory = engine_factory or (
            lambda registry, resolver: GeminiDecisionEngine(registry=registry, candidates=resolver)
        )
        self._chat = chat
        self._log = log
        self._lock = threading.RLock()
        self.counters: Counter = Counter()
        self.last_latency_ms = 0
        self._availability: tuple[float, bool] = (0.0, False)

    def _available(self, engine) -> bool:
        """Cache provider availability briefly: credential lookup can be slow."""
        now = time.monotonic()
        if now - self._availability[0] < 10.0:
            return self._availability[1]
        try:
            value = bool(engine.available())
        except Exception:
            value = False
        self._availability = (now, value)
        return value

    # -- public ----------------------------------------------------------
    def handle(
        self,
        text: str,
        *,
        dispatch: Callable[[str, dict], str],
        declarations=(),
        channel: str = "typed",
        history: list[dict] | None = None,
        context: str = "",
        cancelled: Callable[[], bool] | None = None,
        log: Callable[[str], None] | None = None,
        recall: Callable[[str], str | None] | None = None,
        memory_write: Callable[[str, str], None] | None = None,
        route: Any = None,
    ) -> TurnResult:
        started = time.monotonic()
        request = (text or "").strip()
        cancelled = cancelled or (lambda: False)
        log = log or self._log
        self.application.record_turn(request)
        task = self.tasks.begin(channel)
        api = {"count": 0}
        try:
            result = self._handle(request, task_id=task.id, dispatch=dispatch,
                                  declarations=declarations, history=history or [],
                                  context=context, cancelled=cancelled, log=log,
                                  recall=recall, api=api, route=route)
        except Exception as exc:  # never leave a request without a terminal state
            log(f"[controller] {type(exc).__name__}: {exc}")
            result = TurnResult(status=TaskState.FAILED, intent=IntentCategory.CONVERSATION,
                                text="I couldn't complete that request. Please try again.",
                                api_requests=api["count"])
        finally:
            self.last_latency_ms = int((time.monotonic() - started) * 1000)
        result.task_id = task.id
        self._finish(task.id, result.status, result.text)
        if memory_write is not None and result.status == TaskState.COMPLETED:
            try:
                memory_write(request, result.text)
            except Exception:
                pass
        self.counters["requests"] += 1
        self.counters["api_requests"] += result.api_requests
        return result

    # -- internals -------------------------------------------------------
    def _finish(self, task_id: str, state: TaskState, message: str) -> None:
        try:
            record = self.tasks.get(task_id)
            if record is not None and not record.state.terminal:
                self.tasks.finish(task_id, state, message)
        except Exception:
            pass

    def _handle(self, request, *, task_id, dispatch, declarations, history, context, cancelled,
                log, recall, api, route=None) -> TurnResult:
        if not request:
            return TurnResult(status=TaskState.PARTIAL, intent=IntentCategory.CLARIFICATION,
                              text="What would you like me to do?",
                              clarification="Empty request.")
        self.tasks.transition(task_id, TaskState.EXECUTING)

        # 1. deterministic local command
        local = self.router.resolve(request)
        if local is not None:
            self.counters["local"] += 1
            return self._execute_local(request, local, dispatch, declarations, cancelled, log, api)

        # 2. continuation of the previous focused result
        follow = self.application.resolve_followup(request)
        if follow is not None:
            self.counters["followup"] += 1
            return self._execute_local(request, follow, dispatch, declarations, cancelled, log, api)

        # A single upstream routing decision wins over a second classification.
        # When a route is supplied (typed/voice turn), reuse its intent and
        # extraction instead of classifying again here.
        if route is not None and getattr(route, "intent", None) is not None:
            intent = route.intent
            extraction = getattr(route, "extraction", None) or {}
        else:
            intent, _complexity, extraction = classify_intent(request, semantic=False)
        category = _CATEGORY.get(intent, IntentCategory.CONVERSATION)
        ambiguous = bool((extraction or {}).get("ambiguous"))
        log(f"[controller] {channel_label(category)} / {'ambiguous' if ambiguous else 'clear'}")

        # 3. ordinary conversation: no planner, one reply request
        if category in _CONVERSATIONAL or (ambiguous and category == IntentCategory.CONVERSATION):
            if category == IntentCategory.MEMORY_RECALL and recall is not None:
                remembered = recall(request)
                if remembered:
                    return TurnResult(status=TaskState.COMPLETED, intent=category,
                                      text=remembered, api_requests=api["count"])
            reply = self._converse(request, task_id=task_id, history=history,
                                   context=context, api=api)
            return TurnResult(status=reply[0], intent=category, text=reply[1],
                              api_requests=api["count"])

        # 4. one structured decision
        registry = build_registry(declarations)
        if not registry:
            return TurnResult(status=TaskState.FAILED, intent=category,
                              text="I don't have any tools registered right now, so I can't do that.",
                              api_requests=api["count"])
        engine = self._engine_factory(registry, self.candidates)
        if not self._available(engine):
            return TurnResult(
                status=TaskState.FAILED, intent=category,
                text="I can only do simple local commands offline. Configure Gemini to handle that request.",
                api_requests=api["count"],
            )
        focus = self.application.prompt_block()
        merged_context = "\n".join(part for part in (context, focus) if part)
        api["count"] += 1
        try:
            decision = engine.decide(
                request, context=merged_context, history=history,
                candidates=self.candidates, cancelled=cancelled,
                complex_task=category in {IntentCategory.COMPLEX_TASK, IntentCategory.COMPOUND_ACTION},
            )
        except DecisionError as exc:
            log(f"[controller] rejected decision: {exc}")
            return TurnResult(status=TaskState.FAILED, intent=category,
                              text="I couldn't map that request to a safe action. Can you rephrase it?",
                              clarification=str(exc)[:300], api_requests=api["count"])
        except DecisionUnavailable as exc:
            log(f"[controller] decision unavailable: {exc}")
            return TurnResult(status=TaskState.FAILED, intent=category,
                              text="I couldn't reach the AI service just now. Please try again.",
                              api_requests=api["count"])
        except Exception as exc:
            log(f"[controller] decision error: {type(exc).__name__}")
            return TurnResult(status=TaskState.FAILED, intent=category,
                              text="Something went wrong while understanding that request.",
                              api_requests=api["count"])

        if decision.needs_clarification:
            question = (decision.clarification or "Could you say a little more?").strip()
            return TurnResult(status=TaskState.PARTIAL, intent=IntentCategory.CLARIFICATION,
                              text=question, clarification=question, api_requests=api["count"])
        if not decision.has_execution:
            answer = natural_reply(decision.reply or "")
            if answer:
                return TurnResult(status=TaskState.COMPLETED, intent=decision.intent,
                                  text=answer, api_requests=api["count"])
            reply_state, reply_text = self._converse(request, task_id=task_id, history=history,
                                                     context=context, api=api)
            return TurnResult(status=reply_state, intent=decision.intent, text=reply_text,
                              api_requests=api["count"])

        # 5. validated plan -> deterministic executor
        try:
            plan = StructuredPlanner(registry).build(decision)
        except PlanError as exc:
            log(f"[controller] plan rejected: {exc}")
            return TurnResult(status=TaskState.FAILED, intent=decision.intent,
                              text="That request needs a plan I can't safely run. Can you simplify it?",
                              clarification=str(exc)[:300], api_requests=api["count"])
        executor = DeterministicExecutor(registry, dispatch, log=log)
        outcome = executor.execute(plan, cancelled=cancelled, context=self.application)
        self.tasks.transition(task_id, TaskState.VERIFYING)
        text = summarise_outcome(outcome)
        return TurnResult(status=outcome.status, intent=decision.intent, text=text,
                          steps=list(outcome.steps), api_requests=api["count"])

    def _execute_local(self, request, call, dispatch, declarations, cancelled, log, api) -> TurnResult:
        if isinstance(call, tuple):
            tool, arguments = call
        else:
            tool, arguments = call.tool, call.args
        registry = build_registry(declarations, extra=_LOCAL_DECLARATIONS.values())
        if registry.get(tool) is None:
            raise RuntimeError(f"Local command resolved to unregistered tool '{tool}'.")
        executor = DeterministicExecutor(registry, dispatch, log=log)
        outcome = executor.run(tool, arguments, cancelled=cancelled, context=self.application)
        self.application.observe(tool, arguments, outcome.steps[0].message if outcome.steps else "",
                                 candidates=getattr(call, "candidates", ()))
        return TurnResult(status=outcome.status, intent=IntentCategory.DIRECT_ACTION,
                          text=summarise_outcome(outcome), steps=list(outcome.steps),
                          api_requests=api["count"])

    def _converse(self, request, *, task_id, history, context, api) -> tuple[TaskState, str]:
        chat = self._chat or llm.chat_raw
        api["count"] += 1
        try:
            reply = chat(conversation_messages(request, history=history, context=context),
                         role="fast", max_tokens=512)
            content = natural_reply(str((reply or {}).get("content", "")))
        except Exception as exc:
            self._log(f"[controller] conversation failed: {type(exc).__name__}")
            return TaskState.FAILED, "I couldn't reach the language model just now. Please try again."
        if not content:
            return TaskState.FAILED, "I'm sorry, I couldn't generate a reply just now."
        return TaskState.COMPLETED, content


def channel_label(category: IntentCategory) -> str:
    return {
        IntentCategory.CONVERSATION: "conversation",
        IntentCategory.KNOWLEDGE: "knowledge",
        IntentCategory.REASONING: "reasoning",
        IntentCategory.CODE: "code",
        IntentCategory.MEMORY_RECALL: "memory",
        IntentCategory.DIRECT_ACTION: "action",
        IntentCategory.STRUCTURED_ACTION: "action",
        IntentCategory.COMPOUND_ACTION: "compound",
        IntentCategory.COMPLEX_TASK: "task",
        IntentCategory.VISION: "vision",
        IntentCategory.RESEARCH: "research",
        IntentCategory.CLARIFICATION: "clarification",
    }.get(category, "conversation")


# Minimal local declarations so deterministic commands validate without loading
# the full catalogue (keeps local routing independent from provider startup).
_LOCAL_DECLARATIONS = {
    "open_app": {"name": "open_app", "description": "Open an application or website.",
                 "parameters": {"type": "OBJECT", "properties": {
                     "app_name": {"type": "STRING"}, "url": {"type": "STRING"},
                     "browser": {"type": "STRING"}}, "required": ["app_name"]}},
    "computer_settings": {"name": "computer_settings",
                          "description": "Volume, brightness, media, keyboard actions.",
                          "parameters": {"type": "OBJECT", "properties": {
                              "action": {"type": "STRING", "enum": [
                                  "volume_up", "volume_down", "volume_set", "brightness_up",
                                  "brightness_down", "brightness_set", "media_play_pause",
                                  "media_next", "media_prev", "media_stop", "copy", "select_all",
                                  "undo", "redo"]},
                              "value": {"type": "NUMBER"}}, "required": ["action"]}},
    "hardware_control": {"name": "hardware_control", "description": "Mute or unmute audio.",
                         "parameters": {"type": "OBJECT", "properties": {
                             "action": {"type": "STRING", "enum": ["mute"]},
                             "mode": {"type": "STRING", "enum": ["on", "off"]}},
                             "required": ["action"]}},
    "gesture_mouse": {"name": "gesture_mouse", "description": "Gesture mouse control.",
                      "parameters": {"type": "OBJECT", "properties": {
                          "action": {"type": "STRING", "enum": [
                              "enable", "disable", "toggle", "status", "drag_on", "drag_off",
                              "sensitivity_up", "sensitivity_down"]}}, "required": ["action"]}},
    "close_camera": {"name": "close_camera", "description": "Stop the camera.",
                     "parameters": {"type": "OBJECT", "properties": {}}},
    "vision_start": {"name": "vision_start", "description": "Start camera monitoring.",
                     "parameters": {"type": "OBJECT", "properties": {}}},
    "runtime_status": {"name": "runtime_status", "description": "Assistant status.",
                       "parameters": {"type": "OBJECT", "properties": {}}},
    "system_status": {"name": "system_status", "description": "Machine status.",
                      "parameters": {"type": "OBJECT", "properties": {}}},
    "window_manager": {"name": "window_manager", "description": "Windows and focus.",
                       "parameters": {"type": "OBJECT", "properties": {
                           "action": {"type": "STRING", "enum": [
                               "list", "active", "focus", "switch", "maximize", "minimize",
                               "restore", "close", "snap_left", "snap_right", "wait"]},
                           "app": {"type": "STRING"}}, "required": ["action"]}},
    "file_controller": {"name": "file_controller", "description": "File management.",
                        "parameters": {"type": "OBJECT", "properties": {
                            "action": {"type": "STRING", "enum": [
                                "drives", "list", "read", "info", "find", "disk_usage",
                                "write", "append", "mkdir", "copy", "move", "rename",
                                "delete", "zip", "unzip", "open"]},
                            "path": {"type": "STRING"}, "name": {"type": "STRING"}},
                            "required": ["action"]}},
    "browser_control": {"name": "browser_control", "description": "Web browser control.",
                        "parameters": {"type": "OBJECT", "properties": {
                            "action": {"type": "STRING", "enum": [
                                "go_to", "search", "click", "type", "scroll", "get_text",
                                "get_url", "new_tab", "close", "back", "forward", "reload"]},
                            "url": {"type": "STRING"}, "query": {"type": "STRING"},
                            "text": {"type": "STRING"}}, "required": ["action"]}},
}


CONTROLLER = RequestController()
