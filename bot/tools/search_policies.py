"""search_policies: finds store policy / guide / FAQ text for the bot to answer from (data map 5.5, 5.6).

Hybrid search over the pgvector table rag_chunks:
  1. vector search with cosine similarity on the embedded question
  2. Postgres full-text search on the question's words
  3. the two rankings are merged (reciprocal rank fusion)
  4. anything below the cosine cutoff is dropped; if nothing is left, found=False and the bot must not answer from RAG

Reads only rag_chunks, in the separate Postgres (RAG_DB_URL). It never touches the shop's MySQL database.
Never returns prices, stock or delivery dates from this text: those come from the product and order tools.
"""
from __future__ import annotations

import logging
import os
import re
import threading
from typing import Any, Callable

from bot.store_config import resolve_store_uuid

log = logging.getLogger(__name__)

DEFAULT_TYPES = ["policy", "guide", "faq"]
ALLOWED_TYPES = {"policy", "guide", "faq", "brand_info", "blog"}
CUTOFF = float(os.environ.get("SJ_RAG_CUTOFF", "0.55"))    # tune on the evaluation set (Appendix D)
FETCH = 8          # candidates pulled from each search
TOP_K = 6          # chunks handed to the model (map: 6 to 8)
RRF_K = 60
MAX_QUESTION_CHARS = 500

STOP = set(
    "a an the is are was were do does did you your i my me we our can could would should will of to for in on and or "
    "what how when where why who which that this it be if with at about there any have has get tell please".split()
)

COLS = "id, source_type, source_key, title, heading, url_path, content, 1 - (embedding <=> %s::vector) AS similarity"
VECTOR_SQL = (
    f"SELECT {COLS} FROM rag_chunks "
    "WHERE store_uuid = %s AND source_type = ANY(%s) AND embedding IS NOT NULL "
    "ORDER BY embedding <=> %s::vector LIMIT %s"
)
KEYWORD_SQL = (
    f"SELECT {COLS} FROM rag_chunks "
    "WHERE store_uuid = %s AND source_type = ANY(%s) AND embedding IS NOT NULL "
    "AND to_tsvector('english', content) @@ websearch_to_tsquery('english', %s) "
    "ORDER BY ts_rank_cd(to_tsvector('english', content), websearch_to_tsquery('english', %s)) DESC LIMIT %s"
)

NOTE_FOUND = (
    "Answer ONLY from these chunks. Quote policy text faithfully and name the page it came from "
    "(for example 'According to our Returns page ...'). Do not give prices, stock or delivery dates from this text: "
    "use the product and order tools for those. No medical claims. If the chunks do not fully answer the question, say what they do "
    "say and point the customer to the store phone or email (get_store_info)."
)
WEAK_MATCH = 0.65   # best chunk below this: the pages are only loosely related to the question
NOTE_WEAK = (
    "These pages are only loosely related to the question. First check whether they directly answer it. If they do not "
    "(for example financing or warranty text for a question about coupons or cleaning), begin your reply by saying you "
    "don't have that information, then point the customer to the store phone or email (get_store_info). "
    "Never say the store does or does not offer something unless these pages say so. "
    "If they DO answer the question, just answer from them and do not say you lack the information. "
)

NOTE_NOT_FOUND = (
    "Nothing in the store's policy text covers this. Do NOT answer from general knowledge or guess. "
    "Say you don't have that information and point the customer to the store phone or email (get_store_info)."
)


# Page text written by people sometimes names another showroom (e.g. the Financing page). Sentences naming one of the store's
# scrub_terms (StoreConfig) are removed before the model sees them, so it cannot repeat them.
def scrub_text(text: str, terms: tuple[str, ...] | None = None) -> str:
    """Drop every sentence (or line) that names one of the terms; leave the rest of the chunk untouched.
    terms=None means the development store's terms, so a caller that has no store settings keeps the old behaviour."""
    if terms is None:
        from bot.dev_defaults import SOUTH_JACKSON
        terms = SOUTH_JACKSON.scrub_terms
    if not terms:
        return text
    bad = re.compile(r"\b(?:" + "|".join(re.escape(t) for t in terms) + r")\b", re.I)
    if not bad.search(text):
        return text
    kept = []
    for line in text.split("\n"):
        parts = re.split(r"(?<=[.!?])\s+", line)
        kept.append(" ".join(p for p in parts if not bad.search(p)))
    return "\n".join(kept)


# One connection to the RAG database, kept open and shared. Opening one to Neon takes about 1.5 s (TLS + auth) and every
# search runs two queries, so a new connection per query cost about 3 s a search (measured 26 Nov). Neon closes idle
# connections when it suspends the database, so a broken connection is replaced once and the query retried.
_CONN: Any = None
_CONN_URL: str | None = None
_CONN_LOCK = threading.Lock()
STATEMENT_TIMEOUT_MS = 8000
WARM_UP: dict[str, str] = {"status": "off"}    # off | loading | ready | failed (shown by /ready)


