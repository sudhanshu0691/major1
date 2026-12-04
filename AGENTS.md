# MARK — agent notes

Windows-first Python desktop assistant. Always use the project interpreter; plain `python` is not the venv.

## Commands

```bash
./.venv/Scripts/python.exe -m pytest tests        # full suite; no admin required
./.venv/Scripts/python.exe setup.py --doctor       # preflight / dependency check
./.venv/Scripts/python.exe main.py                 # dashboard (GUI)
```

`conftest.py` points pytest at a private temp root because the user's
`%TEMP%\pytest-of-<user>\pytest-current` junction is broken and cannot be removed
without administrator rights. Do not remove that workaround.

## Layout

- `core/decision/` — the request path: local-first router, schema-constrained
  Gemini decision engine, bounded planner, deterministic executor, application
  context and the single request controller. Typed and voice turns enter through
  `core/agents/runtime.execute_turn_result`.
- `core/tool_registry.py` — one catalogue of registered tools with risk,
  verification, timeout, retry and side-effect metadata built from the live
  declarations (plugins included).
- `core/` — bounded plan/act/verify brain for complex goals (`brain.py`), cloud
  routing/retries (`llm.py`), request budgets and circuit breakers
  (`providers.py`), path policy (`paths.py`, `permissions.py`), plugin loading
  and safety (`plugins.py`, `plugin_safety.py`).
- `plugins/<name>/plugin.py` — hot-loaded capabilities; bundled ones are
  fingerprint-verified.
- `actions/` — OS/browser/media actions; `ui.py` / `mark_orb.py` — desktop UI.
- `tests/` — pytest suite; `docs/` — status and acceptance notes.

## Conventions

- Path policy allows writes only under the user's Desktop, Downloads and Music.
  Bare filenames resolve to the Desktop; use `core.paths.resolve_user_path` for
  any user-facing path so tools, the safety guard and verification agree.
- Cloud work is free-tier only: `cloud_limits.requests_per_task` caps requests,
  `providers` opens a circuit breaker on 429/5xx, and `core/brain.py` retries
  transient outages and reports `PARTIAL` when completed steps exist.
- Model names live in `config/llm.json` (single source). `config/runtime.env`
  holds secrets and machine-specific toggles, not duplicate model settings.
- After editing a bundled plugin, refresh its digest in
  `config/bundled_plugins.json` with SHA-256 over the source bytes after
  converting CRLF to LF, otherwise the plugin refuses to load.
- Excel formulas are written by openpyxl without cached values; the `recalculate`
  action drives Microsoft Excel by COM (default on Windows) or LibreOffice.
- Deterministic commands resolve locally before any provider call; ordinary
  conversation never enters the planner. A structured action should cost one
  Gemini decision request, and the model never executes a tool itself — only
  validated Python does, through `core/decision/executor.py`.
- The camera and gesture mouse are OFF at startup. Only an explicit user command
  (`camera on`, `enable gesture mouse`) or UI action may start them, and stopping
  the camera must release the shared `actions.camera_source.CAMERA`.
- Never commit `config/api_keys.json`, `config/runtime.env`, `memory/` or runtime
  `data/`.
