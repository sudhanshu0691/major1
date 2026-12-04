"""Typed decisions, plans, task states and turn results.

The model may *propose*; only these validated objects are executed.  Every
invalid, ambiguous or unregistered proposal raises ``DecisionError`` instead of
silently degrading into an action.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class DecisionError(ValueError):
    """A decision was malformed, unregistered, ambiguous or unsupported."""


class IntentCategory(str, Enum):
    CONVERSATION = "conversation"
    KNOWLEDGE = "knowledge"
    REASONING = "reasoning"
    CODE = "code"
    MEMORY_RECALL = "memory_recall"
    DIRECT_ACTION = "direct_action"
    STRUCTURED_ACTION = "structured_action"
    COMPOUND_ACTION = "compound_action"
    COMPLEX_TASK = "complex_task"
    VISION = "vision"
    RESEARCH = "research"
    CLARIFICATION = "clarification"


#: Intents that must never reach the executor, even if the model supplies an action.
CONVERSATIONAL = frozenset({
    IntentCategory.CONVERSATION,
    IntentCategory.KNOWLEDGE,
    IntentCategory.REASONING,
    IntentCategory.CODE,
    IntentCategory.MEMORY_RECALL,
    IntentCategory.RESEARCH,
})

#: Intents that must carry at least one validated action or plan.
EXECUTION = frozenset({
    IntentCategory.DIRECT_ACTION,
    IntentCategory.STRUCTURED_ACTION,
    IntentCategory.COMPOUND_ACTION,
    IntentCategory.COMPLEX_TASK,
    IntentCategory.VISION,
})

ROUTE_KIND = {
    IntentCategory.CONVERSATION: "conversation",
    IntentCategory.KNOWLEDGE: "knowledge",
    IntentCategory.REASONING: "reasoning",
    IntentCategory.CODE: "code",
    IntentCategory.MEMORY_RECALL: "memory",
    IntentCategory.DIRECT_ACTION: "action",
    IntentCategory.STRUCTURED_ACTION: "action",
    IntentCategory.COMPOUND_ACTION: "compound",
    IntentCategory.COMPLEX_TASK: "task",
    IntentCategory.VISION: "action",
    IntentCategory.RESEARCH: "research",
    IntentCategory.CLARIFICATION: "clarification",
}

_STEP_ID = r"^[a-z][a-z0-9_]{0,31}$"


class TaskState(str, Enum):
    PENDING = "pending"
    EXECUTING = "executing"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in TERMINAL_STATES


TERMINAL_STATES = frozenset({
    TaskState.COMPLETED, TaskState.PARTIAL, TaskState.FAILED, TaskState.CANCELLED,
})


class ActionCall(BaseModel):
    """One registered tool invocation with validated arguments."""

    model_config = ConfigDict(extra="forbid")

    tool: str = Field(min_length=1, max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tool")
    @classmethod
    def _identifier(cls, value: str) -> str:
        value = value.strip()
        if not value.replace("_", "").isalnum() or not value[0].isalpha() or not value.islower():
            raise ValueError("tool identifiers are lowercase snake_case")
        return value


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=_STEP_ID)
    tool: str = Field(min_length=1, max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list, max_length=8)
    expected_output: str = Field(default="", max_length=300)
    verify: bool = True

    @field_validator("tool")
    @classmethod
    def _lower(cls, value: str) -> str:
        return value.strip()


class Decision(BaseModel):
    """A single schema-constrained model decision.

    ``confidence`` is intentionally absent: model-reported confidence is not a
    calibrated probability and must not gate execution.
    """

    model_config = ConfigDict(extra="forbid")

    intent: IntentCategory
    action: ActionCall | None = None
    plan: list[PlanStep] = Field(default_factory=list, max_length=10)
    needs_clarification: bool = False
    clarification: str | None = Field(default=None, max_length=400)
    reply: str | None = Field(default=None, max_length=4000)
    language: Literal["en", "hi", "hinglish", "other"] = "en"

    @model_validator(mode="after")
    def _coherent(self) -> "Decision":
        if self.needs_clarification:
            if not (self.clarification or "").strip():
                raise ValueError("clarification text is required when clarification is requested")
            if self.action is not None or self.plan:
                raise ValueError("a clarification decision must not carry actions")
            return self

        if self.intent in EXECUTION:
            if self.action is None and not self.plan:
                raise ValueError(f"{self.intent.value} needs an action or a plan")
            if self.action is not None and self.plan:
                raise ValueError("return either one action or a plan, not both")
            if self.intent in {IntentCategory.COMPOUND_ACTION, IntentCategory.COMPLEX_TASK} and not self.plan:
                raise ValueError(f"{self.intent.value} needs a multi-step plan")
        elif self.intent in CONVERSATIONAL:
            if self.action is not None or self.plan:
                raise ValueError("conversational intents must not carry actions")
        elif self.intent == IntentCategory.CLARIFICATION:
            raise ValueError("use needs_clarification for a clarification decision")

        ids = [step.id for step in self.plan]
        if len(ids) != len(set(ids)):
            raise ValueError("plan step ids must be unique")
        for index, step in enumerate(self.plan):
            duplicates = set(step.depends_on) - set(ids[:index])
            if duplicates:
                raise ValueError(f"step {step.id} depends on unknown or later steps: {sorted(duplicates)}")
        return self

    @property
    def has_execution(self) -> bool:
        return self.action is not None or bool(self.plan)


class StepOutcome(BaseModel):
    """Actual evidence for one executed step."""

    model_config = ConfigDict(extra="forbid")

    id: str
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    status: Literal["DONE", "UNVERIFIED", "FAILED", "CANCELLED", "SKIPPED"]
    message: str = ""
    evidence: str = ""
    attempts: int = 1
    duration_ms: int = 0


class TurnResult(BaseModel):
    """Terminal outcome of one user request."""

    model_config = ConfigDict(extra="forbid")

    status: TaskState
    text: str
    intent: IntentCategory = IntentCategory.CONVERSATION
    steps: list[StepOutcome] = Field(default_factory=list)
    clarification: str | None = None
    api_requests: int = 0
    task_id: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == TaskState.COMPLETED

    def to_llm(self) -> str:
        """Legacy brain-style report for callers that still log [DONE]/[FAILED]."""
        label = {
            TaskState.COMPLETED: "DONE",
            TaskState.PARTIAL: "UNVERIFIED",
            TaskState.FAILED: "FAILED",
            TaskState.CANCELLED: "CANCELLED",
        }.get(self.status, "UNVERIFIED")
        return f"[{label}] {self.text}"