def _default_run_query(sql: str, params: list) -> list[dict]:
    global _CONN, _CONN_URL
    import psycopg
    from psycopg.rows import dict_row
    url = os.environ.get("RAG_DB_URL")
    if not url:
        raise RuntimeError("RAG_DB_URL is not set")
    with _CONN_LOCK:                                    # one query at a time on the shared connection (each takes ~0.3 s)
        for attempt in (1, 2):
            if _CONN is None or _CONN.closed or _CONN_URL != url:
                if _CONN is not None:
                    _close_quietly(_CONN)
                # TCP keepalives + tcp_user_timeout: a connection silently dropped by a NAT gateway (AWS drops idle ones after
                # ~350 s) fails within seconds instead of hanging ~15 min while holding _CONN_LOCK for every search.
                _CONN = psycopg.connect(url, row_factory=dict_row, autocommit=True, connect_timeout=5,
                                        keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=3,
                                        tcp_user_timeout=10000)
                _CONN_URL = url
                try:                                    # a runaway query cannot hold the lock either (best effort: a
                    _CONN.execute(f"SET statement_timeout = {STATEMENT_TIMEOUT_MS}", None)   # transaction pooler may drop it)
                except Exception:
                    pass
            try:
                return _CONN.execute(sql, params).fetchall()
            except psycopg.OperationalError:            # dropped by the server (Neon suspend, network): reconnect once
                _close_quietly(_CONN)
                _CONN = None
                if attempt == 2:
                    raise
    return []


def _close_quietly(con: Any) -> None:
    try:
        con.close()
    except Exception:
        pass


def warm_up() -> None:
    """Load the embedding model and open the database connection now, so the first policy question does not wait for them
    (the model takes about 30 s to load, and Ringg gives a voice tool 30 s). Never raises."""
    WARM_UP["status"] = "loading"
    try:
        from bot.embeddings import embed_query
        embed_query("warm up")
        if os.environ.get("RAG_DB_URL"):
            _default_run_query("select 1 as ok", [])
        WARM_UP["status"] = "ready"
        log.info("policy search warmed up")
    except Exception as exc:
        WARM_UP["status"], WARM_UP["error"] = "failed", type(exc).__name__
        log.error("policy search warm-up failed; policy, shipping and recommendation answers may be unavailable",
                  exc_info=True)


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


def keyword_query(question: str) -> str:
    """'What is your return policy?' -> 'return or policy' (websearch syntax; OR so long questions still match)."""
    words = [w for w in re.findall(r"[a-z0-9]+", question.lower()) if w not in STOP and len(w) > 1]
    return " or ".join(dict.fromkeys(words))


def fuse(vector_rows: list[dict], keyword_rows: list[dict], cutoff: float, top_k: int) -> list[dict]:
    """Reciprocal rank fusion of the two result lists, then drop everything under the cosine cutoff."""
    score: dict[Any, float] = {}
    rows: dict[Any, dict] = {}
    for lst in (vector_rows, keyword_rows):
        for rank, r in enumerate(lst):
            score[r["id"]] = score.get(r["id"], 0.0) + 1.0 / (RRF_K + rank + 1)
            rows[r["id"]] = r
    kept = [r for r in rows.values() if float(r["similarity"]) >= cutoff]
    kept.sort(key=lambda r: (-score[r["id"]], -float(r["similarity"])))
    return kept[:top_k]


def search_policies(args: dict[str, Any], run_query: Callable | None = None, embed_query: Callable | None = None,
                    ctx=None) -> dict[str, Any]:
    allowed_args = {"question", "source_types"}
    if not isinstance(args, dict) or set(args) - allowed_args:
        return {"error": "allowed parameters: question (required), source_types (optional)"}
    question = args.get("question")
    if not isinstance(question, str) or not question.strip():
        return {"error": "question is required"}
    question = question.strip()[:MAX_QUESTION_CHARS]
    store_uuid = resolve_store_uuid(ctx)
    if not store_uuid:                                    # never search without knowing whose pages these are
        return {"error": "policy search is unavailable right now",
                "note": "Do not guess. Point the customer to the store phone or email (get_store_info)."}
    types = args.get("source_types") or DEFAULT_TYPES
    if not isinstance(types, list) or not types or any(t not in ALLOWED_TYPES for t in types):
        return {"error": f"source_types must be a list from {sorted(ALLOWED_TYPES)}"}

    try:
        if embed_query is None:
            from bot.embeddings import embed_query as default_embed
            embed_query = default_embed
        run_query = run_query or _default_run_query
        vec = _vector_literal(embed_query(question))
        vector_rows = run_query(VECTOR_SQL, [vec, store_uuid, types, vec, FETCH])
        kw = keyword_query(question)
        keyword_rows = run_query(KEYWORD_SQL, [vec, store_uuid, types, kw, kw, FETCH]) if kw else []
    except Exception:
        log.exception("search_policies failed")
        return {"error": "policy search is unavailable right now",
                "note": "Do not guess. Point the customer to the store phone or email (get_store_info)."}

    try:
        from bot.stores import config_for
        terms = config_for(ctx).scrub_terms
    except Exception:                                     # no usable settings: scrub nothing rather than guess another store's terms
        terms = ()
    best = max((float(r["similarity"]) for r in vector_rows), default=None)
    kept = fuse(vector_rows, keyword_rows, CUTOFF, TOP_K)
    if not kept:
        return {"found": False, "cutoff": CUTOFF, "best_similarity": round(best, 3) if best is not None else None,
                "note": NOTE_NOT_FOUND}
    return {
        "found": True,
        "cutoff": CUTOFF,
        "chunks": [{
            "title": r["title"], "heading": r["heading"], "page": r["url_path"],
            "source_type": r["source_type"], "source_key": r["source_key"],
            "similarity": round(float(r["similarity"]), 3), "content": scrub_text(r["content"], terms),
        } for r in kept],
        "note": (NOTE_WEAK if max(float(r["similarity"]) for r in kept) < WEAK_MATCH else "") + NOTE_FOUND,
    }