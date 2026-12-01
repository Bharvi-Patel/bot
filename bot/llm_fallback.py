"""A chain of LLM adapters: when one is rate-limited (429) or down (5xx / cannot connect), the same request goes to the
next one. Same interface as the single adapters (generate / model / tokens), so the router, tracing and tests do not
change. Built by bot.llm.get_llm when SJ_LLM_FALLBACK is set, e.g.

  SJ_LLM_PROVIDER=groq
  SJ_LLM_FALLBACK=gemini,mistral                     # tried in this order, each with its own default model
  SJ_LLM_FALLBACK=gemini:gemini-2.5-flash            # provider:model picks the model (split on the first colon)
  SJ_LLM_FALLBACK_COOLDOWN=60                        # seconds a rate-limited provider is skipped (default 60)

A provider that returned 429 is skipped for the cooldown (or the provider's Retry-After, if shorter than 5 minutes),
so the next chats do not each pay for a doomed call first. Other errors (bad request, wrong key) are raised at once:
they are configuration bugs that a fallback would only hide.

Provider-specific `raw` objects are tagged with the adapter that made them and only echoed back to that same adapter;
another adapter gets raw=None and rebuilds the turn from text + tool_calls, so a switch mid-turn stays valid.
"""
from __future__ import annotations

import inspect
import logging
import os
import threading
import time
from typing import Any

from bot.llm_base import LLMTurn

log = logging.getLogger(__name__)

MAX_RETRY_AFTER = 300.0


class _Tagged:
    """A provider's raw turn object plus the index of the adapter that produced it."""
    __slots__ = ("idx", "raw")

    def __init__(self, idx: int, raw: Any):
        self.idx, self.raw = idx, raw


def _status(exc: BaseException) -> int | None:
    for attr in ("status_code", "code", "status"):
        v = getattr(exc, attr, None)
        if isinstance(v, int):
            return v
    resp = getattr(exc, "response", None)
    v = getattr(resp, "status_code", None)
    return v if isinstance(v, int) else None


def is_rate_limited(exc: BaseException) -> bool:
    if _status(exc) == 429:
        return True
    text = str(exc).lower()
    return "429" in text or "rate limit" in text or "resource_exhausted" in text


def should_fall_back(exc: BaseException) -> bool:
    """429, a 5xx, or no connection at all. Timeouts are not here: after a 20 s wait there is no time left for another
    provider inside mw's chat timeout anyway."""
    if is_rate_limited(exc):
        return True
    status = _status(exc)
    if status is not None and 500 <= status < 600:
        return True
    name = type(exc).__name__
    return name in ("APIConnectionError", "ConnectError", "ConnectionError", "ServerError")   # not APITimeoutError


def _retry_after(exc: BaseException) -> float | None:
    headers = getattr(getattr(exc, "response", None), "headers", None)
    try:
        value = float(headers.get("retry-after")) if headers else None
    except (TypeError, ValueError):
        return None
    return value if value is not None and 0 < value <= MAX_RETRY_AFTER else None


def _cooldown_default() -> float:
    try:
        return max(0.0, float(os.environ.get("SJ_LLM_FALLBACK_COOLDOWN", "60")))
    except ValueError:
        return 60.0


def _accepts(fn: Any, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


class FallbackChat:
    def __init__(self, chain: list[tuple[str, Any]], cooldown: float | None = None, clock=time.monotonic):
        if not chain:
            raise ValueError("FallbackChat needs at least one adapter")
        self.chain = chain                                       # [(label, adapter), ...] in the order to try
        self.cooldown = _cooldown_default() if cooldown is None else cooldown
        self._clock = clock
        self._until = [0.0] * len(chain)                         # skip adapter i until this time
        self._last = 0                                           # index of the adapter that answered last
        self._lock = threading.Lock()

    @property
    def model(self) -> str | None:
        return getattr(self.chain[self._last][1], "model", None)

    @property
    def tokens(self) -> int:
        return sum(getattr(llm, "tokens", 0) or 0 for _, llm in self.chain)

    def _order(self) -> list[int]:
        now = self._clock()
        with self._lock:
            ready = [i for i in range(len(self.chain)) if self._until[i] <= now]
            cooling = sorted((i for i in range(len(self.chain)) if self._until[i] > now), key=lambda i: self._until[i])
        return ready + cooling                                   # all cooling down: still try, soonest-free first

    @staticmethod
    def _for(idx: int, messages: list[dict]) -> list[dict]:
        out = []
        for m in messages:
            raw = m.get("raw")
            if isinstance(raw, _Tagged):
                m = {**m, "raw": raw.raw if raw.idx == idx else None}
            out.append(m)
        return out

    def generate(self, messages: list[dict], system: str | None = None, tools: list[dict] | None = None) -> LLMTurn:
        last_exc: BaseException | None = None
        for i in self._order():
            label, llm = self.chain[i]
            kw: dict = {}
            if system is not None and _accepts(llm.generate, "system"):
                kw["system"] = system
            if tools is not None and _accepts(llm.generate, "tools"):
                kw["tools"] = tools
            try:
                turn = llm.generate(self._for(i, messages), **kw)
            except Exception as exc:
                if not should_fall_back(exc):
                    raise
                last_exc = exc
                if is_rate_limited(exc):
                    wait = _retry_after(exc) or self.cooldown
                    with self._lock:
                        self._until[i] = self._clock() + wait
                log.warning("llm %s failed (%s: %s); trying the next provider",
                            label, type(exc).__name__, str(exc)[:200])
                continue
            if i != self._last:
                log.info("llm answering with %s (%s)", label, getattr(llm, "model", "?"))
            self._last = i
            if turn.raw is not None:
                turn.raw = _Tagged(i, turn.raw)
            return turn
        assert last_exc is not None
        raise last_exc
