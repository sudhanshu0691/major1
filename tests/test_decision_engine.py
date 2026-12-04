import json

import pytest

from core.decision.engine import (
    DecisionUnavailable,
    GeminiDecisionEngine,
    ModelPolicy,
    decision_schema,
    parse_decision,
)
from core.decision.schema import DecisionError, IntentCategory
from core.tool_registry import build_registry

DECLARATIONS = [
    {"name": "open_app", "description": "Open an application or a site.",
     "parameters": {"type": "OBJECT", "properties": {
         "app_name": {"type": "STRING"}, "url": {"type": "STRING"}}, "required": ["app_name"]}},
    {"name": "computer_settings", "description": "Volume and brightness.",
     "parameters": {"type": "OBJECT", "properties": {
         "action": {"type": "STRING", "enum": ["volume_up", "volume_set"]},
         "value": {"type": "INTEGER"}}, "required": ["action"]}},
    {"name": "excel", "description": "Actions: create, write, recalculate",
     "parameters": {"type": "OBJECT", "properties": {
         "action": {"type": "STRING"}, "path": {"type": "STRING"}}, "required": ["action"]}},
    {"name": "run_goal", "description": "Recursive planner.",
     "parameters": {"type": "OBJECT", "properties": {"goal": {"type": "STRING"}},
                    "required": ["goal"]}},
]

CONVERSATION = {"intent": "conversation", "needs_clarification": False,
                "reply": "I'm doing great, sir! How are you?", "language": "en"}


class Recorder:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def __call__(self, system, user, schema, model):
        self.calls.append({"system": system, "user": user, "schema": schema, "model": model})
        return json.dumps(self.payload) if not isinstance(self.payload, str) else self.payload


def build_engine(payload, **kwargs):
    registry = build_registry(DECLARATIONS)
    recorder = Recorder(payload)
    return GeminiDecisionEngine(registry=registry, generate=recorder,
                                config_loader=lambda: {
                                    "gemini": {"fast_model": "gemini-3.5-flash-lite",
                                               "planning_model": "gemini-3.5-flash-lite"},
                                    "verified_free_models": ["gemini-3.5-flash-lite"],
                                    "free_tier_only": True}, **kwargs), recorder


def test_conversation_decision_makes_exactly_one_request():
    engine, recorder = build_engine(CONVERSATION)
    decision = engine.decide("hy mark how are you")
    assert decision.intent == IntentCategory.CONVERSATION
    assert decision.reply.startswith("I'm doing great")
    assert decision.action is None
    assert len(recorder.calls) == 1
    assert engine.stats["requests"] == 1


def test_schema_restricts_tools_and_excludes_recursive_planner():
    schema = decision_schema(build_registry(DECLARATIONS))
    tools = schema["properties"]["action"]["properties"]["tool"]["enum"]
    assert "open_app" in tools and "run_goal" not in tools
    assert "clarification" not in schema["properties"]["intent"]["enum"]
    step_tools = schema["properties"]["plan"]["items"]["properties"]["tool"]["enum"]
    assert step_tools == tools


def test_action_arguments_may_arrive_as_a_json_string():
    engine, _ = build_engine({"intent": "direct_action", "needs_clarification": False,
                        "action": {"tool": "open_app", "arguments": "{\"app_name\": \"notepad\"}"}})
    decision = engine.decide("open notepad")
    assert decision.action.tool == "open_app"
    assert decision.action.arguments == {"app_name": "notepad"}


def test_registered_tool_with_invalid_action_is_rejected():
    engine, _ = build_engine({"intent": "direct_action", "needs_clarification": False,
                        "action": {"tool": "computer_settings",
                                   "arguments": {"action": "format_disk"}}})
    # Rejected either by the argument schema enum or by the action allow-list.
    with pytest.raises(DecisionError, match="(Invalid value for action|not a valid action)"):
        engine.decide("do something")


