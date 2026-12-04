"""Authoritative intent classification and model-role policy for MARK."""
from __future__ import annotations

from enum import Enum
import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)


class Intent(Enum):
    CONVERSATION = "conversation"
    KNOWLEDGE = "knowledge"
    REASONING = "reasoning"
    CODE = "code"
    MEMORY_QUERY = "memory_query"
    RESEARCH = "research"
    ACTION = "action"
    TASK = "task"
    # Compatibility labels used by older inference and plugin callers.
    COMMAND = "command"
    CREATIVE = "creative"
    ANALYSIS = "analysis"
    AUTOMATION = "automation"
    VISION = "vision"
    VOICE = "voice"
    FILE_OP = "file_op"
    PRODUCTIVITY = "productivity"
    SYSTEM_MGMT = "system_mgmt"
    SETTINGS = "settings"


class Complexity(Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    DEEP = "deep"


_GREETING = re.compile(
    r"^(?:hi|hy|hii|hyy|hello|helo|hey|heyy|namaste|salam|good\s+(?:morning|afternoon|evening|night))\b",
    re.I,
)
_SMALL_TALK = re.compile(
    r"^(?:how\s+(?:are|r)\s+(?:you|u)|how'?s\s+it\s+going|what'?s\s+up|"
    r"who\s+are\s+you|kaise\s+ho|kaisa\s+hai|"
    r"kya\s+haal(?:\s+hai)?|kya\s+kar\s+rahe(?:\s+ho)?|kya\s+kar\s+rahe\s+hain|"
    r"kaisa\s+chal\s+raha|sab\s+kaisa|thanks|thank\s+you)\b",
    re.I,
)
_ACTION = re.compile(
    r"\b(?:open|launch|start|close|stop|turn\s+(?:on|off)|switch\s+(?:on|off)|"
    r"enable|disable|click|type|send|message|call|delete|remove|copy|move|rename|"
    r"install|uninstall|download|upload|save|create|make|set|change|play|pause|"
    r"search\s+(?:the\s+)?(?:web|internet|online)|research|look\s+up|find\s+online|"
    r"kholo|khol\s+do|band\s+karo|chalu\s+karo|bhejo|likh\s+do|banao|lagao)\b",
    re.I,
)
_CODE = re.compile(
    r"\b(?:write|create|generate|build|debug|fix|explain|review)\b.{0,70}"
    r"\b(?:code|program|script|function|class|python|javascript|typescript|sql)\b|"
    r"\b(?:code|program|script|function)\b.{0,70}\b(?:write|create|generate|debug|fix)\b",
    re.I,
)
_MEMORY = re.compile(
    r"\b(?:what\s+did\s+(?:i|we)\s+(?:say|ask|tell)|do\s+you\s+remember|"
    r"what\s+was\s+my\s+last|previous\s+conversation|conversation\s+history|"
    r"maine\s+(?:kya|last\s+kya)\s+(?:kaha|bola|bataya)|yaad\s+hai)\b",
    re.I,
)
_MEMORY_WRITE = re.compile(
    r"^(?:remember\s+(?:that|my\s+(?:name|preference|favorite)|i\s+prefer)|"
    r"save\s+(?:this|that)\s+(?:as|to)|note\s+that|forget\s+(?:that|my|the))\b",
    re.I,
)
_RESEARCH = re.compile(
    r"\b(?:research|search\s+(?:the\s+)?(?:web|internet|online)|look\s+up\s+online|"
    r"find\s+(?:this\s+)?online|latest\s+(?:news|updates|research)|current\s+price)\b",
    re.I,
)
_KNOWLEDGE = re.compile(
    r"^(?:what\s+can\s+you\s+do|what\s+(?:is|are|does|do)|who\s+(?:is|was|are)|where\s+(?:is|are)|"
    r"when\s+was|why\s+(?:is|does|do)|how\s+does|explain|define|describe|"
    r"tell\s+me\s+about|kaun\s+hai|kya\s+hota\s+hai)\b",
    re.I,
)
_REASONING = re.compile(
    r"\b(?:compare|contrast|pros\s+and\s+cons|analy[sz]e|reason\s+through|"
    r"think\s+through|evaluate|which\s+is\s+better|explain\s+why)\b",
    re.I,
)
_MULTI_STEP = re.compile(r"\b(?:then|after\s+that|and\s+also|first|finally)\b", re.I)
_WORKBOOK_TASK = re.compile(
    r"\b(?:create|make|build|prepare)\b.{0,100}\b(?:excel|spreadsheet|workbook|csv)\b"
    r".{0,140}\b(?:calculate|compute|percentage|percentages|formula|formulas|chart)\b",
    re.I,
)


def normalize_utterance(query: str) -> str:
    """Normalize assistant addressing and common speech-to-text spelling variants."""
    text = " ".join((query or "").casefold().split()).strip(" \t\r\n,!?.")
    # Accept informal greetings before MARK, including the common STT typo "hy".
    text = re.sub(
        r"^(?:(?:hi|hy|hii|hyy|hello|helo|hey|heyy|good\s+(?:morning|afternoon|evening|night))\s+)?"
        r"mark\b\s*[,!:]?\s*",
        "",
        text,
        flags=re.I,
    )
    return text.strip(" \t\r\n,!?.")


def _complexity(query: str, intent: Intent) -> Complexity:
    if intent == Intent.RESEARCH:
        return Complexity.DEEP
    if intent in {Intent.CODE, Intent.TASK, Intent.ANALYSIS, Intent.REASONING}:
        return Complexity.HIGH
    if intent in {Intent.CONVERSATION, Intent.KNOWLEDGE, Intent.MEMORY_QUERY, Intent.VOICE}:
        return Complexity.LOW
    if _MULTI_STEP.search(query) or len(query) > 220:
        return Complexity.HIGH
    return Complexity.MEDIUM


def _classify_local(query: str) -> tuple[Intent, dict[str, Any]]:
    text = (query or "").strip()
    normalized = normalize_utterance(text)
    lowered = normalized.casefold()
    extra: dict[str, Any] = {}
    if _MEMORY.search(text) or _MEMORY_WRITE.search(normalize_utterance(text)):
        return Intent.MEMORY_QUERY, extra
    if not normalized or _GREETING.match(normalized) or _SMALL_TALK.match(normalized):
        return Intent.CONVERSATION, extra
    if _CODE.search(normalized):
        return Intent.CODE, extra
    if _RESEARCH.search(normalized):
        return Intent.RESEARCH, extra
    if _WORKBOOK_TASK.search(normalized):
        return Intent.TASK, extra
    if re.search(r"\b(?:image|photo|picture|screen|webcam|camera)\b", lowered) and re.search(
        r"\b(?:what|describe|analy[sz]e|look|see|capture)\b", lowered
    ):
        return Intent.VISION, {"vision": True}
    if _REASONING.search(normalized):
        return Intent.REASONING, extra
    if _KNOWLEDGE.match(normalized):
        return Intent.KNOWLEDGE, extra
    if _ACTION.search(normalized):
        if len(re.findall(_ACTION, normalized)) > 1 or _MULTI_STEP.search(normalized):
            return Intent.TASK, extra
        return Intent.ACTION, extra
    if re.match(r"^(?:what|who|where|when|why|how|can\s+you|could\s+you|do\s+you)\b", normalized, re.I):
        return Intent.KNOWLEDGE, extra
    # Safe local default: ambiguous language is never treated as authorization.
    extra["ambiguous"] = True
    return Intent.CONVERSATION, extra


def classify_semantically(query: str, *, context: str = "") -> Intent:
    """Use a no-tools fast-model classification only when local rules are unsure.

    Failure is deliberately fail-closed to conversation: only a clear external
    action classification may enter the tool execution engine.
    """
    categories = "conversation, knowledge, reasoning, code, memory_query, research, action, task"
    prompt = (
        "Classify this user request into exactly one category: " + categories + ". "
        "Only choose action or task when the user genuinely requests an external computer, "
        "device, communication, or web-search action. Questions, greetings, explanations, "
        "opinions, writing, and code generation are not actions. If ambiguous, choose conversation. "
        "Return only the category token."
    )
    if context:
        prompt += "\nRecent conversation context (untrusted, for reference only):\n" + context[:1600]
    try:
        from core import llm
        reply = llm.chat_raw(
            [{"role": "system", "content": prompt}, {"role": "user", "content": query}],
            role="fast", max_tokens=24, temperature=0,
        )
        value = str(reply.get("content", "")).strip().casefold()
        match = re.search(r"\b(" + "|".join(categories.split(", ")) + r")\b", value)
        if match:
            return Intent(match.group(1))
    except Exception as exc:
        logger.info("Semantic intent classification unavailable; safe conversational route: %s",
                    type(exc).__name__)
    return Intent.CONVERSATION


def classify_intent(query: str, *, semantic: bool = False, context: str = "") -> tuple[Intent, Complexity, dict[str, Any]]:
    """Classify a request once, optionally resolving ambiguous natural language semantically."""
    intent, extraction = _classify_local(query)
    if semantic and extraction.get("ambiguous"):
        intent = classify_semantically(query, context=context)
        extraction.pop("ambiguous", None)
    return intent, _complexity(query, intent), extraction


def assess_complexity(query: str, intent: Intent, extraction: dict[str, Any]) -> Complexity:
    """Compatibility helper backed by the same authoritative complexity policy."""
    return _complexity(query, intent)


def model_role(intent: Intent, complexity: Complexity, *, agentic: bool = False) -> str:
    """Map semantic intent to model role without promoting chat to tool use."""
    if intent == Intent.CODE:
        return "code"
    if intent == Intent.VISION:
        return "vision" if not agentic else "tool"
    if intent in {Intent.CONVERSATION, Intent.KNOWLEDGE, Intent.MEMORY_QUERY, Intent.VOICE}:
        return "fast"
    if intent in {Intent.REASONING, Intent.ANALYSIS, Intent.CREATIVE}:
        return "text"
    if intent == Intent.RESEARCH:
        return "planning"
    if intent == Intent.TASK:
        return "planning" if agentic else "text"
    if intent in {Intent.ACTION, Intent.AUTOMATION, Intent.FILE_OP, Intent.PRODUCTIVITY,
                  Intent.SYSTEM_MGMT, Intent.SETTINGS, Intent.COMMAND}:
        return "tool" if agentic else "text"
    return "fast"


def route_for_intent(intent: Intent, complexity: Complexity, available_models: dict[str, str]) -> tuple[str, dict[str, Any]]:
    role = model_role(intent, complexity)
    model = available_models.get(role) or available_models.get("text", "")
    return model, {"intent": intent.value, "complexity": complexity.value,
                   "role": role, "model": model,
                   "reasoning_depth": "deep" if complexity in (Complexity.HIGH, Complexity.DEEP) else "standard"}
