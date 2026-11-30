"""Chat replies stop ending with the store's phone and email every time.

The shared rules make the model add the store's contact details whenever the store has to act or a page does not fully
answer. In a chat window that is noise at the end of nearly every answer. Shopping assistants instead say "contact the
store" briefly and put a link under the answer. move_contacts_to_link() does that after the reply check:

* the customer asked how to reach the store (phone, email, call, contact...) -> the reply is left as it is;
* the store has no live contact page -> the reply is left as it is (the details are then the only way to reach it);
* otherwise a trailing contact block ("If you need help, contact the store:\nPhone: ...\nEmail: ...") becomes one short
  line, an inline "contact us at <phone> or <email>" loses the numbers, and a "Contact us" link to the store's own
  contact page is added under the reply.

Chat only. Voice already never volunteers phone numbers (bot/ringg_prompt.py).
"""
from __future__ import annotations

import re
import time

from bot.context import ChatContext

CONTACT_TTL = 300                       # seconds the store's contact page path is kept, per store
_CONTACT_PAGE: dict[str, tuple[float, str | None]] = {}

ASKS_FOR_CONTACT = re.compile(
    r"\b(?:phone|number|call|calling|email|e-mail|contact|reach|talk\s+to|speak\s+(?:to|with)|address|text\s+you)\b", re.I)

_PHONE = r"\(?\d{3}\)?[\s.\-‑‐]?\d{3}[\s.\-‑‐]\d{4}"
_EMAIL = r"[\w.+-]+@[\w-]+\.[\w.-]+"
# "[store phone]", "[Store Email]": the model wrote a stand-in instead of calling get_store_info
PLACEHOLDER = re.compile(r"\[(?:the\s+)?(?:store'?s?\s+)?(?:phone(?:\s+number)?|email(?:\s+address)?|contact\s+details|number)\]", re.I)
_CONTACT_LINE = re.compile(
    rf"^\s*(?:[-*•]\s*)?(?:\*\*)?(?:phone|tel|call|email|e-mail)?(?:\*\*)?\s*:?\s*(?:\*\*)?(?:{_PHONE}|{_EMAIL}|{PLACEHOLDER.pattern})(?:\*\*)?\.?\s*$", re.I)
_LEAD_IN = re.compile(r"^[^\n]{0,160}\b(?:contact|reach|call|get in touch|assistance|help)\b[^\n]{0,80}:\s*$", re.I)
_INLINE = re.compile(
    rf"\s+(?:at|on|via|by\s+calling|by\s+phone\s+at)\s+(?:\*\*)?{_PHONE}(?:\*\*)?"
    rf"(?:\s*(?:,|or|and)\s+(?:by\s+)?(?:email(?:ing)?\s+(?:at\s+)?|at\s+)?(?:\*\*)?{_EMAIL}(?:\*\*)?)?"
    rf"|\s+(?:at|via)\s+(?:\*\*)?{_EMAIL}(?:\*\*)?", re.I)

POINTER = "You can reach the store through the Contact us link below."
_SAYS_CONTACT = re.compile(r"\b(?:contact|reach|call)\s+(?:the\s+store|us)\b|\bget\s+in\s+touch\b", re.I)


def contact_page(store_uuid: str | None) -> str | None:
    """Path of the store's live contact page ("/contact-us"), from GET /stores, cached per store. None if it has none."""
    if not store_uuid:
        return None
    hit = _CONTACT_PAGE.get(store_uuid)
    if hit and time.monotonic() - hit[0] < CONTACT_TTL:
        return hit[1]
    path = None
    try:
        from bot.api_client import get_client
        for p in get_client(ChatContext(store_uuid=store_uuid)).store_pages():
            slug = str(p.get("slug") or "")
            if "contact" in slug.lower() and p.get("status") == 1 and re.fullmatch(r"[A-Za-z0-9_\-]{1,80}", slug):
                path = f"/{slug}"
                break
    except Exception:                                 # API down: leave replies untouched, and retry in a minute, not every message
        _CONTACT_PAGE[store_uuid] = (time.monotonic() - CONTACT_TTL + 60, None)
        return None
    _CONTACT_PAGE[store_uuid] = (time.monotonic(), path)
    return path


def move_contacts_to_link(reply: str, question: str, page: str | None, force: bool = False) -> tuple[str, dict | None]:
    """(reply, {"label": "Contact us", "url": page} or None). Unchanged when the customer asked for contact details,
    when there is no contact page, or when the reply has no contact details to move."""
    if not page or (not force and ASKS_FOR_CONTACT.search(question or "")):
        return reply, None
    lines = reply.rstrip().split("\n")
    end = len(lines)
    while end and (not lines[end - 1].strip() or _CONTACT_LINE.match(lines[end - 1])):
        end -= 1
    moved = any(_CONTACT_LINE.match(l) for l in lines[end:])
    if moved:
        if end and _LEAD_IN.match(lines[end - 1]):
            end -= 1
        body = "\n".join(lines[:end]).rstrip()
        last = body.split("\n\n")[-1] if body else ""
        # "Please contact the store so they can review..." already says it; the link under the reply is enough
        if not _SAYS_CONTACT.search(last):
            body = (body + "\n\n" + POINTER) if body else POINTER
    else:
        body = reply
    # "contact us at <phone> or <email>" -> "contact us using the Contact us link below" (then no separate pointer line)
    inline = _INLINE.sub(" using the Contact us link below", body, count=1)
    if inline != body:
        moved, body = True, _INLINE.sub("", inline).replace("\n\n" + POINTER, "")
    if not moved:
        return reply, None
    return body.strip(), {"label": "Contact us", "url": page}
