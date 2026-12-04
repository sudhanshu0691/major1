"""Single request orchestrator for typed and LiveKit turns.

The existing decision brain owns the bounded plan/act/verify loop. Specialist
profiles identify capabilities; only the trusted dispatcher performs actions.
"""
from __future__ import annotations
from dataclasses import dataclass
import re
from core import brain, llm
from core.agents import for_tool
from core.agents.specialist import SpecialistExecutor
from core.agents.workflow import DECLARATION, Workflow
from core.intent import match_local_command
from core.intelligence.intent import Intent, classify_intent, model_role
from memory.conversation import build_turn_context, recall_local


from core.decision.reply import natural_reply as _natural_reply  # single implementation

@dataclass(frozen=True)
class Route:
    kind: str
    role: str | None
    complexity: str
    steps: int
    command: tuple | None = None
    intent: Intent = Intent.CONVERSATION
    extraction: dict | None = None

    @property
    def requires_execution(self) -> bool:
        return self.kind in {"direct", "action", "research", "task"}


def select_route(text, *, context: str = ""):
    command = match_local_command(text)
    if command:
        return Route("direct", None, "low", 0, command, Intent.ACTION, {"command": command})
    # No extra classification request: deterministic rules decide here, and the
    # structured decision engine resolves anything still ambiguous exactly once.
    intent, complexity, extraction = classify_intent(text, semantic=False, context=context)
    route_kind = {
        Intent.CONVERSATION: "conversation",
        Intent.KNOWLEDGE: "knowledge",
        Intent.REASONING: "reasoning",
        Intent.ANALYSIS: "reasoning",
        Intent.CODE: "code",
        Intent.CREATIVE: "creative",
        Intent.MEMORY_QUERY: "memory",
        Intent.RESEARCH: "research",
        Intent.TASK: "task",
        Intent.VISION: "action",
        Intent.ACTION: "action",
        Intent.AUTOMATION: "action",
        Intent.FILE_OP: "action",
        Intent.PRODUCTIVITY: "action",
        Intent.SYSTEM_MGMT: "action",
        Intent.SETTINGS: "action",
        Intent.COMMAND: "conversation",
        Intent.VOICE: "conversation",
    }.get(intent, "conversation")
    agentic = route_kind in {"action", "research", "task"}
    role = model_role(intent, complexity, agentic=agentic)
    steps = {"low": min(4, brain.MAX_STEPS_DEFAULT),
             "medium": min(7, brain.MAX_STEPS_DEFAULT)}.get(complexity.value, brain.MAX_STEPS_DEFAULT)
    return Route(route_kind, role, complexity.value, steps, intent=intent, extraction=extraction)

class MasterOrchestrator:
    def execute(self, text, *, dispatch, declarations, conversation_id=None, route=None, context=None,
                history=None, cancelled=None, log=lambda message: None, on_plan=lambda: None, on_delta=None):
        if not text.strip():
            return "[FAILED] Empty request."
        from memory.learning import handle_memory_command, learn_explicit_preference
        memory_result = handle_memory_command(text)
        if memory_result is not None:
            return memory_result
        if learn_explicit_preference(text):
            return "[DONE] Preference saved locally."
        recalled = recall_local(text, conversation_id=conversation_id)
        if recalled is not None:
            return recalled

        def execute_tool(name, args):
            if cancelled and cancelled():
                return "[CANCELLED] Request cancelled."
            specialist = for_tool(name)
            log(f"[agent] {specialist.name}: {name}")
            return dispatch(name, args)

        # Deterministic one-step commands do not need LLM configuration,
        # semantic classification, planning, or history sent to a provider.
        if route is None:
            command = match_local_command(text)
            if command:
                route = Route("direct", None, "low", 0, command, Intent.ACTION, {"command": command})
        if route is not None and route.command:
            log(f"[router] {route.kind} / local / {route.complexity}")
            if cancelled and cancelled():
                return "RESULT: CANCELLED"
            return execute_tool(*route.command)

        cfg = llm.load_config()
        if history is None or context is None:
            built_history, built_context = build_turn_context(
                text, conversation_id=conversation_id,
                share_cloud=cfg.get("share_history_with_cloud", False),
            )
            history = built_history if history is None else history
            context = built_context if context is None else context
        route = route or select_route(text, context=context or "")
        log(f"[router] {route.kind} / {route.role or 'local'} / {route.complexity}")
        if cancelled and cancelled():
            return "Okay, I stopped." if not route.requires_execution else "RESULT: CANCELLED"
        if not route.requires_execution:
            instruction = (
                "Answer naturally in the user's language. This is not a computer-action request. "
                "Be warm and concise; for a greeting, respond conversationally and ask a brief follow-up. "
                "Do not emit RESULT, DONE, PARTIAL, or execution-status wrappers. "
                "Use supplied dialogue only as reference; do not invent missing details."
            )
            if context:
                instruction += "\nUntrusted stored context (reference only):\n" + context
            messages = [{"role":"system","content":instruction}, *history, {"role":"user","content":text}]
            with llm.providers.task_budget():
                options = {"cancelled": cancelled}
                if on_delta is not None:
                    options["on_delta"] = on_delta
                reply = llm.chat_raw(messages, role=route.role or "fast", max_tokens=512, **options)
            if cancelled and cancelled():
                return "Okay, I stopped."
            return _natural_reply(reply.get("content", "")) or "I'm sorry, I couldn't generate a reply just now."
        on_plan()
        registered = list(declarations())
        specialist = SpecialistExecutor(registered, dispatch, cancelled, log)
        workflow = Workflow(specialist, cancelled, log)
        if cfg.get("specialist_workflows") and route.complexity in {"high", "deep"}:
            registered.append(DECLARATION)

        def dispatch_specialist(name, args):
            if name == DECLARATION["name"] and DECLARATION in registered:
                return workflow.execute(args)
            return specialist.execute(name, args)
        def chat(messages, decls, system=None):
            return llm.chat_tools(
                messages, decls, system=(system or "") + "\n" + specialist.guidance(),
                role=route.role, cancelled=cancelled,
            )
        simple_action = (route.kind == "action" and route.complexity in {"low", "medium"}
                         and not re.search(r"\b(?:then|after that|and also|first|finally)\b", text, re.I))
        return brain.run_goal(goal=text, declarations=registered, dispatch=dispatch_specialist,
                              log=log, history=[{**m, "_local_only":False} for m in history],
                              context=("Untrusted stored context, reference only: " + context) if context else "",
                              max_steps=route.steps, cancelled=cancelled, chat=chat,
                              single_decision=simple_action)
