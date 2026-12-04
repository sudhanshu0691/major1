"""One authoritative catalogue of what MARK can actually do.

The registry is built from the *existing* tool declarations, so the decision
engine, the local-first router, the planner and the executor all agree on which
tool identifiers exist and what arguments they accept.  It adds the metadata a
deterministic executor needs and that a free-text tool list never carried:

* risk classification (read / write / destructive)
* whether the action needs explicit user confirmation
* verification strategy (independent verifier, self-reported, or none)
* timeout, retry policy and whether the call has external side effects

Nothing here executes a tool.  Handlers stay in the existing dispatcher, which
keeps permission, confirmation and audit policy in exactly one place.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from core import risk
from core import verify as _verify

READ = "read"
WRITE = "write"
DESTRUCTIVE = "destructive"

# Tools the model may never select as an action: they either re-enter the
# planner (recursion) or shut the assistant down.
NON_MODEL_TOOLS = frozenset({
    "run_goal", "shutdown_mark", "screen_process", "close_camera", "delegate_tasks",
})

# Actions that destroy data or move it out of its current place.  The existing
# dispatcher still asks for confirmation; the registry records the requirement
# so the executor never retries or silently replays them.
CONFIRM_ACTIONS: dict[str, frozenset[str]] = {
    "file_controller": frozenset({"delete", "move", "copy", "unzip", "write"}),
    "software_manager": frozenset({"uninstall"}),
    "calls": frozenset({"decline", "hangup"}),
}

DESTRUCTIVE_ACTIONS: dict[str, frozenset[str]] = {
    "file_controller": frozenset({"delete"}),
    "computer_settings": frozenset({"kill_app", "close_process", "force_close", "kill_process"}),
    "software_manager": frozenset({"uninstall"}),
    "shutdown_mark": frozenset({"shutdown"}),
}

# Tools whose effect must be confirmed by the independent verifier before MARK
# may say "done".  Mirrors core.verify but kept explicit here so the executor's
# policy is readable in one place.
INDEPENDENT_VERIFICATION = frozenset(_verify.CHECKED_TOOLS)

_ACTION_LIST = re.compile(r"actions?\s*:\s*([a-z0-9_ ,/|-]+)", re.I)
_ACTION_TOKEN = re.compile(r"^[a-z][a-z0-9_]{1,39}$")


def _actions_from_declaration(declaration: dict) -> tuple[str, ...]:
    """Prefer a JSON-Schema enum; fall back to the description's Actions list."""
    params = declaration.get("parameters") or {}
    action = (params.get("properties") or {}).get("action") or {}
    enum = action.get("enum")
    if isinstance(enum, list) and enum:
        return tuple(str(v) for v in enum if _ACTION_TOKEN.fullmatch(str(v)))
    match = _ACTION_LIST.search(str(declaration.get("description") or ""))
    if not match:
        return ()
    found = []
    for raw in re.split(r"[,/|]", match.group(1)):
        token = raw.strip().split(" ")[0].strip(".(`'\"")
        if _ACTION_TOKEN.fullmatch(token) and token not in found:
            found.append(token)
    return tuple(found)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict
    actions: tuple[str, ...] = ()
    risk: str = WRITE
    verifier: str = "none"           # independent | self | none
    timeout_s: float = 120.0
    max_retries: int = 0
    side_effects: bool = True
    requires_confirmation: bool = False
    model_selectable: bool = True

    def validate(self, args: Any) -> str:
        """Return an error string, or '' when the arguments match the schema."""
        return risk.validate_arguments({"parameters": self.parameters}, args)

    def action_value(self, args: dict | None) -> str:
        raw = (args or {})
        value = raw.get("action") or raw.get("mode") or ""
        return str(value).strip().casefold()

    def supports_action(self, action: str) -> bool:
        return not self.actions or action in self.actions

    def grade(self, args: dict | None) -> str:
        """Risk of *this* call, which can be lower than the tool's worst action."""
        if not self.actions:
            return self.risk
        action = self.action_value(args)
        if action and action in DESTRUCTIVE_ACTIONS.get(self.name, frozenset()):
            return DESTRUCTIVE
        if action and risk.is_read_only(self.name, {"action": action}):
            return READ
        return WRITE

    def confirmation_required(self, args: dict | None) -> bool:
        action = self.action_value(args)
        return bool(action) and action in CONFIRM_ACTIONS.get(self.name, frozenset())

    def declaration(self) -> dict:
        return {"name": self.name, "description": self.description,
                "parameters": self.parameters}


