import pytest

from core.tool_registry import (
    DESTRUCTIVE,
    READ,
    WRITE,
    ToolRegistry,
    build_registry,
    build_spec,
)


DECLARATIONS = [
    {
        "name": "file_controller",
        "description": "Actions: list | read | write | delete | move",
        "parameters": {"type": "OBJECT", "properties": {
            "action": {"type": "STRING"}, "path": {"type": "STRING"}}, "required": ["action"]},
    },
    {
        "name": "window_manager",
        "description": "Actions: list, active, focus, close.",
        "parameters": {"type": "OBJECT", "properties": {
            "action": {"type": "STRING"}, "app": {"type": "STRING"}}, "required": ["action"]},
    },
    {
        "name": "run_goal",
        "description": "Recursive planner entry point.",
        "parameters": {"type": "OBJECT", "properties": {"goal": {"type": "STRING"}},
                       "required": ["goal"]},
    },
]


def test_actions_are_derived_and_risk_is_classified():
    registry = build_registry(DECLARATIONS)
    files = registry.get("file_controller")
    assert files.actions == ("list", "read", "write", "delete", "move")
    # The tool is *capable* of destruction, but a read call is graded read.
    assert files.risk == DESTRUCTIVE
    assert files.grade({"action": "list"}) == READ
    assert files.grade({"action": "delete"}) == DESTRUCTIVE
    assert files.confirmation_required({"action": "delete"})
    assert not files.confirmation_required({"action": "list"})
    window = registry.get("window_manager")
    assert window.actions == ("list", "active", "focus", "close")
    assert window.verifier == "independent"
    assert window.grade({"action": "list"}) == READ
    assert window.grade({"action": "focus"}) == WRITE


def test_recursive_planner_is_never_model_selectable():
    registry = build_registry(DECLARATIONS)
    assert registry.get("run_goal").model_selectable is False
    assert "run_goal" not in [spec.name for spec in registry.selectable()]


def test_unregistered_and_invalid_calls_are_rejected():
    registry = build_registry(DECLARATIONS)
    spec, error = registry.check("does_not_exist", {})
    assert spec is None and "not registered" in error
    spec, error = registry.check("file_controller", {"action": 1})
    assert spec is None and error
    spec, error = registry.check("file_controller", {"action": "list"})
    assert spec is not None and error == ""


def test_actionless_tool_uses_declared_read_only_status():
    spec = build_spec({
        "name": "runtime_status", "description": "Assistant status.",
        "parameters": {"type": "OBJECT", "properties": {}},
    })
    assert spec.risk == READ
    assert spec.grade({}) == READ
    assert spec.max_retries == 1
    assert spec.side_effects is False


def test_read_only_tool_has_no_side_effects_and_can_retry():
    spec = build_spec({
        "name": "web_search", "description": "Search the web.",
        "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}}},
    })
    assert spec.risk == READ
    assert spec.side_effects is False
    assert spec.max_retries == 1
    assert spec.verifier == "none"


def test_duplicate_declarations_keep_the_first_and_validate_identifiers():
    registry = build_registry([DECLARATIONS[1], {**DECLARATIONS[1], "description": "dupe"}])
    assert len(registry) == 1
    assert registry.get("window_manager").description.startswith("Actions: list")
    with pytest.raises(ValueError):
        ToolRegistry().register(build_spec({"name": "Bad-Name"}))
