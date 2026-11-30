"""Source links under a chat reply ("Returns & Exchanges" -> /terms-and-conditions), the way shopping assistants link the
policy an answer came from instead of naming it in the sentence.

The chat model is told not to name or link the page (SOURCE_RULE, added by the router for chat only; voice reads no links).
sources_for_reply() then picks the store pages this turn's search_policies results returned that the reply actually used:
a page counts as used when its chunk shares enough distinctive words with the reply. Every link comes from a tool result
(the page's own path), so no link is invented. strip_source_mentions() removes a leftover "According to our ... page," lead-in.
"""
from __future__ import annotations

import re

MAX_SOURCES = 2
MIN_SHARED_WORDS = 6

SOURCE_RULE = (
    "\n\nPolicy sources (chat only): when you answer from the store's pages, state the rule directly (for example \"Only "
    "accessories can be exchanged, within seven days of purchase.\"). Do not name the page or section it came from "
    "(no \"According to our Terms and Conditions\") and do not link it: a link to the page is shown under your reply automatically."
)

_STOP = set("""a about above after again all also an and any are as at be because been before being below between both but by
can could did do does doing down during each few for from further had has have having he her here hers him his how i if in
into is it its itself just me more most my no nor not now of off on once only or other our out over own same she should so
some such than that the their them then there these they this those through to too under until up very was we were what when
where which while who whom why will with would you your yours store please contact phone email""".split())
_WORD = re.compile(r"[a-z][a-z'-]{3,}")
_MENTION = re.compile(
    r"(?:^|(?<=[.!?]\s)|(?<=\n))\s*(?:according\s+to|as\s+(?:stated|noted|mentioned)\s+(?:in|on)|per|based\s+on)\s+"
    r"(?:our|the|its|the\s+store'?s)\s+[^.,:\n]{0,80}?(?:page|policy|policies|section|terms(?:\s+and\s+conditions)?|faq)s?\b"
    r"[^,.:\n]{0,40}?[,:]\s*", re.I)


# "(See Terms and Conditions > Protection Plan & Floor Models.)" or a closing "See our Returns page for details."
_SEE_ALSO = re.compile(
    r"\s*\(\s*(?:see|source|from|per)\b[^()\n]{0,120}\)"
    r"|(?:(?<=[.!?])|^)[ \t]*(?:for\s+(?:more\s+)?details,?\s+)?see\s+(?:our|the)\s+[^.\n]{0,100}?"
    r"(?:page|policy|policies|section|terms(?:\s+and\s+conditions)?|faq)s?\b[^.\n]{0,40}\.",
    re.I | re.M)


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def _label(chunk: dict) -> str:
    heading = (chunk.get("heading") or chunk.get("title") or "").strip()
    return heading.split(">")[-1].strip().rstrip(".") or (chunk.get("title") or "Store policy")


def sources_for_reply(reply: str, results: list) -> list[dict]:
    """[{"label", "url"}] for the store pages the reply used, best match first, one per page."""
    reply_words = _words(reply)
    scored: list[tuple[int, str, dict]] = []
    for r in results:
        if not isinstance(r, dict) or r.get("found") is False:
            continue
        for c in r.get("chunks") or []:
            page = c.get("page") if isinstance(c, dict) else None
            if not isinstance(page, str) or not page.startswith("/") or page.startswith("//"):
                continue
            shared = len(reply_words & _words(str(c.get("content") or "")))
            if shared >= MIN_SHARED_WORDS:
                scored.append((shared, page, c))
    out, seen = [], set()
    for _, page, c in sorted(scored, key=lambda s: -s[0]):
        if page in seen:
            continue
        seen.add(page)
        out.append({"label": _label(c)[:60], "url": page})
        if len(out) == MAX_SOURCES:
            break
    return out


def unlink_sources(reply: str, sources: list[dict]) -> str:
    """A markdown link to a page that is already shown as a source link keeps only its text."""
    for s in sources:
        reply = re.sub(r"\[([^\]]+)\]\(" + re.escape(s["url"]) + r"/?\)", r"\1", reply)
    return reply


def strip_source_mentions(reply: str) -> str:
    """'According to our Terms and Conditions – Returns & Exchanges page, only accessories...' -> 'Only accessories...'"""
    out = _MENTION.sub("", reply)
    out = _SEE_ALSO.sub("", out)
    out = re.sub(r"[ \t]+([.,!?])", r"\1", out)
    # capitalise a sentence that now starts lower-case
    out = re.sub(r"(^|[.!?]\s+|\n)([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)
    return out
