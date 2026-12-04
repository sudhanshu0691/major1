"""Tool argument validation and read-only retry metadata."""
from __future__ import annotations

_READ_ONLY_ACTIONS = {
    "file_controller": {"drives", "list", "read", "info", "find", "disk_usage"},
    "excel": {"inspect", "profile"},
    "window_manager": {"list", "active"},
    "screen_read": {"state", "text", "verify", "ask"},
    "browser_control": {"get_text", "get_url", "list_browsers"},
    "whatsapp": {"read"},
    "software_manager": {"list", "search"},
    "processes": {"top", "find"},
    "hardware_control": {"battery", "info"},
    "ppt_studio": {"read", "list", "text"},
    "notifications": {"recent", "status"},
    "call_agent": {"status", "recent"},
    "plugins": {"list", "discover"},
}
_READ_ONLY_TOOLS = {"runtime_status", "system_status", "calculate", "web_search", "weather_report",
                    "news_plugin", "weather_plugin", "vision_status", "vision_history"}


def is_read_only(tool: str, args: dict | None = None) -> bool:
    action = str((args or {}).get("action") or (args or {}).get("mode") or "").strip().casefold()
    if tool == "screen_read" and not action:
        action = "state"
    return tool in _READ_ONLY_TOOLS or action in _READ_ONLY_ACTIONS.get(tool, set())


def validate_arguments(declaration, args):
    if declaration is None:
        return "Unknown tool."
    if not isinstance(args, dict):
        return "Arguments must be an object."
    types = {"STRING": str, "BOOLEAN": bool, "INTEGER": int, "NUMBER": (int, float),
             "ARRAY": list, "OBJECT": dict}

    def validate(schema, value, path, depth=0, strict=False):
        if depth > 32 or not isinstance(schema, dict):
            return f"Invalid schema for {path}."
        kind = str(schema.get("type", "")).upper()
        if kind in types and (not isinstance(value, types[kind]) or
                (kind in {"NUMBER", "INTEGER"} and isinstance(value, bool))):
            return f"Invalid type for {path}."
        if "enum" in schema and value not in schema["enum"]:
            return f"Invalid value for {path}."
        if isinstance(value, dict):
            fields = schema.get("properties") or {}
            for key in schema.get("required", []):
                if key not in value:
                    missing = f"{path}.{key}" if path else key
                    return f"Missing required argument {missing}."
            for key, item in value.items():
                child = f"{path}.{key}" if path else str(key)
                if key not in fields:
                    if strict or schema.get("additionalProperties") is False:
                        return f"Unknown argument {child}."
                    continue
                error = validate(fields[key], item, child, depth + 1)
                if error:
                    return error
        elif isinstance(value, list) and isinstance(schema.get("items"), dict):
            for index, item in enumerate(value):
                error = validate(schema["items"], item, f"{path}[{index}]", depth + 1)
                if error:
                    return error
        return ""

    return validate(declaration.get("parameters") or {}, args, "", strict=True)
