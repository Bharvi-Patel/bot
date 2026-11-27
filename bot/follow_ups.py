"""Suggested follow-up questions for the chat widget (shown as tappable chips under a reply).

The model that writes the reply also writes the follow-ups, on one last line:
    FOLLOW_UPS: Cheapest sofa? | Sofas with a recliner | What is your return policy?
split_follow_ups() takes that line off the reply (so it is never shown, checked as reply text or sent back as history)
and returns the cleaned questions. Chat only: the rule is added in the router, never to bot/prompt.py, which the voice
prompt (bot/ringg_prompt.py) is built from.
"""
from __future__ import annotations

import re

MAX_FOLLOW_UPS = 3
MAX_CHARS = 70

FOLLOW_UP_RULE = """
Follow-up suggestions (chat only):
- After your answer, add one last line that starts with FOLLOW_UPS: and gives 3 short questions the customer might ask next, separated by |. Example: FOLLOW_UPS: Which of these is cheapest? | Do you have matching recliners? | What is your return policy?
- Each one must follow on from this answer, be written as the customer would type it, be under 60 characters, and be something the store tools can answer (products, prices, categories, brands, shipping, pickup, policies, hours).
- Never put a price in them unless the customer named it, and never links, phone numbers, emails, coupons, discounts or orders.
- Leave the line out when you could not answer, refused, or the customer only greeted or thanked you."""

_LINE = re.compile(r"^[ \t>*_-]*follow[ _-]?ups?\**\s*:\**[ \t]*(.*)$", re.IGNORECASE | re.MULTILINE)
_BANNED = re.compile(r"https?://|www\.|@|\d{3}\D{0,2}\d{3}\D?\d{4}|coupon|discount|promo", re.IGNORECASE)
_MONEY = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)")


def split_follow_ups(text: str | None, user_said: str = "") -> tuple[str, list[str]]:
    """(reply without the FOLLOW_UPS line, up to MAX_FOLLOW_UPS clean questions). Text with no such line comes back unchanged."""
    if not text:
        return text or "", []
    found = list(_LINE.finditer(text))
    if not found:
        return text, []
    raw = found[-1].group(1)
    reply = _LINE.sub("", text).rstrip()
    said_numbers = {n.replace(",", "") for n in re.findall(r"\d[\d,]*", user_said or "")}
    out: list[str] = []
    for part in raw.split("|"):
        q = part.strip().strip("\"'`*•-").strip()
        q = re.sub(r"^\d+[.)]\s*", "", q)
        if len(q) < 3 or len(q) > MAX_CHARS or _BANNED.search(q):
            continue
        if any(m.replace(",", "") not in said_numbers for m in _MONEY.findall(q)):   # a budget the customer never gave
            continue
        if q.lower() not in (o.lower() for o in out):
            out.append(q)
        if len(out) == MAX_FOLLOW_UPS:
            break
    return reply, out
