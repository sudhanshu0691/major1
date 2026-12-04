"""Bounded, validated execution plans.

The planner does not call a model.  It validates what the decision engine
proposed: registered tools, typed arguments, resolvable dependencies, no
duplicate side effects and a hard operation budget.  Replanning is explicit,
counted and capped - there is no recursive planning loop.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from core.decision.schema import Decision, DecisionError, IntentCategory, PlanStep
from core.tool_registry import ToolRegistry

_REF = re.compile(r"\{\{\s*([a-z][a-z0-9_]{0,31})(?:\.[a-z0-9_]{1,40})?\s*\}\}")


class PlanError(DecisionError):
    pass


@dataclass(frozen=True)
class ExecutionPlan:
    intent: IntentCategory
    steps: tuple[PlanStep, ...]
    deadline_s: float = 180.0
    replans: int = 0

    def __len__(self) -> int:
        return len(self.steps)


@dataclass
class ReplanBudget:
    max_replans: int = 1
    used: int = field(default=0)

    def consume(self) -> bool:
        if self.used >= self.max_replans:
            return False
        self.used += 1
        return True


class StructuredPlanner:
    def __init__(self, registry: ToolRegistry, *, max_steps: int = 8, deadline_s: float = 180.0) -> None:
        self.registry = registry
        self.max_steps = max(1, min(int(max_steps), 10))
        self.deadline_s = max(5.0, float(deadline_s))

    def build(self, decision: Decision, *, deadline_s: float | None = None) -> ExecutionPlan:
        steps = list(decision.plan)
        if decision.action is not None:
            steps = [PlanStep(id="action", tool=decision.action.tool,
                              arguments=decision.action.arguments)]
        if not steps:
            raise PlanError("the decision contains no executable step")
        if len(steps) > self.max_steps:
            raise PlanError(f"plan has {len(steps)} steps; the limit is {self.max_steps}")

        seen_ids: list[str] = []
        signatures: set[tuple[str, str]] = set()
        for index, step in enumerate(steps):
            spec = self.registry.get(step.tool)
            if spec is None:
                raise PlanError(f"unregistered tool '{step.tool}'")
            if not spec.model_selectable:
                raise PlanError(f"'{step.tool}' may not be planned")
            error = spec.validate(step.arguments)
            if error:
                raise PlanError(error)
            if spec.actions:
                action = spec.action_value(step.arguments)
                if action and action not in spec.actions:
                    raise PlanError(f"'{action}' is not valid for {step.tool}")
            missing = [dep for dep in step.depends_on if dep not in seen_ids]
            if missing:
                raise PlanError(f"step {step.id} depends on unknown or later steps: {missing}")
            if spec.side_effects:
                signature = (step.tool, json.dumps(step.arguments, sort_keys=True, default=str))
                if signature in signatures:
                    raise PlanError("the plan repeats the same side effect")
                signatures.add(signature)
            for ref in _REF.findall(json.dumps(step.arguments, default=str)):
                if ref not in seen_ids:
                    raise PlanError(f"step {step.id} references unknown step '{ref}'")
            seen_ids.append(step.id)
        return ExecutionPlan(decision.intent, tuple(steps),
                             max(5.0, float(deadline_s or self.deadline_s)))

    def replan(self, budget: ReplanBudget, failed_step: PlanStep, error: str,
               remaining: list[PlanStep]) -> ExecutionPlan | None:
        """Resume the unaffected tail of a plan, at most ``max_replans`` times."""
        if not budget.consume():
            return None
        tail = [step for step in remaining if step.id != failed_step.id]
        if not tail:
            return None
        return ExecutionPlan(IntentCategory.COMPLEX_TASK, tuple(tail), replans=budget.used)
