"""Suggested next questions ("chips" under a chat reply, like the ones shopping assistants show).

The model writes them at the end of the same answer (no extra model call: the provider's token limit is the bottleneck), on a
line that starts with FOLLOW_UP_MARKER. split_follow_ups() takes that line off the reply before the reply check, so the
customer-facing text and the history mw keeps never contain it. Each suggestion is then checked on its own: short, a
question the tools can answer, no prices, links, emails or phone numbers, nothing the bot must refuse (discounts, order
changes). A suggestion that fails is dropped; no suggestions is always a valid result.

Chat only: the voice agent (Ringg) has no buttons, so the rule is added by the router, not by the shared prompt.
"""
from __future__ import annotations

import re

FOLLOW_UP_MARKER = "Next questions:"
MAX_FOLLOW_UPS = 3
MAX_CHARS = 70                     # mw accepts up to 80; chips longer than this wrap badly in the widget

FOLLOW_UP_RULE = (
    "\n\nSuggested next questions (chat only): after your answer, add one last line that starts with "
    f"\"{FOLLOW_UP_MARKER}\" followed by up to {MAX_FOLLOW_UPS} short questions the customer is likely to ask next, separated by "
    "\" | \". Write each one as the customer would type it (for example \"What sizes does this bed come in?\", \"Do you have a "
    "matching nightstand?\", \"Does delivery include assembly?\"), under 60 characters, about something you just discussed or "
    "the natural next step: other sizes or colors, matching pieces, similar products, financing, delivery, warranty, returns, "
    "store hours. Only suggest questions your tools can answer. Never suggest discounts, coupons, deals, price matching, "
    "stock checks, or cancelling or changing an order, and never put a price, link, phone number or email in them. "
    "They are buttons the CUSTOMER presses to ask YOU, so never ask the customer about their needs or taste: "
    "not \"What shape do you prefer?\" but \"Do you have round dining tables?\"; not \"Do you need a matching bench?\" "
    "but \"Is there a matching bench?\"; not \"Would you like a table with a leaf?\" but \"Do any tables have an "
    "extension leaf?\". "
    "Leave the line out when you refused the request or could not answer it."
)

_MARKER_LINE = re.compile(r"^[\s*_#>-]*next\s+questions?\s*[*_]*\s*:\s*[*_]*\s*(.*)$", re.I)
_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
_NOT_ANSWERABLE = re.compile(
    r"\b(?:discount\w*|coupon\w*|promo\w*|deals?|sales?\s+(?:going|right\s+now|today)|price[\s-]*match\w*|in\s+stock|stock|"
    r"cancel\w*|change\s+my\s+order|modify|refund\s+my|track\w*|where\s+is\s+my)\b", re.I)
# The bot asking the shopper ("What shape do you prefer?", "Would you like ...?", "What's your budget?") instead of a question
# the shopper would ask the store. "Do you have / offer / deliver ...?" are the shopper's own words and stay.
_ASKS_THE_CUSTOMER = re.compile(
    r"\b(?:do|did|would|will|are|were)\s+you\s+(?:prefer|need|want|like|plan|mean|have\s+in\s+mind|looking|interested|"
    r"shopping|thinking|furnishing|considering|leaning)\b|"
    r"\byou(?:'d|\s+would)\s+(?:like|prefer)\b|"
    r"\b(?:your|you'?re)\s+(?:budget|price\s+range|room|space|style|taste|preference\w*|needs?|home|decor|"
    r"(?:living|dining|bed)\s*room|measurements?)\b|"
    r"\bhow\s+(?:many|much|big|large|long|wide)\b[^?]*\bdo\s+you\b", re.I)
_UNSAFE = re.compile(r"\$|https?://|www\.|@|\b\d{3}[\s.-]?\d{3}[\s.-]?\d{4}\b|\d{4,}")


def _clean(q: str) -> str:
    q = _BULLET.sub("", q).strip().strip("*_\"'“”`").strip()
    return re.sub(r"\s+", " ", q)


def _ok(q: str, asked: str) -> bool:
    if not (6 <= len(q) <= MAX_CHARS) or _UNSAFE.search(q) or _NOT_ANSWERABLE.search(q)             or _ASKS_THE_CUSTOMER.search(q):
        return False
    return q.rstrip("?.! ").lower() != asked.rstrip("?.! ").lower()


def split_follow_ups(text: str | None, asked: str = "") -> tuple[str | None, list[str]]:
    """(reply without the suggestions line, the suggestions that passed). Text without the marker comes back unchanged."""
    if not text:
        return text, []
    lines = text.rstrip().split("\n")
    for i in range(len(lines) - 1, -1, -1):
        m = _MARKER_LINE.match(lines[i])
        if not m:
            continue
        inline = m.group(1).strip()
        raw = inline.split("|") if inline else [ln for ln in lines[i + 1:] if ln.strip()]
        if not inline and any(not _BULLET.match(ln) for ln in raw):     # the marker was mid-reply, not a list header
            break
        reply = "\n".join(lines[:i]).rstrip()
        out: list[str] = []
        for q in map(_clean, raw):
            if _ok(q, asked) and q.lower() not in {o.lower() for o in out}:
                out.append(q)
        return (reply or None), out[:MAX_FOLLOW_UPS]
    return text, []
