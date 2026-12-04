"""MARK's decision architecture.

User input -> local-first resolution -> structured Gemini decision when needed
-> validated deterministic execution -> independent verification -> natural
reply and persistent memory.

The modules are deliberately separate so each part can be tested without a
provider, a desktop, or the other parts:

* ``schema``      typed decision, plan, task state and turn result
* ``candidates``  values generated from the real machine (apps, windows, paths)
* ``local_first`` deterministic commands resolved without any API call
* ``engine``      one schema-constrained Gemini decision request
* ``planner``     bounded, validated execution plan
* ``executor``    deterministic Python execution with verification
* ``context``     application-aware focus continuity
* ``tasks``       single authoritative task-state store
* ``controller``  the one request controller for typed and voice input
"""
from core.decision.schema import (  # noqa: F401
    ActionCall,
    Decision,
    IntentCategory,
    PlanStep,
    StepOutcome,
    TaskState,
    TurnResult,
)
