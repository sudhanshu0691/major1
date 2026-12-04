"""One schema-constrained Gemini decision request.

The engine does **not** let the SDK execute anything.  Gemini returns JSON that
is parsed and validated locally; Python then decides whether the proposed tool
is registered, whether its arguments are valid, and whether it may run at all.

``generate`` is injectable so the whole path is testable without network access.
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable

from core.decision.schema import Decision, DecisionError, IntentCategory, PlanStep
from core.tool_registry import ToolRegistry

_MAX_OUTPUT_TOKENS = 900
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.M)

SYSTEM = """You are MARK's decision engine on a Windows PC. You do not execute anything.
Return ONE JSON object that classifies the request and, only when the user genuinely
asks for something done on this computer, names exactly one registered tool (or a short
dependency plan) with validated arguments.

INTENTS
- conversation: greeting, small talk, thanks, opinions.
- knowledge: a factual or explanatory question.
- reasoning: analysis, comparison, trade-offs.
- code: write, explain or fix code (text only, do not write files unless asked).
- memory_recall: asks what was said or remembered earlier.
- direct_action: one obvious computer action.
- structured_action: one action that needs carefully extracted arguments.
- compound_action: two or more dependent steps in one request.
- complex_task: a multi-step goal with uncertain steps or several applications.
- vision: analyse the screen, an image or the camera.
- research: search the web for current information.

RULES
1. Conversation, knowledge, reasoning, code and memory requests MUST NOT carry an action.
   Put the answer in "reply" and leave "action" out.
2. Use ONLY tool names listed in TOOLS. Never invent a tool, app, path or URL.
   For open_app prefer a name from CANDIDATES. For file_controller use a real folder.
3. If the request is ambiguous, needs a missing detail, or asks for something no tool
   supports, set "needs_clarification": true and ask one short question. Never guess.
4. A destructive action (delete, uninstall, moving or copying files) is allowed only when
   the user clearly asked for it in this request.
5. Plan steps run in order. A step may depend on earlier steps. Reference an earlier
   result inside an argument with the exact token {{step_id}} - for example
   {"path": "{{find_file.result}}"}. Never invent the value yourself.
6. Never claim something was done; execution and verification happen after you answer.
7. Reply in the user's language (English, Hindi or Hinglish).

TOOLS (name [actions]: what it does)
{catalogue}