def build_spec(declaration: dict) -> ToolSpec:
    name = str(declaration.get("name") or "")
    params = declaration.get("parameters") or {"type": "OBJECT", "properties": {}}
    actions = _actions_from_declaration(declaration)
    read_only = bool(actions) and all(
        risk.is_read_only(name, {"action": action}) for action in actions
    )
    # A tool with no enumerated action (open_app, web_search, ...) is judged by
    # its declared read-only status and otherwise treated as side-effecting.
    if not actions:
        read_only = risk.is_read_only(name, {})
    side_effects = not read_only
    if actions and any(a in DESTRUCTIVE_ACTIONS.get(name, frozenset()) for a in actions):
        grade = DESTRUCTIVE
    elif read_only:
        grade = READ
    else:
        grade = WRITE
    confirm = bool(actions) and bool(CONFIRM_ACTIONS.get(name, frozenset()) & set(actions))
    verifier = "independent" if name in INDEPENDENT_VERIFICATION else ("self" if side_effects else "none")
    return ToolSpec(
        name=name,
        description=str(declaration.get("description") or ""),
        parameters=params,
        actions=actions,
        risk=grade,
        verifier=verifier,
        timeout_s=180.0 if name in {"software_manager", "excel", "ppt_studio", "dev_agent"} else 120.0,
        max_retries=1 if read_only else 0,
        side_effects=side_effects,
        requires_confirmation=confirm,
        model_selectable=name not in NON_MODEL_TOOLS,
    )


class ToolRegistry:
    """Immutable-by-convention catalogue with lookup and policy helpers."""

    def __init__(self, specs: Iterable[ToolSpec] = ()):
        self._specs: dict[str, ToolSpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: ToolSpec) -> None:
        if not spec.name or not _ACTION_TOKEN.fullmatch(spec.name):
            raise ValueError(f"Invalid tool identifier: {spec.name!r}")
        self._specs[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(str(name or ""))

    def __contains__(self, name: object) -> bool:
        return str(name) in self._specs

    def __len__(self) -> int:
        return len(self._specs)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._specs))

    def selectable(self) -> tuple[ToolSpec, ...]:
        return tuple(spec for spec in self._specs.values() if spec.model_selectable)

    def declarations(self) -> list[dict]:
        return [spec.declaration() for spec in self._specs.values()]

    def check(self, name: str, args: Any) -> tuple[ToolSpec | None, str]:
        """Resolve and validate one call.  Returns (spec, error)."""
        spec = self.get(name)
        if spec is None:
            return None, f"Tool '{name}' is not registered."
        error = spec.validate(args)
        if error:
            return None, error
        if spec.actions:
            action = spec.action_value(args if isinstance(args, dict) else {})
            if action and action not in spec.actions:
                return None, f"'{action}' is not a valid action for {name}."
        return spec, ""

    def candidate_values(self) -> str:
        """Compact, bounded catalogue for a decision prompt."""
        lines = []
        for spec in self.selectable():
            actions = f" [{', '.join(spec.actions)}]" if spec.actions else ""
            description = re.sub(r"\s+", " ", spec.description)[:150]
            lines.append(f"- {spec.name}{actions}: {description}")
        return "\n".join(lines)


def build_registry(declarations: Iterable[dict], extra: Iterable[dict] = ()) -> ToolRegistry:
    """Build the registry from the live declaration list (plugins included)."""
    seen: dict[str, dict] = {}
    for declaration in list(declarations) + list(extra):
        name = declaration.get("name")
        if isinstance(name, str) and name and name not in seen:
            seen[name] = declaration
    registry = ToolRegistry(build_spec(d) for d in seen.values())
    return registry


REGISTRY = build_registry([])
