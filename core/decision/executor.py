"""One deterministic executor.

Every side effect in a request runs here, in Python, through the trusted
dispatcher.  The model never executes anything: it only proposed the plan that
this module validates against plan invariants and then runs step by step.

Guarantees:

* dependents read *actual* previous outputs (``{{step}}`` / ``{{step.key}}``)
* a side effect is never executed twice in one request
* read-only steps may retry on a transient failure; writes never retry
* per-step timeout, cancellation and a whole-plan deadline
* independent verification downgrades an unconfirmed [DONE]
* progress detection stops a stalled plan instead of looping
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Any, Callable

from core import verify as _verify
from core.decision.planner import ExecutionPlan, PlanStep, ReplanBudget
from core.decision.schema import StepOutcome, TaskState
from core.result import ActionResult, coerce_side_effect
from core.tool_registry import ToolRegistry

_REF = re.compile(r"\{\{\s*([a-z][a-z0-9_]{0,31})(?:\.([a-z0-9_]{1,40}))?\s*\}\}")
_TAGGED = ("[DONE]", "[FAILED]", "[UNVERIFIED]", "[CANCELLED]")
_TRANSIENT = re.compile(r"timed? ?out|timeout|429|503|502|temporar|connection (?:reset|refused|aborted)", re.I)


class StepReferenceError(ValueError):
    pass


@dataclass
class ExecutionOutcome:
    status: TaskState
    steps: list[StepOutcome] = field(default_factory=list)
    halted: str = ""
    replans: int = 0

    @property
    def evidence(self) -> str:
        return "\n".join(f"{s.id}/{s.tool}: {s.status} {s.message[:160]}" for s in self.steps)


def _stringify(result: Any) -> str:
    if isinstance(result, ActionResult):
        return result.to_llm()
    return "" if result is None else str(result).strip()


def _tag(text: str) -> str:
    for marker in _TAGGED:
        if text.startswith(marker):
            return marker.strip("[]")
    return ""


class DeterministicExecutor:
    def __init__(
        self,
        registry: ToolRegistry,
        dispatch: Callable[[str, dict], str],
        *,
        verifier: _verify.Deps | None = None,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = lambda _: None,
        max_replans: int = 1,
    ) -> None:
        self.registry = registry
        self.dispatch = dispatch
        self.verifier = verifier or _verify.default_deps(dispatch)
        self._clock = clock
        self._log = log
        self._replans = ReplanBudget(max_replans=max_replans)

    # -- references ------------------------------------------------------
    @staticmethod
    def _resolve_reference(key: str, field: str | None, outputs: dict[str, str]) -> str:
        if key not in outputs:
            raise StepReferenceError(f"reference to step '{key}' has no result yet")
        raw = outputs[key]
        if field is None:
            return raw.strip()
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and field in parsed:
            return str(parsed[field])
        match = re.search(rf"[\"']?{re.escape(field)}[\"']?\s*[:=]\s*[\"']?([^\n,\"']+)", raw)
        if match:
            return match.group(1).strip()
        raise StepReferenceError(f"step '{key}' result has no '{field}' value")

    def resolve_arguments(self, arguments: dict, outputs: dict[str, str]) -> dict:
        def walk(value: Any) -> Any:
            if isinstance(value, str):
                def replace(match):
                    return self._resolve_reference(match.group(1), match.group(2), outputs)
                resolved = _REF.sub(replace, value)
                return resolved
            if isinstance(value, dict):
                return {key: walk(item) for key, item in value.items()}
            if isinstance(value, list):
                return [walk(item) for item in value]
            return value

        return walk(dict(arguments or {}))

    # -- one step --------------------------------------------------------
    def _invoke(self, tool: str, args: dict, timeout_s: float) -> tuple[str, bool]:
        """Run one tool with a hard timeout. Returns (text, timed_out)."""
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mark-exec")
        future = pool.submit(self.dispatch, tool, args)
        try:
            return _stringify(future.result(timeout=timeout_s)), False
        except FutureTimeout:
            pool.shutdown(wait=False, cancel_futures=True)
            return f"[UNVERIFIED] {tool} timed out after {timeout_s:.0f}s; inspect side effects before retrying.", True
        except Exception as exc:
            return f"[FAILED] {tool} raised {type(exc).__name__}: {exc}"[:400], False
        finally:
            pool.shutdown(wait=False)

    def _normalise(self, tool: str, spec, text: str) -> str:
        tag = _tag(text)
        if tag:
            return text
        if spec.side_effects:
            return coerce_side_effect(tool, text)
        if not text:
            return "[UNVERIFIED] The tool returned no data."
        return "[DONE] " + text

    def _verify(self, step: PlanStep, spec, verified: bool) -> tuple[str, str]:
        """Return (outcome_delta, evidence). delta is '', 'DONE', 'UNVERIFIED' or 'FAILED'."""
        if not verified or spec.verifier != "independent":
            return ("DONE" if verified else "UNVERIFIED"), ""
        try:
            verdict = _verify.verify_step(step.tool, step.arguments, self.verifier)
        except Exception as exc:
            return "UNVERIFIED", f"verifier error: {type(exc).__name__}"
        if verdict.status == _verify.PASS:
            return "DONE", verdict.line()
        if verdict.status == _verify.FAIL:
            return "FAILED", verdict.line()
        return "UNVERIFIED", verdict.line()

    # -- plan ------------------------------------------------------------
    def execute(self, plan: ExecutionPlan, *, cancelled: Callable[[], bool] | None = None,
                context=None) -> ExecutionOutcome:
        started = self._clock()
        outputs: dict[str, str] = {}
        outcomes: list[StepOutcome] = []
        executed: set[tuple[str, str]] = set()
        last_fingerprint = ""
        halted = ""
        cancelled = cancelled or (lambda: False)

        for index, step in enumerate(plan.steps):
            if cancelled():
                outcomes.append(StepOutcome(id=step.id, tool=step.tool, arguments=step.arguments,
                                            status="CANCELLED", message="Request cancelled."))
                halted = "cancelled"
                break
            if self._clock() - started > plan.deadline_s:
                outcomes.append(StepOutcome(id=step.id, tool=step.tool, arguments=step.arguments,
                                            status="FAILED", message="Plan deadline exceeded."))
                halted = "deadline"
                break
            spec = self.registry.get(step.tool)
            if spec is None:
                outcomes.append(StepOutcome(id=step.id, tool=step.tool, arguments=step.arguments,
                                            status="FAILED", message="Tool is no longer registered."))
                halted = "unregistered"
                break
            try:
                args = self.resolve_arguments(step.arguments, outputs)
            except StepReferenceError as exc:
                outcomes.append(StepOutcome(id=step.id, tool=step.tool, arguments=step.arguments,
                                            status="FAILED", message=str(exc)))
                halted = "unresolved-reference"
                break

            signature = (step.tool, json.dumps(args, sort_keys=True, default=str))
            if spec.side_effects and signature in executed:
                outcomes.append(StepOutcome(id=step.id, tool=step.tool, arguments=args,
                                            status="SKIPPED",
                                            message="Identical side effect already executed in this request."))
                outputs[step.id] = "[UNVERIFIED] already executed"
                continue
            if spec.side_effects:
                executed.add(signature)

            self._log(f"[exec] {step.id}: {step.tool}")
            attempts = 0
            text = ""
            timed_out = False
            for attempt in range(1 + (spec.max_retries if not spec.side_effects else 0)):
                attempts = attempt + 1
                if cancelled():
                    text, timed_out = "[CANCELLED] Request cancelled.", False
                    break
                text, timed_out = self._invoke(step.tool, args, spec.timeout_s)
                if not (_TRANSIENT.search(text) and not spec.side_effects):
                    break
            text = self._normalise(step.tool, spec, text)
            status = _tag(text) or "UNVERIFIED"

            evidence = ""
            if status == "DONE" and step.verify:
                delta, evidence = self._verify(step, spec, True)
                if delta == "FAILED":
                    status = "FAILED"
                    text = "[FAILED] Independent verification disagreed. " + evidence
                elif delta == "UNVERIFIED":
                    status = "UNVERIFIED"
                    text = text if text.startswith("[UNVERIFIED]") else "[UNVERIFIED] " + text[6:].strip()

            outputs[step.id] = text
            outcome = StepOutcome(id=step.id, tool=step.tool, arguments=args, status=status,
                                  message=text.replace("\n", " ")[:400], evidence=evidence,
                                  attempts=attempts)
            outcomes.append(outcome)
            if context is not None:
                try:
                    context.observe(step.tool, args, text)
                except Exception:
                    pass

            fingerprint = f"{step.tool}:{text[:120]}"
            if spec.side_effects:
                if fingerprint == last_fingerprint:
                    halted = "no-progress"
                    break
                last_fingerprint = fingerprint
            if status in {"FAILED", "CANCELLED"}:
                halted = "step-failed"
                remaining = list(plan.steps[index + 1:])
                resumed = self._maybe_replan(plan, step, text, remaining, cancelled, context)
                if resumed is not None:
                    return resumed
                break

        statuses = [outcome.status for outcome in outcomes]
        if "CANCELLED" in statuses:
            overall = TaskState.CANCELLED
        elif outcomes and all(s == "DONE" for s in statuses):
            overall = TaskState.COMPLETED
        elif any(s in {"DONE", "SKIPPED", "UNVERIFIED"} for s in statuses):
            # Something ran, but at least one step failed or was not confirmed.
            overall = TaskState.PARTIAL
        else:
            overall = TaskState.FAILED
        if halted == "deadline" and overall == TaskState.COMPLETED:
            overall = TaskState.PARTIAL
        return ExecutionOutcome(overall, outcomes, halted, self._replans.used)

    def _maybe_replan(self, plan: ExecutionPlan, failed: PlanStep, error: str,
                      remaining: list[PlanStep], cancelled, context) -> ExecutionOutcome | None:
        """Resume steps that do not depend on the failed one.  Bounded, never recursive."""
        independent = [step for step in remaining if failed.id not in step.depends_on]
        if not independent:
            return None
        tail = self._planner_or_none().replan(self._replans, failed, error, independent)
        if tail is None:
            return None
        self._log(f"[exec] bounded replan: {len(tail)} independent step(s) remain")
        resumed = self.execute(tail, cancelled=cancelled, context=context)
        # Preserve the original failure so the report never hides it.
        first = ExecutionOutcome(TaskState.FAILED, [StepOutcome(
            id=failed.id, tool=failed.tool, arguments=failed.arguments, status="FAILED",
            message=error.replace("\n", " ")[:400])], "step-failed")
        combined = first.steps + resumed.steps
        if resumed.status == TaskState.CANCELLED:
            status = TaskState.CANCELLED
        elif resumed.status == TaskState.FAILED:
            status = TaskState.FAILED if not any(s.status == "DONE" for s in combined) else TaskState.PARTIAL
        else:
            # The original step still failed, so a resumed success is partial.
            status = TaskState.PARTIAL
        return ExecutionOutcome(status, combined, resumed.halted or "replanned", self._replans.used)

    def _planner_or_none(self):
        from core.decision.planner import StructuredPlanner

        return StructuredPlanner(self.registry)

    # -- convenience -----------------------------------------------------
    def run(self, tool: str, arguments: dict, *, cancelled=None, context=None) -> ExecutionOutcome:
        from core.decision.schema import IntentCategory

        plan = ExecutionPlan(IntentCategory.DIRECT_ACTION,
                             (PlanStep(id="action", tool=tool, arguments=dict(arguments or {})),))
        return self.execute(plan, cancelled=cancelled, context=context)