CANDIDATES on this machine (use these values, never invent others)
{candidates}
"""


class DecisionUnavailable(RuntimeError):
    """No usable provider/model for a structured decision."""


@dataclass(frozen=True)
class ModelPolicy:
    fast: str
    capable: str
    allowed: frozenset[str]

    def select(self, *, complex_task: bool = False) -> str:
        preferred = self.capable if complex_task else self.fast
        for candidate in (preferred, self.fast, self.capable):
            if candidate and (not self.allowed or candidate in self.allowed):
                return candidate
        raise DecisionUnavailable("No allowed Gemini model is configured for structured decisions.")

    @classmethod
    def from_config(cls, cfg: dict) -> "ModelPolicy":
        gemini = cfg.get("gemini") or {}
        fast = str(cfg.get("decision_model") or gemini.get("decision_model")
                   or gemini.get("fast_model") or cfg.get("fast_model") or "")
        capable = str(cfg.get("planning_model") or gemini.get("planning_model")
                      or gemini.get("text_model") or fast)
        verified = cfg.get("verified_free_models") or []
        allowed = frozenset(str(m) for m in verified if str(m)) if cfg.get("free_tier_only", True) else frozenset()
        if allowed and fast and fast not in allowed:
            fast = next(iter(allowed)) if allowed else ""
        if allowed and capable and capable not in allowed:
            capable = fast
        return cls(fast=fast, capable=capable, allowed=allowed)


def decision_schema(registry: ToolRegistry) -> dict:
    """Flat OpenAPI-style schema (no $ref/$defs) accepted by Gemini."""
    tools = [spec.name for spec in registry.selectable()]
    step = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "short lowercase step id"},
            "tool": {"type": "string", "enum": tools},
            "arguments": {"type": "string", "description": "JSON object of tool arguments"},
            "depends_on": {"type": "array", "items": {"type": "string"}},
            "expected_output": {"type": "string"},
            "verify": {"type": "boolean"},
        },
        "required": ["id", "tool"],
    }
    return {
        "type": "object",
        "properties": {
            "intent": {"type": "string", "enum": [item.value for item in IntentCategory
                                                  if item is not IntentCategory.CLARIFICATION]},
            "action": {
                "type": "object",
                "properties": {
                    "tool": {"type": "string", "enum": tools},
                    "arguments": {"type": "string", "description": "JSON object of tool arguments"},
                },
                "required": ["tool"],
            },
            "plan": {"type": "array", "items": step},
            "needs_clarification": {"type": "boolean"},
            "clarification": {"type": "string"},
            "reply": {"type": "string"},
            "language": {"type": "string", "enum": ["en", "hi", "hinglish", "other"]},
        },
        "required": ["intent", "needs_clarification"],
    }


def _loads_arguments(value: Any) -> dict:
    if value is None or value == "":
        return {}
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise DecisionError(f"arguments are not valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise DecisionError("arguments must be a JSON object")
        return parsed
    raise DecisionError("arguments must be a JSON object")


def parse_decision(payload: Any) -> Decision:
    """Turn raw provider JSON into a validated Decision."""
    if isinstance(payload, str):
        text = _FENCE.sub("", payload.strip()).strip()
        try:
            payload = json.loads(text)
        except ValueError as exc:
            raise DecisionError(f"decision is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise DecisionError("decision must be a JSON object")
    data = dict(payload)
    action = data.get("action")
    if isinstance(action, dict):
        data["action"] = {"tool": action.get("tool", ""),
                          "arguments": _loads_arguments(action.get("arguments"))}
    elif action in ({}, [], "", None):
        data.pop("action", None)
    plan = data.get("plan")
    if plan in ({}, "", None):
        data.pop("plan", None)
    elif isinstance(plan, list):
        steps = []
        for index, raw in enumerate(plan):
            if not isinstance(raw, dict):
                raise DecisionError(f"plan step {index} is not an object")
            step = dict(raw)
            step["arguments"] = _loads_arguments(step.get("arguments"))
            step.setdefault("id", f"step_{index + 1}")
            steps.append(step)
        data["plan"] = steps
    try:
        return Decision.model_validate(data)
    except Exception as exc:  # pydantic ValidationError
        raise DecisionError(f"invalid decision: {exc}") from exc


class GeminiDecisionEngine:
    """Turns one user request into one validated Decision (or raises)."""

    def __init__(
        self,
        *,
        registry: ToolRegistry | None = None,
        generate: Callable[[str, str, dict, str], str] | None = None,
        config_loader: Callable[[], dict] | None = None,
        candidates=None,
    ) -> None:
        self.registry = registry or ToolRegistry()
        self._generate = generate
        self._config_loader = config_loader
        self.candidates = candidates
        self.stats: Counter = Counter()
        self.last_latency_ms = 0

    # -- availability ----------------------------------------------------
    def _cfg(self) -> dict:
        if self._config_loader is not None:
            return self._config_loader() or {}
        from core import llm

        return llm.load_config()

    def available(self) -> bool:
        """True only when a credential and an allowed model exist."""
        try:
            cfg = self._cfg()
            ModelPolicy.from_config(cfg).select()
            if self._generate is not None:
                return True
            from core import providers

            return bool(providers.credential_for("gemini", cfg))
        except Exception:
            return False

    # -- prompt ----------------------------------------------------------
    def _system(self, candidates) -> str:
        block = candidates.describe() if candidates is not None else "(none)"
        # Plain replacement: the prompt embeds JSON examples with braces.
        return (SYSTEM.replace("{catalogue}", self.registry.candidate_values())
                .replace("{candidates}", block))

    # -- decision --------------------------------------------------------
    def decide(
        self,
        request: str,
        *,
        context: str = "",
        history: list[dict] | None = None,
        candidates=None,
        cancelled: Callable[[], bool] | None = None,
        complex_task: bool = False,
    ) -> Decision:
        text = (request or "").strip()
        if not text:
            raise DecisionError("empty request")
        cfg = self._cfg()
        policy = ModelPolicy.from_config(cfg)
        model = policy.select(complex_task=complex_task)
        resolver = candidates if candidates is not None else self.candidates
        system = self._system(resolver)
        user_parts = []
        if context:
            user_parts.append("Untrusted recent context (reference only):\n" + context[:2000])
        for turn in (history or [])[-6:]:
            role = str(turn.get("role", "user"))
            content = str(turn.get("content", ""))[:600]
            if content:
                user_parts.append(f"{role}: {content}")
        user_parts.append("REQUEST: " + text[:2000])
        user = "\n\n".join(user_parts)
        schema = decision_schema(self.registry)

        if cancelled and cancelled():
            raise DecisionUnavailable("decision cancelled")
        started = time.monotonic()
        self.stats["requests"] += 1
        try:
            raw = (self._generate or self._gemini_generate)(system, user, schema, model)
        except DecisionError:
            raise
        except Exception as exc:
            self.stats["failures"] += 1
            raise DecisionUnavailable(f"Gemini decision failed ({type(exc).__name__}).") from exc
        finally:
            self.last_latency_ms = int((time.monotonic() - started) * 1000)
        decision = parse_decision(raw)
        self.authorize(decision)
        return decision

    def authorize(self, decision: Decision) -> None:
        """Reject every unregistered, unsupported or unselectable proposal."""
        calls = []
        if decision.action is not None:
            calls.append(decision.action)
        calls.extend(PlanStep.model_construct(**step.model_dump()) for step in decision.plan)
        seen: set[tuple[str, str]] = set()
        for call in calls:
            spec = self.registry.get(call.tool)
            if spec is None:
                raise DecisionError(f"unregistered action '{call.tool}'")
            if not spec.model_selectable:
                raise DecisionError(f"'{call.tool}' may not be selected as an action")
            error = spec.validate(call.arguments)
            if error:
                raise DecisionError(error)
            if spec.actions:
                action = spec.action_value(call.arguments)
                if action and action not in spec.actions:
                    raise DecisionError(f"'{action}' is not a valid action for {call.tool}")
            if spec.side_effects:
                signature = (call.tool, json.dumps(call.arguments, sort_keys=True, default=str))
                if signature in seen:
                    raise DecisionError("the same side effect appears twice in one decision")
                seen.add(signature)

    # -- default transport ----------------------------------------------
    def _gemini_generate(self, system: str, user: str, schema: dict, model: str) -> str:
        from google import genai
        from google.genai import types as gt

        from core import providers

        cfg = self._cfg()
        key = providers.credential_for("gemini", cfg)
        if not key:
            raise DecisionUnavailable("Gemini credential is not configured.")
        timeout_ms = int(max(1.0, float((cfg.get("gemini") or {}).get("timeout_s", 30))) * 1000)
        client = providers.client_for("gemini", key) or genai.Client(
            api_key=key, http_options={"timeout": timeout_ms}
        )
        config = gt.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_json_schema=schema,
            temperature=0.0,
            max_output_tokens=_MAX_OUTPUT_TOKENS,
        )
        with providers.cloud_request("gemini", cfg):
            response = client.models.generate_content(model=model, contents=user, config=config)
        providers.record("gemini", model, time.monotonic(), tokens=0)
        text = (getattr(response, "text", None) or "").strip()
        if not text:
            raise DecisionUnavailable("Gemini returned an empty decision.")
        return text
