"""Shoppers' words vs the catalog's words ("cushions" vs "Accent Pillows", "couch" vs "Sofas").

Used only when the customer's own word finds nothing: list_categories then tries these alternatives itself and says which
one matched, and search_products points the model at them. The model is told not to invent synonyms (it guessed wrong
categories), so the list lives here, where it is deterministic and tested. Keys and values are lower-case and singular;
an alternative only helps if a category title in the store actually contains it, so a word missing from one store's
catalog costs nothing.
"""
from __future__ import annotations

SYNONYMS: dict[str, tuple[str, ...]] = {
    # living room
    "cushion": ("pillow", "accent pillow", "throw pillow"),
    "throw pillow": ("accent pillow", "pillow"),
    "couch": ("sofa", "sectional"),
    "settee": ("loveseat", "sofa"),
    "davenport": ("sofa",),
    "chesterfield": ("sofa",),
    "sofa bed": ("sleeper", "futon"),
    "sleeper sofa": ("sleeper",),
    "armchair": ("accent chair", "chair"),
    "lounge chair": ("accent chair", "chair"),
    "footstool": ("ottoman",),
    "pouf": ("ottoman",),
    "coffee table": ("cocktail table", "occasional table"),
    "cocktail table": ("coffee table",),
    "end table": ("side table", "accent table", "occasional table"),
    "side table": ("end table", "accent table"),
    "tv stand": ("media", "entertainment", "tv console"),
    "entertainment center": ("media", "tv stand"),
    "bookshelf": ("bookcase",),
    "bookcase": ("bookshelf",),
    # bedroom
    "bedside table": ("nightstand",),
    "night stand": ("nightstand",),
    "bureau": ("dresser", "chest"),
    "chest of drawers": ("chest", "dresser"),
    "wardrobe": ("armoire",),
    "bed frame": ("bed",),
    "box spring": ("foundation",),
    "mattress topper": ("topper",),
    "duvet": ("comforter", "bedding"),
    "blanket": ("throw", "bedding"),
    "bunk": ("bunk bed",),
    # dining and other rooms
    "kitchen table": ("dining table", "dining"),
    "dinette": ("dining",),
    "barstool": ("bar stool", "stool"),
    "carpet": ("rug",),
    "lamp": ("lighting", "lamp"),
    "patio": ("outdoor",),
    "garden furniture": ("outdoor",),
}


def alternatives(word: str) -> tuple[str, ...]:
    """Catalog words to try for a shopper's word (singular or plural, any case); () when there are none."""
    w = " ".join((word or "").lower().split())
    if w in SYNONYMS:
        return SYNONYMS[w]
    for suffix in ("es", "s"):                     # cushions -> cushion, couches -> couch
        if w.endswith(suffix) and w[: -len(suffix)] in SYNONYMS:
            return SYNONYMS[w[: -len(suffix)]]
    return ()
