"""Independent, conservative confirmation of application and file opens."""
import os
import platform
import re
import time
from pathlib import Path


def confirmation_decision(text):
    """Return True/False only for a clear, direct user confirmation."""
    normalized = re.sub(r"[^\w']+", " ", str(text).casefold()).strip()
    normalized = " ".join(normalized.split())
    approvals = {
        "yes", "yeah", "yep", "sure", "okay", "ok", "haan", "han", "ha",
        "kar do", "kardo", "kar dijiye", "proceed", "permission hai",
        "confirm", "confirmed", "go ahead", "do it", "yes do it",
        "haan kar do", "haan kardo", "yes proceed",
    }
    denials = {
        "no", "nope", "nahi", "nahin", "mat karo", "mat karna", "cancel",
        "stop", "don't", "dont", "do not", "no thanks", "rehne do",
        "nahi karo", "not now", "don't do it", "dont do it", "do not do it",
    }
    if normalized in denials:
        return False
    if normalized in approvals:
        return True
    return None


_USER_AUTHORIZATION_TERMS = {
    ("save_memory", "*"): ("remember", "save this", "store this", "note that"),
    ("send_email", "*"): ("send email", "email this", "send an email"),
    ("send_message", "*"): ("send message", "send a text", "text message"),
    ("message_delivery", "*"): ("send message", "send a text", "text message"),
    ("whatsapp", "send"): ("send whatsapp", "send a whatsapp", "whatsapp message"),
    ("calls", "call"): ("make a call", "call "),
    ("calls", "video"): ("video call", "make a video call"),
    ("calls", "dial"): ("dial", "call "),
    ("calls", "answer"): ("answer call", "pick up", "utha lo", "utha do"),
    ("calls", "decline"): ("decline call", "reject call", "cut the call"),
    ("calls", "hangup"): ("hang up", "end the call", "disconnect the call"),
    ("processes", "kill"): ("kill", "terminate", "close process", "end task", "stop process"),
    ("vision_start", "*"): (
        "start camera monitoring", "start vision monitoring", "start monitoring",
        "enable camera monitoring", "turn on vision monitoring",
    ),
    ("call_agent", "arm"): ("answer", "pick up", "utha lo", "arm call answering"),
    ("screen_read", "ask"): (
        "ask about the screen", "analyze the screen", "read the screen",
        "what is on my screen", "what's on my screen", "what is on the screen",
        "what's on the screen", "what do you see",
    ),
    ("screen_process", "*"): (
        "share screen", "share my screen", "capture the screen", "take a screenshot",
        "analyze the screen", "what is on my screen", "what is on the screen",
    ),
}


def explicitly_authorized(tool, args, request):
    """Check user-originated intent for outbound or persistent operations."""
    action = str(args.get("action") or args.get("mode") or "*").strip().casefold()
    key = (tool, action)
    terms = _USER_AUTHORIZATION_TERMS.get(key) or _USER_AUTHORIZATION_TERMS.get((tool, "*"))
    if terms is None:
        return True
    normalized = re.sub(r"[^\w]+", " ", str(request).casefold().replace("don't", "dont")).strip()
    for term in terms:
        phrase = re.sub(r"[^\w]+", " ", term.casefold()).strip()
        if not phrase or phrase not in normalized:
            continue
        if re.search(rf"\b(?:do not|dont|never|not|no|mat|nahi)\b(?:\s+\w+){{0,2}}\s+{re.escape(phrase)}\b", normalized):
            continue
        if tool == "processes" and action == "kill":
            target = str(args.get("name") or args.get("pid") or "").strip()
            if target and re.sub(r"[^\w]+", " ", target.casefold()).strip() not in normalized:
                continue
        if tool == "call_agent" and action == "arm":
            targets = [part.strip() for part in str(args.get("callers") or "").split(",") if part.strip()]
            if not targets or any(
                re.sub(r"[^\w]+", " ", target.casefold()).strip() not in normalized
                for target in targets
            ):
                continue
        return True
    return False


def _recycle_bin_items():
    system = platform.system()
    if system == "Windows":
        import win32com.client
        folder = win32com.client.Dispatch("Shell.Application").Namespace(10)
        if folder is None:
            raise RuntimeError("Recycle Bin contents could not be enumerated.")
        return sorted(str(item.Name) for item in folder.Items())
    trash = Path.home() / (".Trash" if system == "Darwin" else ".local/share/Trash/files")
    return sorted(item.name for item in trash.iterdir()) if trash.is_dir() else []


