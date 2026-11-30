"""Provider-neutral message shapes, so the router never touches a vendor SDK.

Messages the router keeps (plain dicts):
  {"role": "user", "text": str}
  {"role": "assistant", "text": str, "tool_calls": [ToolCall, ...], "raw": provider object or None}
  {"role": "tool", "name": str, "result": dict}
An LLM adapter only needs one method:  generate(messages) -> LLMTurn
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolCall:
    name: str
    args: dict = field(default_factory=dict)


@dataclass
class LLMTurn:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw: Any = None          # the provider's own message object; some providers need it echoed back unchanged


def llm_timeout() -> float:
    """Seconds one model call may take (SJ_LLM_TIMEOUT, default 20). The SDK defaults (60-600 s) would let one call
    outlast mw's 30 s chat timeout while the bot keeps a busy slot."""
    import os
    try:
        return max(1.0, float(os.environ.get("SJ_LLM_TIMEOUT", "20")))
    except ValueError:
        return 20.0


def llm_max_retries() -> int:
    """SDK retries on 429 / 5xx / timeouts (SJ_LLM_MAX_RETRIES, default 1)."""
    import os
    try:
        return max(0, int(os.environ.get("SJ_LLM_MAX_RETRIES", "1")))
    except ValueError:
        return 1