def test_unregistered_and_non_selectable_tools_are_rejected():
    engine, _ = build_engine({"intent": "direct_action", "needs_clarification": False,
                        "action": {"tool": "hack_the_planet", "arguments": {}}})
    with pytest.raises(DecisionError, match="unregistered"):
        engine.decide("do it")
    engine, _ = build_engine({"intent": "direct_action", "needs_clarification": False,
                        "action": {"tool": "run_goal", "arguments": {"goal": "x"}}})
    with pytest.raises(DecisionError):
        engine.decide("do it")


def test_conversational_intent_cannot_carry_an_action():
    engine, _ = build_engine({"intent": "conversation", "needs_clarification": False,
                        "reply": "sure",
                        "action": {"tool": "open_app", "arguments": {"app_name": "notepad"}}})
    with pytest.raises(DecisionError):
        engine.decide("how are you")


def test_action_intent_without_action_is_rejected():
    engine, _ = build_engine({"intent": "direct_action", "needs_clarification": False,
                        "reply": "I will think about it"})
    with pytest.raises(DecisionError):
        engine.decide("open something")


def test_clarification_decision_is_clean_and_carries_no_action():
    engine, _ = build_engine({"intent": "clarification", "needs_clarification": True,
                        "clarification": "Which file do you mean?"})
    decision = engine.decide("delete that")
    assert decision.needs_clarification
    assert decision.clarification == "Which file do you mean?"
    assert decision.action is None


def test_dependent_plan_is_accepted_and_duplicate_side_effects_rejected():
    engine, _ = build_engine({"intent": "compound_action", "needs_clarification": False,
                        "plan": [
                            {"id": "settings", "tool": "computer_settings",
                             "arguments": {"action": "volume_set", "value": 30}},
                            {"id": "excel", "tool": "excel", "arguments": {"action": "create"},
                             "depends_on": ["settings"]},
                        ]})
    decision = engine.decide("set volume 30 then make an Excel file")
    assert [step.id for step in decision.plan] == ["settings", "excel"]

    engine, _ = build_engine({"intent": "compound_action", "needs_clarification": False,
                        "plan": [
                            {"id": "a", "tool": "excel", "arguments": {"action": "create"}},
                            {"id": "b", "tool": "excel", "arguments": {"action": "create"}},
                        ]})
    with pytest.raises(DecisionError, match="twice"):
        engine.decide("make it twice")


def test_malformed_provider_output_never_becomes_an_action():
    engine, _ = build_engine("not json at all")
    with pytest.raises(DecisionError):
        engine.decide("open notepad")
    engine, _ = build_engine({"intent": "direct_action", "action": "open_app",
                        "needs_clarification": False})
    with pytest.raises(DecisionError):
        engine.decide("open notepad")


def test_provider_failure_surfaces_as_unavailable():
    def boom(*_):
        raise RuntimeError("network down")

    instance = GeminiDecisionEngine(registry=build_registry(DECLARATIONS), generate=boom,
                                    config_loader=lambda: {
                                        "gemini": {"fast_model": "gemini-3.5-flash-lite"},
                                        "free_tier_only": False})
    with pytest.raises(DecisionUnavailable):
        instance.decide("open notepad")
    assert instance.stats["failures"] == 1


def test_model_policy_uses_fast_model_and_falls_back_to_allowlist():
    policy = ModelPolicy(fast="gemini-fast", capable="gemini-pro",
                         allowed=frozenset({"gemini-fast"}))
    assert policy.select() == "gemini-fast"
    assert policy.select(complex_task=True) == "gemini-fast"
    with pytest.raises(DecisionUnavailable):
        ModelPolicy(fast="unknown", capable="unknown",
                    allowed=frozenset({"allowed-model"})).select()


def test_parse_decision_strips_markdown_fences():
    decision = parse_decision("```json\n" + json.dumps(CONVERSATION) + "\n```")
    assert decision.intent == IntentCategory.CONVERSATION
