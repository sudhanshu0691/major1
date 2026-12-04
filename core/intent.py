"""Intent classification and decision support for MARK."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

@dataclass
class Intent:
    label: str
    confidence: float
    clarification: str | None = None
    entities: dict[str, Any] = field(default_factory=dict)
    raw_text: str = ""
    verified_facts: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)


async def classify_intent(text: str, context: str = "") -> Intent:
    """Compatibility adapter; canonical classification lives in core.intelligence.intent."""
    import asyncio
    from core.intelligence.intent import classify_intent as classify

    label, _, entities = await asyncio.to_thread(classify, text, semantic=True, context=context)
    confidence = 0.9 if label.value != "conversation" else 0.75
    return Intent(label.value, confidence, entities=entities, raw_text=(text or "").strip())


def decision_record(intent: Intent, tool_result: str, verified: bool) -> dict:
    return {
        "intent": intent.label,
        "confidence": intent.confidence,
        "tool_result": tool_result,
        "verified": verified,
        "facts": intent.verified_facts,
        "assumptions": intent.assumptions,
        "clarification_needed": intent.clarification is not None,
    }


def match_local_command(text: str) -> tuple[str, dict] | None:
    """Match complete, unambiguous English or Hinglish commands.

    Reminders need date arithmetic, so they stay here.  Every other
    deterministic command is resolved by the single local-first router so the
    orchestrator, the controller and the UI all agree on what counts as local.
    """
    reminder = _match_reminder(text)
    if reminder is not None:
        return "reminder", reminder
    from core.decision.local_first import LOCAL_FIRST

    resolution = LOCAL_FIRST.resolve(text)
    return resolution.call if resolution is not None else None


def _match_reminder(text: str) -> dict[str, str] | None:
    """Resolve straightforward spoken reminders locally, without model date guesses."""
    raw = " ".join((text or "").split())
    if not re.search(r"\b(?:reminder|remind|yaad\s+dila|yaad\s+rakh)\b", raw, re.I):
        return None

    iso_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", raw)
    time_match = re.search(
        r"\b(?:at|by|for)\s*(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*"
        r"(?P<ampm>a\.?m\.?|p\.?m\.?)?\b",
        raw, re.I,
    )
    if not time_match:
        return None
    hour = int(time_match.group("hour"))
    minute = int(time_match.group("minute") or 0)
    ampm = (time_match.group("ampm") or "").replace(".", "").casefold()
    if minute > 59 or hour > (12 if ampm else 23) or (ampm and hour == 0):
        return None
    if ampm:
        hour = hour % 12 + (12 if ampm == "pm" else 0)
    elif time_match.group("minute") is None:
        return None

    now = datetime.now()
    explicit_date = False
    if iso_match:
        try:
            day = datetime.strptime(iso_match.group(1), "%Y-%m-%d").date()
            explicit_date = True
        except ValueError:
            return None
    elif re.search(r"\b(?:tomorrow|kal)\b", raw, re.I):
        day = (now + timedelta(days=1)).date()
        explicit_date = True
    elif re.search(r"\b(?:today|aaj)\b", raw, re.I):
        day = now.date()
        explicit_date = True
    else:
        day = now.date()

    target = datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute)
    if not explicit_date and target <= now:
        target += timedelta(days=1)

    suffix = raw[time_match.end():]
    prefix = raw[:time_match.start()]
    date_span = iso_match.span() if iso_match else None
    if date_span:
        a, b = date_span
        suffix = suffix.replace(raw[a:b], "")
        prefix = prefix.replace(raw[a:b], "")
    message = re.sub(r"\b(?:today|tomorrow|aaj|kal)\b", "", suffix, flags=re.I)
    message = re.sub(r"^[\s,;:.-]*(?:to|that|for)?\s*", "", message, flags=re.I).strip()
    if not message:
        message = re.sub(
            r"\b(?:please\s+)?(?:set\s+)?(?:a\s+)?reminder\b|\bremind\s+me\b|"
            r"\b(?:today|tomorrow|kal|aaj)\b|\b(?:at|by|for)\s*$",
            "", prefix, flags=re.I,
        ).strip(" ,;:-")
    message = re.sub(r"^to\s+", "", message, flags=re.I)
    message = re.sub(r"^(?:i\s+will|i'll|main)\s+", "", message, flags=re.I).strip()
    if not message:
        message = "Reminder"
    return {"date": target.strftime("%Y-%m-%d"), "time": target.strftime("%H:%M"), "message": message}


def is_conversation(text):
    """Compatibility facade backed by the one canonical classifier."""
    from core.intelligence.intent import Intent as CanonicalIntent, classify_intent
    intent, _, _ = classify_intent(text)
    return intent == CanonicalIntent.CONVERSATION
