# Stabilization status — Gemini decision engine

Branch: `stabilization/gemini-decision-engine` (not merged into `main`).

## Request path

```
user input
  -> core.decision.local_first.LocalFirstRouter     (zero API calls)
  -> core.decision.engine.GeminiDecisionEngine      (one structured request)
  -> core.decision.planner.StructuredPlanner        (validated, bounded)
  -> core.decision.executor.DeterministicExecutor   (Python executes)
  -> core.verify / independent verifier             (evidence)
  -> core.decision.controller.RequestController     (terminal state + reply)
```

Entry points: `core.agents.runtime.execute_turn_result` / `execute_turn`. The
dashboard uses the result's `TaskState` and natural `text`, so a cancelled or
failed turn always leaves the Working state.

## What is implemented

- `core/tool_registry.py` — one catalogue built from live declarations with
  risk, confirmation, verification, timeout, retry and side-effect metadata.
- `core/decision/schema.py` — typed `Decision`, `PlanStep`, `TaskState`,
  `TurnResult`; conversational intents may not carry actions.
- `core/decision/candidates.py` — values from installed apps, open windows and
  real folders; no invented names or paths.
- `core/decision/local_first.py` — deterministic English/Hinglish commands
  (apps, sites, volume, brightness, media, windows, camera, gesture, clipboard,
  folders, file search, status).
- `core/decision/engine.py` — official `google-genai` SDK, `response_json_schema`,
  model allowlist, no SDK function execution, one request per decision.
- `core/decision/planner.py` / `executor.py` — dependency validation, real
  previous outputs, duplicate side-effect prevention, read-only retries only,
  timeout + deadline, bounded replanning (default 1), verification downgrade.
- `core/decision/context.py` — application focus continuity and candidate
  follow-ups from real results.
- `core/decision/tasks.py` — the single terminal-state task store.
- Camera and gesture mouse remain OFF at startup; explicit commands only.

Removed (no remaining callers): `core/adaptive_router.py`,
`core/complexity_estimator.py`, `core/autonomous_agent.py`,
`core/provider_registry.py`, `core/inference/manager.py`,
`core/intelligence/complexity.py`, `core/intelligence/router.py`.

## Verification

`./.venv/Scripts/python.exe -m pytest tests` — 406 passed (87 new tests).
Coverage includes greetings/Hinglish, local commands with zero API calls,
single-decision actions, unregistered/invalid rejection, compound plans,
duplicate side effects, failure recovery, provider quota/timeout, cancellation,
terminal states, follow-ups, camera/gesture defaults and history restore.

## Unresolved blockers

1. **No live Gemini call was executed here.** No API key/network was used, so
   the engine was verified with an injected generator and model-policy checks.
   Run a real structured decision with a configured key before merging.
2. **LiveKit voice still routes by the Live model's function calling.** Voice and
   typed input share the same dispatcher, executor, verifier and task store, but
   a spoken turn does not yet pass through `RequestController` first.
3. **No physical hardware run.** Volume, brightness, camera and gesture paths are
   unit-tested with fakes; they were not exercised on this machine.
4. `core/agents/workflow.py` (specialist task graph) is still used by
   `MasterOrchestrator` and its tests. It is not on the new request path and can
   be retired once those callers migrate.