def _file_processor_outputs(args):
    source = Path(os.path.expandvars(str(args.get("file_path") or ""))).expanduser()
    if not source.is_file():
        return []
    from actions.file_processor import _detect_type

    kind = _detect_type(source)
    action = str(args.get("action") or "").casefold().strip()
    outputs = []

    def output(suffix, extension=None):
        outputs.append(source.with_name(f"{source.stem}_{suffix}{extension or source.suffix}"))

    save = args.get("save", True)
    if kind == "image":
        if action in {"describe", "ocr", "extract_text"} and save:
            output("result", ".txt")
        elif action == "resize":
            width, height, scale = int(args.get("width", 0)), int(args.get("height", 0)), float(args.get("scale", 0))
            if scale or width or height:
                try:
                    from PIL import Image
                    with Image.open(source) as image:
                        w, h = image.size
                    size = (int(w * scale), int(h * scale)) if scale else (
                        (width, int(h * width / w)) if width and not height else
                        (int(w * height / h), height) if height and not width else (width, height)
                    )
                    output(f"resized_{size[0]}x{size[1]}")
                except (ImportError, OSError, ValueError):
                    return []
        elif action == "convert":
            output("converted", "." + str(args.get("format") or "png").lower().lstrip("."))
        elif action == "compress":
            output(f"compressed_q{int(args.get('quality', 70))}", ".jpg")
    elif kind == "pdf":
        if action == "extract_text":
            output("text", ".txt")
        elif action == "to_word":
            output("converted", ".docx")
        elif action in {"summarize", "analyze", "translate_hint", "reformat"} and save:
            output(action, ".txt")
    elif kind in {"docx", "text"}:
        if action == "extract_text" and kind == "docx":
            output("extracted", ".txt")
        elif action in {"summarize", "analyze", "reformat", "fix", "translate_hint", "to_bullet", "custom"} and save:
            output(action or "custom", ".txt")
    elif kind in {"csv", "excel"}:
        if action in {"convert", "to_csv", "to_excel", "to_json"}:
            extension = {"to_csv": "csv", "to_excel": "xlsx", "to_json": "json"}.get(
                action, str(args.get("format") or "csv").lstrip(".")
            )
            output("converted", "." + extension)
        elif action == "filter":
            output("filtered", ".csv")
        elif action == "sort":
            output("sorted")
    elif kind == "json":
        if action == "format":
            output("formatted", ".json")
        elif action == "to_csv":
            output("converted", ".csv")
    elif kind == "audio":
        if action == "transcribe" and save:
            output("transcript", ".txt")
        elif action == "convert":
            output("converted", "." + str(args.get("format") or "mp3").lstrip("."))
        elif action == "trim":
            output(f"trim_{int(float(args.get('start', 0)))}s_{int(float(args.get('end', 0)))}s")
    elif kind == "video":
        if action == "extract_audio":
            output("audio", ".mp3")
        elif action == "trim":
            output("trim")
        elif action == "extract_frame":
            output("frame_" + str(args.get("timestamp") or "00:00:01").replace(":", ""), ".jpg")
        elif action == "compress":
            output(f"compressed_crf{int(args.get('quality', 28))}", ".mp4")
        elif action == "convert":
            output("converted", "." + str(args.get("format") or "mp4").lstrip("."))
    elif kind == "archive" and action == "extract":
        outputs.append(Path(args.get("destination") or source.parent / source.stem).expanduser())
    elif kind == "pptx" and action == "extract_text":
        output("text", ".txt")
    elif kind == "code" and action in {"fix", "optimize", "document"}:
        output(action)
    return [path for path in outputs if path.exists()]


