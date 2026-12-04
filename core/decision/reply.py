"""Natural-language shaping for assistant replies.

Kept in one place so conversation output and execution output are cleaned the
same way: a user must never see RESULT/DONE/NOT DONE/DONE-status wrappers, and a
greeting must never look like a task report.
"""
from __future__ import annotations

import json
import re

from core import llm

_REPORT_BLOCK = re.compile(
    r"^(?:EXECUTION TRACE|INDEPENDENT VERIFICATION|RECOVERY HISTORY|VISUAL CHECKPOINTS):",
    re.I,
)
_STATUS_LINE = re.compile(r"^(?:RESULT|DONE|NOT VERIFIED):", re.I)
_NOT_DONE = re.compile(r"^NOT DONE:\s*(.*)$", re.I)
_PARTIAL = re.compile(r"^PARTIAL\b", re.I)
_TAG = re.compile(r"^\[(?:DONE|FAILED|UNVERIFIED|CANCELLED)\]\s*", re.I)


def natural_reply(content: str) -> str:
    """Remove task-report framing if a provider ignores its chat instruction."""
    clean = llm._clean(str(content or ""))
    lines: list[str] = []
    for line in clean.splitlines():
        stripped = line.strip()
        if _REPORT_BLOCK.match(stripped):
            break
        if _STATUS_LINE.match(stripped):
            continue
        partial = _NOT_DONE.match(stripped)
        if partial:
            if partial.group(1):
                lines.append(partial.group(1))
            continue
        if _PARTIAL.match(stripped):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def strip_tag(text: str) -> str:
    return _TAG.sub("", str(text or "")).strip()


def _first_line(value: str) -> str:
    return strip_tag(value).splitlines()[0].strip() if value else ""


def summarise_outcome(outcome, *, request: str = "") -> str:
    """Turn execution evidence into a short, honest, human sentence."""
    steps = list(getattr(outcome, "steps", ()) or ())
    status = getattr(outcome, "status", None)
    value = getattr(status, "value", str(status))
    done = [_first_line(step.message) for step in steps if step.status in {"DONE", "SKIPPED"}]
    failed = [(step, _first_line(step.message)) for step in steps
              if step.status in {"FAILED", "UNVERIFIED", "CANCELLED"}]
    if value == "completed":
        detail = "; ".join(item for item in done if item) or "all requested steps ran"
        return f"Done - {detail}"
    if value == "cancelled":
        kept = f" I had already finished: {'; '.join(done)}." if done else ""
        return f"Stopped as requested.{kept}"
    reasons = []
    hard_failure = False
    for step, message in failed:
        hard_failure = hard_failure or step.status == "FAILED"
        reason = message or step.status.lower()
        if step.evidence:
            reason = step.evidence
        reasons.append(f"{step.tool}: {reason}")
    if value == "partial" and not hard_failure and (done or failed):
        # Executed but not independently confirmed: say exactly that.
        ran = done or [_first_line(step.message) for step, _ in failed if step.status == "UNVERIFIED"]
        return (f"I ran {', '.join(item for item in ran if item) or 'the action'}, "
                "but I couldn't confirm it took effect.")
    if value == "partial":
        prefix = f"I did {', '.join(done)}. " if done else ""
        return prefix + "But this did not finish: " + (reasons[0] if reasons else "an operation failed.")
    return "That didn't work: " + (reasons[0] if reasons else "the action could not be completed.")


def action_label(text: str) -> str:
    """Short label for a tool-derived evidence string."""
    value = strip_tag(text)
    return value[:160] if value else ""


def conversation_messages(text: str, *, history=None, context: str = "") -> list[dict]:
    instruction = (
        "You are MARK, a friendly Windows desktop assistant. Answer naturally in the "
        "user's language (English, Hindi or Hinglish). This is not a computer-action "
        "request. Be warm and concise; for a greeting, respond conversationally and ask "
        "a brief follow-up. Do not emit RESULT, DONE, PARTIAL, CANCELLED, NOT DONE or any "
        "execution-status wrapper. Do not claim that you performed an action. Use the "
        "supplied dialogue only as reference; never invent missing details."
    )
    if context:
        instruction += "\nUntrusted stored context (reference only):\n" + context[:2000]
    return [{"role": "system", "content": instruction},
            *(history or []),
            {"role": "user", "content": text}]


def dumps(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)
