"""
Plugin system.

Bundled or explicitly trusted Python plugins load from the plugins directory.
Discovery checks the source fingerprint before importing a plugin.

A plugin file looks like this (see plugins/_template.py):

    NAME = "my_tool"
    DESCRIPTION = "what it does"

    DECLARATION = {                       # Gemini function declaration
        "name": "my_tool",
        "description": "...",
        "parameters": {"type": "OBJECT", "properties": {...}, "required": []},
    }

    def run(args: dict, ctx) -> str:      # return text or core.result.ActionResult
        ...

A file may expose several tools with  TOOLS = [{"declaration": {...}, "run": fn}, ...]
and optional hooks:  on_load(ctx)   on_notification(note, ctx)   on_unload(ctx)
Files or folders starting with "_" are ignored.  A folder plugin uses plugins/<name>/plugin.py.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import inspect
import json
import os
import re
import sys
import tempfile
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor, TimeoutError, Future
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

from core.result import ActionResult

PLUGIN_DIR = Path(__file__).resolve().parent.parent / "plugins"
_TRUST_DIR = PLUGIN_DIR.parent / "config"
_MAX_SOURCE_BYTES = 2 * 1024 * 1024


def _source_metadata(source: bytes) -> dict:
    """Read literal plugin labels without executing imports or other plugin code."""
    values = {}
    missing = object()

    def literal(node):
        if isinstance(node, ast.Name):
            return values.get(node.id, missing)
        if isinstance(node, ast.Dict):
            result = {}
            for key, value in zip(node.keys, node.values):
                k, v = literal(key), literal(value)
                if isinstance(k, str) and v is not missing:
                    result[k] = v
            return result
        if isinstance(node, (ast.List, ast.Tuple)):
            return [value for item in node.elts if (value := literal(item)) is not missing]
        try:
            return ast.literal_eval(node)
        except (ValueError, TypeError):
            return missing

    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            targets, expression = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, expression = [node.target], node.value
        else:
            continue
        value = literal(expression)
        if value is not missing:
            for target in targets:
                if isinstance(target, ast.Name):
                    values[target.id] = value
    metadata = values.get("METADATA", {})
    if not isinstance(metadata, dict):
        metadata = {}
    tools = []
    declaration = values.get("DECLARATION", {})
    if isinstance(declaration, dict) and isinstance(declaration.get("name"), str):
        tools.append(declaration["name"])
    specs = values.get("TOOLS", [])
    for tool in specs if isinstance(specs, list) else []:
        decl = tool.get("declaration", {}) if isinstance(tool, dict) else {}
        if isinstance(decl, dict) and isinstance(decl.get("name"), str):
            tools.append(decl["name"])
    default_description = declaration.get("description", "") if isinstance(declaration, dict) else ""
    return {
        "name": values.get("NAME") if isinstance(values.get("NAME"), str) else "",
        "description": str(values.get("DESCRIPTION", default_description)),
        "version": str(metadata.get("version", "1.0.0")),
        "tools": sorted(set(tools)),
        "source_enabled": values.get("ENABLED", True) is not False,
    }


def _trusted_plugins():
    fingerprints = {}
    for filename in ("bundled_plugins.json", "trusted_plugins.json"):
        try:
            manifest = json.loads((_TRUST_DIR / filename).read_text(encoding="utf-8"))
            if not isinstance(manifest, dict):
                raise ValueError("Expected a path-to-SHA256 mapping")
            fingerprints.update({
                name: digest for name, digest in manifest.items()
                if isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)
            })
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            print(f"[plugin] Cannot read {filename}: {type(exc).__name__}")
    return fingerprints


def _verified_source(path, fingerprints):
    relative = path.relative_to(PLUGIN_DIR).as_posix()
    if path.resolve() != PLUGIN_DIR.resolve() / relative:
        raise ValueError("Plugin paths must resolve to their declared location.")
    expected = fingerprints.get(relative)
    if not expected:
        raise ValueError("Plugin is untrusted. OS sandbox execution is unavailable.")
    with path.open("rb") as source_file:
        source = source_file.read(_MAX_SOURCE_BYTES + 1)
    if len(source) > _MAX_SOURCE_BYTES:
        raise ValueError("Plugin source exceeds the size limit.")
    if hashlib.sha256(source.replace(b"\r\n", b"\n")).hexdigest() != expected:
        raise ValueError("Plugin source changed since approval.")
    return source


class PluginContext:
    """Handed to every plugin so it can talk to Mark."""

    def __init__(self, ui=None, speak: Callable[[str], None] | None = None,
                 call_tool: Callable[[str, dict], str] | None = None, base_dir: Path | None = None,
                 permissions: set[str] | None = None, call_tool_cancellable=None):
        self.ui = ui
        self._speak = speak
        self._call_tool = call_tool
        self._call_tool_cancellable = call_tool_cancellable
        self.base_dir = base_dir or PLUGIN_DIR.parent
        self.plugin_dir = PLUGIN_DIR
        self.permissions = permissions or set()
        self.cancelled = threading.Event()

    def log(self, text: str) -> None:
        if self.ui:
            self.ui.write_log(f"[plugin] {text}")
        print(f"[plugin] {text}")

    def speak(self, text: str) -> None:
        """Make Mark say something (it will phrase it naturally)."""
        if self._speak and not self.cancelled.is_set():
            self._speak(text)

    def call_tool(self, name: str, args: dict | None = None) -> str:
        """Run any other Mark tool (open_app, file_controller, whatsapp ...)."""
        if self.cancelled.is_set():
            return "[CANCELLED] plugin invocation is no longer active"
        if not self._call_tool and not self._call_tool_cancellable:
            return "[FAILED] tool bridge not ready"
        if "*" not in self.permissions and name not in self.permissions:
            return f"[FAILED] permission denied for tool '{name}'"
        if self._call_tool_cancellable:
            return self._call_tool_cancellable(name, args or {}, self.cancelled)
        return self._call_tool(name, args or {})


class _Loaded:
    def __init__(self, name: str, path: Path, module: ModuleType, tools: dict[str, dict]):
        self.name, self.path, self.module, self.tools = name, path, module, tools
        raw = getattr(module, "METADATA", {})
        self.metadata = raw if isinstance(raw, dict) else {}
        self.version = str(self.metadata.get("version", "1.0.0"))
        self.permissions = set(self.metadata.get("permissions", []))
        self.capabilities = list(self.metadata.get("capabilities", []))
        self.timeout = max(0.1, min(float(self.metadata.get("timeout", 30)), 300))
        self.health = "unknown"
        self.isolated = self.metadata.get("execution") == "process"
        self.unloaded = False


class PluginManager:
    def __init__(self, ctx: PluginContext):
        self.ctx = ctx
        self.loaded: dict[str, _Loaded] = {}     # plugin name -> loaded
        self.errors: dict[str, str] = {}         # file -> error text
        self._mtimes: dict[str, int] = {}
        self._trust = {}
        self._enabled: dict[str, bool] = {}
        self._catalog: dict[str, dict] = {}
        self._state_path = _TRUST_DIR / "plugin_state.json"
        self._state_stamp = self._stamp(self._state_path)
        self._state_error = ""
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._inflight: dict[str, tuple[Future, PluginContext]] = {}
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix='mark-plugin')
        self.on_change: Callable[[], None] | None = None
        self.is_task_active: Callable[[], bool] | None = None
        PLUGIN_DIR.mkdir(exist_ok=True)

    def _read_enabled(self) -> dict[str, bool]:
        try:
            state = json.loads(self._state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(state, dict) or any(
            not isinstance(key, str) or type(value) is not bool
            for key, value in state.items()
        ):
            raise ValueError("Plugin state must map plugin source paths to true or false.")
        return state

    def _save_enabled(self, state: dict[str, bool]) -> None:
        """Replace the preference file only once the entire new file is durable."""
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self._state_path.parent,
                prefix=".plugin_state-", suffix=".tmp", delete=False,
            ) as stream:
                temporary = Path(stream.name)
                json.dump(state, stream, indent=2, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self._state_path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _busy(self) -> bool:
        return bool(self._inflight or (self.is_task_active and self.is_task_active()))

    def _record_source(self, path: Path, source: bytes) -> dict:
        plugin_id = path.relative_to(PLUGIN_DIR).as_posix()
        record = _source_metadata(source)
        record["name"] = record["name"] or (path.parent.name if path.name == "plugin.py" else path.stem)
        self._catalog[plugin_id] = record
        return record

    def _notify_changed(self) -> None:
        if self.on_change:
            try:
                self.on_change()
            except Exception as exc:
                print(f"[plugin] change callback failed: {type(exc).__name__}")

    def _context_for(self, loaded: _Loaded) -> PluginContext:
        from copy import copy
        context = copy(self.ctx)
        context.permissions = set(loaded.permissions)
        context.cancelled = threading.Event()
        return context

    # ── discovery ────────────────────────────────────────────────────────────
    def _files(self) -> list[Path]:
        out = []
        for p in sorted(PLUGIN_DIR.iterdir()):
            if p.name.startswith(("_", ".")):
                continue
            if p.is_file() and p.suffix == ".py":
                out.append(p)
            elif p.is_dir() and (p / "plugin.py").exists():
                out.append(p / "plugin.py")
        return out

    @staticmethod
    def _stamp(p: Path) -> int:
        try:
            return p.stat().st_mtime_ns
        except OSError:
            return 0

    # ── loading ──────────────────────────────────────────────────────────────
    @staticmethod
    def _validate_declaration(decl: dict, path: Path) -> None:
        parameters = decl.get("parameters")
        if not isinstance(parameters, dict):
            raise ValueError(f"{path.name}: declaration parameters must be an object")
        if "properties" in parameters:
            schema_type = str(parameters.get("type", "")).upper()
            if schema_type != "OBJECT":
                raise ValueError(
                    f"{path.name}: declaration '{decl.get('name')}' has properties "
                    "but parameters.type is not OBJECT"
                )
            if not isinstance(parameters["properties"], dict):
                raise ValueError(
                    f"{path.name}: declaration '{decl.get('name')}' properties must be an object"
                )

    def _load_file(self, path: Path, *, source: bytes | None = None) -> None:
        key = str(path)
        pname = path.parent.name if path.name == "plugin.py" else path.stem
        mod = None
        previous_module = None
        registered = False
        try:
            if source is not None and _source_metadata(source)["source_enabled"] is False:
                self.errors.pop(key, None)
                return
            spec = importlib.util.spec_from_file_location(f"mark_plugin_{pname}", path)
            if spec is None or spec.loader is None:
                raise ImportError("cannot create import spec")
            mod = importlib.util.module_from_spec(spec)
            # Dataclasses and other annotations resolve their owning module
            # through sys.modules while a plugin is being executed.
            previous_module = sys.modules.get(spec.name)
            sys.modules[spec.name] = mod
            exec(compile(source if source is not None else path.read_bytes(), str(path), "exec"), mod.__dict__)
            if getattr(mod, "ENABLED", True) is False:
                try:
                    plugin_id = path.relative_to(PLUGIN_DIR).as_posix()
                    if plugin_id in self._catalog:
                        self._catalog[plugin_id]["source_enabled"] = False
                except ValueError:
                    pass
                self.errors.pop(key, None)
                return
            tools: dict[str, dict] = {}
            specs = list(getattr(mod, "TOOLS", []))
            if hasattr(mod, "DECLARATION") and hasattr(mod, "run"):
                specs.append({"declaration": mod.DECLARATION, "run": mod.run})
            for s in specs:
                decl, fn = s.get("declaration"), s.get("run")
                if not isinstance(decl, dict) or "name" not in decl or not callable(fn):
                    raise ValueError("each tool needs a 'declaration' dict with a name, and a callable 'run'")
                self._validate_declaration(decl, path)
                if decl["name"] in tools:
                    raise ValueError(f"duplicate tool name '{decl['name']}'")
                tools[decl["name"]] = {"declaration": decl, "run": fn}
            if not tools and not hasattr(mod, "on_notification"):
                raise ValueError("plugin defines no tools (need DECLARATION+run or TOOLS)")
            name = getattr(mod, "NAME", pname)
            if name in self.loaded:
                raise ValueError(f"duplicate plugin name '{name}'")
            loaded = _Loaded(name, path, mod, tools)
            loaded.source_digest = hashlib.sha256(source).digest() if source is not None else None
            if hasattr(mod, "health_check"):
                health = mod.health_check(self._context_for(loaded))
                loaded.health = "healthy" if health is not False else "unhealthy"
            else:
                loaded.health = "healthy"
            if hasattr(mod, "on_load"):
                mod.on_load(self._context_for(loaded))
            self.loaded[name] = loaded
            registered = True
            self.errors.pop(key, None)
        except Exception as e:
            self.errors[key] = f"{type(e).__name__}: {e}"
            print(f"[plugin] ❌ {path.name}: {e}")
            traceback.print_exc()
        finally:
            if mod is not None and not registered and sys.modules.get(mod.__name__) is mod:
                if previous_module is None:
                    sys.modules.pop(mod.__name__, None)
                else:
                    sys.modules[mod.__name__] = previous_module

    def load_all(self, builtin_names: set[str] | None = None) -> None:
        with self._lock:
            if self._stop.is_set() or self._busy():
                return
            self._builtin = builtin_names if builtin_names is not None else getattr(self, "_builtin", set())
            for l in list(self.loaded.values()):
                self._unload(l)
            self.loaded.clear()
            self.errors.clear()
            self._mtimes.clear()
            self._catalog.clear()
            try:
                self._enabled = self._read_enabled()
                self._state_error = ""
            except (OSError, ValueError) as exc:
                self._state_error = f"Cannot read plugin preferences: {exc}"
            self._state_stamp = self._stamp(self._state_path)
            self._trust = _trusted_plugins()
            for f in self._files():
                self._mtimes[str(f)] = self._stamp(f)
                try:
                    source = _verified_source(f, self._trust)
                    record = self._record_source(f, source)
                except (OSError, ValueError, SyntaxError) as exc:
                    self.errors[str(f)] = str(exc)
                    continue
                plugin_id = f.relative_to(PLUGIN_DIR).as_posix()
                if self._state_error:
                    self.errors[str(f)] = self._state_error
                    continue
                if not self._enabled.get(plugin_id, True) or not record["source_enabled"]:
                    continue
                self._load_file(f, source=source)
            self._drop_conflicts()
            names = ", ".join(self.loaded) or "none"
            print(f"[plugin] loaded: {names}")

    def _unload(self, l: _Loaded) -> None:
        if l.unloaded:
            return
        l.unloaded = True
        try:
            if hasattr(l.module, "on_unload"):
                l.module.on_unload(self._context_for(l))
        except Exception:
            pass
        finally:
            if sys.modules.get(l.module.__name__) is l.module:
                sys.modules.pop(l.module.__name__, None)

    def _drop_conflicts(self) -> None:
        seen: set[str] = set(getattr(self, "_builtin", set()))
        for l in self.loaded.values():
            for tname in list(l.tools):
                if tname in seen:
                    msg = f"tool name '{tname}' already exists - this tool was skipped"
                    self.errors[str(l.path)] = msg
                    print(f"[plugin] ⚠️ {l.path.name}: {msg}")
                    del l.tools[tname]
                else:
                    seen.add(tname)

    # ── queries ──────────────────────────────────────────────────────────────
    def declarations(self) -> list[dict]:
        with self._lock:
            return [t["declaration"] for l in self.loaded.values() for t in l.tools.values()]

    def list_plugins(self) -> list[dict]:
        """Return a stable inventory, including disabled and failed plugins."""
        with self._lock:
            by_path = {str(item.path): item for item in self.loaded.values()}
            records = []
            for path in self._files():
                plugin_id = path.relative_to(PLUGIN_DIR).as_posix()
                cached = self._catalog.get(plugin_id, {})
                loaded = by_path.get(str(path))
                enabled = self._enabled.get(plugin_id, True)
                source_enabled = cached.get("source_enabled", True)
                error = self.errors.get(str(path), "")
                records.append({
                    "id": plugin_id,
                    "name": loaded.name if loaded else cached.get("name", path.parent.name if path.name == "plugin.py" else path.stem),
                    "description": str(getattr(loaded.module, "DESCRIPTION", "")) if loaded else cached.get("description", ""),
                    "enabled": enabled,
                    "loaded": loaded is not None,
                    "health": ("error" if error else loaded.health if loaded else
                               "disabled" if not enabled or not source_enabled else "not loaded"),
                    "version": loaded.version if loaded else cached.get("version", "1.0.0"),
                    "tools": sorted(loaded.tools) if loaded else list(cached.get("tools", [])),
                    "error": error,
                    "source_enabled": source_enabled,
                })
            return records

    def set_enabled(self, plugin_id: str, enabled: bool) -> tuple[bool, str]:
        """Persist and apply a preference without moving or modifying source files."""
        changed = False
        with self._lock:
            if type(enabled) is not bool or not isinstance(plugin_id, str):
                return False, "Expected a plugin source path and a true/false preference."
            if self._stop.is_set():
                return False, "Plugin manager is stopping."
            if self._busy():
                return False, "Wait for the active task and plugin calls to finish before changing plugins."
            path = next((f for f in self._files() if f.relative_to(PLUGIN_DIR).as_posix() == plugin_id), None)
            if path is None:
                return False, f"Plugin '{plugin_id}' was not found. Refresh the plugin list."
            try:
                state = self._read_enabled()
            except (OSError, ValueError) as exc:
                return False, f"Cannot read plugin preferences: {exc}"
            owner = next((item for item in self.loaded.values() if item.path == path), None)
            source = None
            if enabled:
                try:
                    source = _verified_source(path, _trusted_plugins())
                    record = self._record_source(path, source)
                except (OSError, ValueError, SyntaxError) as exc:
                    self.errors[str(path)] = str(exc)
                    return False, f"Cannot enable '{plugin_id}': {exc}"
                if not record["source_enabled"]:
                    return False, "This plugin declares ENABLED=False in its source and cannot be enabled here."
                if owner is not None and hashlib.sha256(source).digest() != owner.source_digest:
                    return False, "Plugin source changed; reload plugins before enabling it."
            state[plugin_id] = enabled
            try:
                self._save_enabled(state)
            except OSError as exc:
                return False, f"Could not save plugin preference; no change was applied: {exc}"
            self._enabled = state
            self._state_stamp = self._stamp(self._state_path)
            self._state_error = ""
            changed = True
            if not enabled:
                if owner is not None:
                    self.loaded.pop(owner.name, None)
                    self._unload(owner)
                result = True, f"Plugin '{plugin_id}' disabled."
            else:
                self._mtimes[str(path)] = self._stamp(path)
                if owner is None:
                    self._load_file(path, source=source)
                    self._drop_conflicts()
                owner = next((item for item in self.loaded.values() if item.path == path), None)
                if owner is None:
                    error = self.errors.get(str(path), "The plugin disabled itself during import.")
                    result = False, f"Preference saved, but '{plugin_id}' could not load: {error}"
                else:
                    result = True, f"Plugin '{plugin_id}' enabled."
        if changed:
            self._notify_changed()
        return result

    def has_tool(self, name: str) -> bool:
        with self._lock:
            return any(name in l.tools for l in self.loaded.values())

    def tool_names(self) -> list[str]:
        return [d["name"] for d in self.declarations()]

    def describe(self) -> str:
        with self._lock:
            lines = []
            for l in self.loaded.values():
                desc = getattr(l.module, "DESCRIPTION", "")
                lines.append(
                    f"- {l.name} v{l.version} [{l.health}] ({l.path.name}): "
                    f"tools={list(l.tools)} capabilities={l.capabilities} permissions={sorted(l.permissions)} {desc}"
                )
            for f, e in self.errors.items():
                lines.append(f"- ERROR {Path(f).name}: {e}")
            for item in self.list_plugins():
                if not item["loaded"] and not item["error"] and (
                    not item["enabled"] or not item["source_enabled"]
                ):
                    lines.append(f"- {item['name']} [disabled] ({item['id']})")
            return "\n".join(lines) or "No plugins installed. Put .py files in the plugins/ folder."

    # ── running ──────────────────────────────────────────────────────────────
    def run(self, name: str, args: dict) -> str:
        with self._lock:
            owner = next((l for l in self.loaded.values() if name in l.tools), None)
            fn = owner.tools[name]["run"] if owner else None
        if fn is None or owner is None:
            return f"[FAILED] plugin tool '{name}' not found"
        from core.plugin_safety import check_call, verify_result
        if not isinstance(args, dict):
            return "[FAILED] Plugin arguments must be an object"
        error = check_call(name, args)
        if error:
            self.ctx.log(f"{name}: blocked: {error}")
            return f"[FAILED] {error}"
        if owner.health == "unhealthy":
            return f"[FAILED] plugin tool '{name}' is unhealthy"
        from core.risk import validate_arguments
        error = validate_arguments(owner.tools[name]["declaration"], args)
        if error:
            return f"[FAILED] Invalid plugin arguments: {error}"
        with self._lock:
            if self._stop.is_set():
                return "[CANCELLED] plugin manager is stopping"
            if self.loaded.get(owner.name) is not owner:
                return "[FAILED] Plugin changed; refresh tool declarations"
            if owner.name in self._inflight:
                return "[UNVERIFIED] Previous invocation of this plugin is still running. Do not retry."
            if len(self._inflight) >= 4:
                return "[FAILED] Plugin workers are busy"
            source = None
            if str(owner.path) in self._mtimes:
                try:
                    source = _verified_source(owner.path, _trusted_plugins())
                    if hashlib.sha256(source).digest() != owner.source_digest:
                        return "[FAILED] Plugin changed; reload before running it."
                except (OSError, ValueError):
                    return "[FAILED] Plugin approval is missing or its source changed."
            context = self._context_for(owner)
            def invoke():
                if owner.isolated:
                    from core.plugin_process import run_isolated
                    return run_isolated(owner.path, name, args, owner.timeout, context.cancelled, source=source)
                nparams = len(inspect.signature(fn).parameters)
                return fn(args, context) if nparams >= 2 else fn(args)
            future = self._pool.submit(invoke)
            self._inflight[owner.name] = (future, context)
            def finished(done):
                with self._lock:
                    current = self._inflight.get(owner.name)
                    if current and current[0] is done:
                        self._inflight.pop(owner.name, None)
                        if self._stop.is_set():
                            self._unload(owner)
            future.add_done_callback(finished)
        try:
            res = future.result(timeout=owner.timeout + 3 if owner.isolated else owner.timeout)
        except TimeoutError:
            context.cancelled.set()
            future.cancel()
            # Running Python cannot be forcibly stopped safely. Block retries
            # until it actually exits; the restricted bridge is revoked.
            return (f"[UNVERIFIED] Plugin '{name}' timed out after {owner.timeout:g}s; "
                    "execution may still be active. Do not retry; inspect effects.")
        except Exception as e:
            return f"[FAILED] plugin tool '{name}' crashed\nREASON: {type(e).__name__}"
        out = res.to_llm() if isinstance(res, ActionResult) else ("" if res is None else str(res))
        out = verify_result(name, args, out)
        self.ctx.log(f"{name}: {out.splitlines()[0] if out else 'empty result'}")
        return out

    def discover(self, query: str = "") -> str:
        """Return capability metadata for selecting the most suitable plugin."""
        needle = query.lower().strip()
        with self._lock:
            rows = []
            for loaded in self.loaded.values():
                haystack = " ".join([
                    loaded.name, getattr(loaded.module, "DESCRIPTION", ""),
                    *loaded.capabilities, *loaded.tools,
                ]).lower()
                if needle and needle not in haystack:
                    continue
                rows.append({
                    "plugin": loaded.name,
                    "version": loaded.version,
                    "health": loaded.health,
                    "trust": "trusted_native",
                    "tools": sorted(loaded.tools),
                    "capabilities": loaded.capabilities,
                    "timeout": loaded.timeout,
                })
        return json.dumps(rows, ensure_ascii=False)

    def dispatch_notification(self, note: dict) -> None:
        with self._lock:
            mods = [l for l in self.loaded.values() if hasattr(l.module, "on_notification")]
        for loaded in mods:
            try:
                loaded.module.on_notification(note, self._context_for(loaded))
            except Exception as e:
                print(f"[plugin] on_notification error in {loaded.name}: {e}")

    def notification_policy(self, note: dict) -> str:
        """Return the most restrictive policy requested by notification plugins."""
        policies = ("normal", "silent", "dnd")
        selected = 0
        with self._lock:
            mods = [
                l for l in self.loaded.values()
                if hasattr(l.module, "notification_policy")
            ]
        for loaded in mods:
            try:
                policy = str(loaded.module.notification_policy(note, self._context_for(loaded))).lower().strip()
            except Exception as e:
                print(f"[plugin] notification_policy error in {loaded.name}: {e}")
                continue
            if policy in policies:
                selected = max(selected, policies.index(policy))
        return policies[selected]

    # ── hot reload ───────────────────────────────────────────────────────────
    def poll(self) -> bool:
        """Reload if the folder changed. Returns True if the tool list changed."""
        current = {str(f): self._stamp(f) for f in self._files()}
        if (current == self._mtimes and _trusted_plugins() == self._trust
                and self._stamp(self._state_path) == self._state_stamp):
            return False
        before = json.dumps(self.declarations(), sort_keys=True, default=str)
        self.load_all()
        return json.dumps(self.declarations(), sort_keys=True, default=str) != before

    def start_watching(self, interval: float = 2.0) -> None:
        def loop():
            while not self._stop.wait(interval):
                try:
                    if self.poll() and self.on_change:
                        self.on_change()
                except Exception as e:
                    print(f"[plugin] watcher error: {e}")
        threading.Thread(target=loop, daemon=True, name="plugin-watch").start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            for future, context in self._inflight.values():
                context.cancelled.set()
            self._pool.shutdown(wait=False, cancel_futures=True)
            for loaded in self.loaded.values():
                if loaded.name not in self._inflight:
                    self._unload(loaded)

    def remove(self, name: str) -> tuple[bool, str]:
        """Legacy command: disable in place so the plugin can be enabled again."""
        with self._lock:
            for item in self.list_plugins():
                path = Path(item["id"])
                file_name = path.parent.name if path.name == "plugin.py" else path.stem
                if name in (item["id"], item["name"], file_name):
                    return self.set_enabled(item["id"], False)
        return False, f"no plugin file called '{name}'"