def operation_confirmation_prompt(tool, args):
    """Describe the exact file operation that needs a user's confirmation."""
    action = str(args.get("action", "")).casefold().strip()
    if tool in {"computer_control", "browser_control"} and action == "screenshot":
        if tool == "computer_control":
            from actions.computer_control import _safe_screenshot_path
            target = _safe_screenshot_path(args.get("path"), create_parent=False)
        else:
            target = Path(args.get("path") or Path.home() / "Desktop" / "mark_screenshot.png").expanduser()
        if target.exists():
            return f"Sir, kya mujhe ye file overwrite karne ki permission hai?\n{target.resolve()}"
        return None
    if tool == "computer_settings" and action in {"empty_recycle_bin", "empty_trash"}:
        items = _recycle_bin_items()
        return "Sir, kya mujhe Recycle Bin empty karne ki permission hai?\n" + ("\n".join(items) or "(empty)")
    if tool == "excel" and action in {
        "append", "set_cell", "formula", "format", "sort", "remove_duplicates", "summary", "chart", "recalculate",
    }:
        target = Path(os.path.expandvars(str(args.get("path") or ""))).expanduser()
        if target.is_file():
            return f"Sir, kya mujhe ye file overwrite karne ki permission hai?\n{target.resolve()}"
        return None
    if tool == "ppt_studio" and action in {
        "create", "new", "add_slide", "add_text", "add_image", "delete_slide", "duplicate", "rename", "save_as",
    }:
        raw = (args.get("new_path") or args.get("path")) if action in {"save_as", "rename"} else args.get("path")
        target = Path(os.path.expandvars(str(raw or ""))).expanduser()
        if target.suffix.lower() != ".pptx":
            target = target.with_suffix(".pptx")
        if action in {"save_as", "rename"}:
            return f"Sir, kya mujhe ye file copy karne ki permission hai?\n{args.get('path')} -> {target.resolve()}"
        if target.exists():
            return f"Sir, kya mujhe ye file overwrite karne ki permission hai?\n{target.resolve()}"
        return None
    if tool == "file_processor":
        targets = _file_processor_outputs(args)
        if targets:
            return "Sir, kya mujhe ye file overwrite karne ki permission hai?\n" + "\n".join(
                str(target.resolve()) for target in targets
            )
        return None
    if tool == "media_studio" and action in {"convert", "resize", "crop", "rotate", "compress", "thumbnail", "grayscale", "flip", "audio_convert", "audio_trim", "audio_volume", "video_frame"}:
        source = Path(str(args.get("path") or "")).expanduser()
        fmt = str(args.get("format") or "").lower().strip().lstrip(".")
        if action == "video_frame":
            extension = ".png"
        elif action.startswith("audio_"):
            extension = "." + (fmt or source.suffix.lstrip("."))
        else:
            extension = {"jpeg": ".jpg", "jpg": ".jpg", "png": ".png", "webp": ".webp", "bmp": ".bmp", "gif": ".gif"}.get(fmt)
            extension = extension or ({".jpg": ".jpg", ".jpeg": ".jpg", ".png": ".png", ".webp": ".webp"}.get(source.suffix.lower(), ".png"))
        target = Path(str(args.get("out") or "")).expanduser()
        if not target.name:
            target = source.with_name(f"{source.stem}_mark{extension}")
        if target.suffix.lower() != extension:
            target = target.with_suffix(extension)
        if target.exists():
            return f"Sir, kya mujhe ye file overwrite karne ki permission hai?\n{target.resolve()}"
        return None
    if tool == "code_helper":
        from actions.code_helper import _resolve_save_path, _detect_intent
        if action == "auto":
            action = _detect_intent(args.get("description", ""), args.get("file_path", ""), args.get("code", ""))
        if action not in {"write", "build", "edit", "optimize"}:
            return None
        raw = args.get("file_path") if action in {"edit", "optimize"} and args.get("file_path") else None
        target = Path(raw) if raw else _resolve_save_path(args.get("output_path", ""), args.get("language", "python"))
        if target.exists():
            return f"Sir, kya mujhe ye file overwrite karne ki permission hai?\n{target.resolve()}"
        return None
    if tool != "file_controller":
        return None

    from actions.fs_full import resolve

    base = str(args.get("path") or "desktop")
    names = args.get("names")
    names = names if isinstance(names, list) and names else [args.get("name", "")]
    sources = [resolve(base, str(name)) for name in names]
    destinations = []

    if action == "delete":
        if not any(path.exists() for path in sources):
            return None
        from core import permissions
        verb = "permanently delete" if args.get("permanent") or permissions.load().get("delete_mode") == "permanent" else "delete"
        targets = sources
    elif action in {"move", "copy"}:
        if not any(path.exists() for path in sources):
            return None
        verb = action
        destination = resolve(str(args.get("destination") or ""))
        targets = []
        for source in sources:
            target = destination / source.name if destination.is_dir() or str(args.get("destination", "")).endswith(("\\", "/")) else destination
            targets.append(source)
            destinations.append(target)
    elif action in {"write", "create_file"} and not args.get("append"):
        targets = sources
        if not any(path.exists() for path in targets):
            return None
        verb = "overwrite"
    elif action == "zip":
        pairs = []
        for source in sources:
            target = resolve(str(args["destination"])) if args.get("destination") else (
                source.with_suffix(".zip") if source.is_file() else Path(str(source) + ".zip")
            )
            if target.exists():
                pairs.append((source, target))
        if not pairs:
            return None
        targets = [source for source, _ in pairs]
        destinations = [target for _, target in pairs]
        verb = "overwrite"
    elif action == "unzip":
        targets = sources
        destinations = [
            resolve(str(args["destination"])) if args.get("destination") else source.with_suffix("")
            for source in sources
        ]
        if not any(path.exists() for path in destinations):
            return None
        verb = "overwrite"
    else:
        return None

    operation = {
        "delete": "delete",
        "permanently delete": "permanently delete",
        "move": "move",
        "copy": "copy",
        "overwrite": "overwrite",
    }[verb]
    item_kind = "folder" if targets and targets[0].is_dir() else "file"
    subject = item_kind if len(targets) == 1 else "files/folders"
    listed = []
    for index, target in enumerate(targets):
        line = str(target)
        if index < len(destinations):
            line += f" -> {destinations[index]}"
        listed.append(line)
    return f"Sir, kya mujhe ye {subject} {operation} karne ki permission hai?\n" + "\n".join(listed)


