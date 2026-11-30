"""One place for the embedding model, so the nightly sync (rag/sync.py) and the search tool can never drift apart.
Nomic Embed v1.5 (768 dims = vector(768) in rag/schema.sql). Nomic needs these prefixes, so do not remove them.
Changing MODEL means re-embedding every chunk.

Production notes:
* The model runs Nomic's own code (trust_remote_code). Both the weights and that code are pinned to the revisions tested
  on 30 Nov 2026, so a new upstream commit can never change embeddings or break startup on a fresh server.
* The first load downloads ~0.5 GB into the Hugging Face cache (HF_HOME; deploy/bot.service sets it to a folder the
  service user can write). Loading is guarded by a lock: the start-up warm-up thread and the first requests share one load
  instead of each loading a copy (~1 GB of memory each).
"""
from __future__ import annotations

import threading

MODEL = "nomic-ai/nomic-embed-text-v1.5"
MODEL_REVISION = "e9b6763023c676ca8431644204f50c2b100d9aab"          # nomic-ai/nomic-embed-text-v1.5
CODE_REVISION = "7710840340a098cfb869c4f65e87cf2b1b70caca"           # nomic-ai/nomic-bert-2048 (the remote model code)

_LOCK = threading.Lock()
_MODEL = None


def _model():
    global _MODEL
    if _MODEL is not None:
        return _MODEL
    with _LOCK:
        if _MODEL is None:
            import os
            os.environ.setdefault("USE_TF", "0")        # PyTorch only: transformers 4.x otherwise imports TensorFlow and fails on Keras 3
            from sentence_transformers import SentenceTransformer   # loaded once per process (~0.5 GB, a few seconds)
            _MODEL = SentenceTransformer(MODEL, trust_remote_code=True, revision=MODEL_REVISION,
                                         model_kwargs={"code_revision": CODE_REVISION})
    return _MODEL


def embed_documents(texts: list[str]) -> list[list[float]]:
    return _model().encode(["search_document: " + t for t in texts], normalize_embeddings=True).tolist()


def embed_query(question: str) -> list[float]:
    return _model().encode("search_query: " + question, normalize_embeddings=True).tolist()