def explorer_active_path():
    """Return foreground Explorer's filesystem location, or None when unavailable."""
    import pythoncom
    import win32com.client
    from actions import win_manager
    pythoncom.CoInitialize()
    try:
        active = win_manager.active_window()
        if not active:
            return None
        shell = win32com.client.Dispatch("Shell.Application")
        for window in shell.Windows():
            try:
                if int(window.HWND) == int(active["hwnd"]):
                    return window.Document.Folder.Self.Path
            except Exception:
                continue
        return None
    finally:
        pythoncom.CoUninitialize()


def confirm_result(tool, args, result, monitor=None, task_id=None, timeout=8.0, interval=0.25):
    action = str(args.get("action", "")).lower()
    if tool == "file_controller" and action != "open":
        return result
    if tool not in {"open_app", "file_controller"}:
        return result
    if monitor:
        monitor.task(task_id, {"tool": tool, "action": action})
    target = None
    if tool == "file_controller":
        from actions.fs_full import resolve
        try:
            target = resolve(args.get("path", ""), args.get("name", ""))
            if not target.exists():
                return "[FAILED] Cannot open target\nREASON: Path does not exist."
        except Exception as exc:
            return "[UNVERIFIED] Cannot resolve target\nREASON: " + type(exc).__name__
    app = str(args.get("app_name", "")).strip().lower()
    deadline = time.monotonic() + timeout
    detail = "No matching foreground window was observed."
    while True:
        try:
            from actions import win_manager
            active = win_manager.active_window()
            if target and target.is_dir():
                location = explorer_active_path()
                if location and os.path.normcase(os.path.normpath(location)) == os.path.normcase(os.path.normpath(str(target))):
                    detail = "Foreground Explorer location matches the requested folder."
                    break
            elif target and active:
                title = str(active.get("title", "")).lower()
                # A foreground document title is evidence of the file, not merely its existence.
                if target.name.lower() in title or (target.stem and target.stem.lower() in title):
                    detail = "Foreground window title identifies the requested file."
                    break
            elif app and active:
                text = (str(active.get("title", "")) + " " + str(active.get("exe", ""))).lower()
                if app in text:
                    detail = "Foreground window matches the requested application."
                    break
        except Exception as exc:
            detail = "Windows verification unavailable: " + type(exc).__name__
        if time.monotonic() >= deadline:
            if monitor:
                monitor.task(task_id, {"tool": tool, "action": action}, "UNVERIFIED")
            return "[UNVERIFIED] Action requested; success could not be confirmed.\nREASON: " + detail
        time.sleep(interval)
    if monitor:
        monitor.task(task_id, {"tool": tool, "action": action}, "PASS")
    return "[DONE] Action independently verified.\nEVIDENCE: " + detail
