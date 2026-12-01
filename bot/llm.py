"""One place that picks the provider. SJ_LLM_PROVIDER in .env: "groq" (default), "gemini", "ollama", or an
OpenAI-compatible one: "mistral", "openrouter", "openai" (see llm_openai_compat.py).

Optional backup providers, tried when the main one is rate-limited or down (see llm_fallback.py):
  SJ_LLM_FALLBACK=gemini,mistral          or  provider:model, e.g.  gemini:gemini-2.5-flash,groq:llama-3.3-70b-versatile
SJ_LLM_MODEL only sets the MAIN provider's model; a backup uses its own default unless given as provider:model.
"""
import logging
import os

log = logging.getLogger(__name__)

PROVIDERS = ("groq", "gemini", "ollama", "mistral", "openrouter", "openai")


def _default_model(provider: str) -> str:
    if provider == "gemini":
        from bot.llm_gemini import DEFAULT_MODEL
        return DEFAULT_MODEL
    if provider == "groq":
        from bot.llm_groq import DEFAULT_MODEL
        return DEFAULT_MODEL
    if provider == "ollama":
        from bot.llm_ollama import DEFAULT_MODEL
        return DEFAULT_MODEL
    from bot.llm_openai_compat import PRESETS
    return PRESETS[provider]["model"]


def _build(provider: str, model: str | None = None):
    """One adapter. model=None means SJ_LLM_MODEL or the adapter's default (the main provider's behaviour)."""
    provider = provider.lower()
    if provider == "gemini":
        from bot.llm_gemini import GeminiChat
        return GeminiChat(model=model)
    if provider == "groq":
        from bot.llm_groq import GroqChat
        llm = GroqChat(model=model)
        llm.ensure_model()
        return llm
    if provider == "ollama":
        from bot.llm_ollama import OllamaChat
        llm = OllamaChat(model=model)
        llm.ensure_model()
        return llm
    if provider in ("mistral", "openrouter", "openai"):
        from bot.llm_openai_compat import OpenAICompatChat
        llm = OpenAICompatChat(preset=provider, model=model)
        llm.ensure_model()
        return llm
    raise RuntimeError(f"Unknown SJ_LLM_PROVIDER {provider!r} (use {', '.join(repr(p) for p in PROVIDERS)})")


def _fail_fast(llm) -> None:
    """With a backup waiting, a 429 should hand over at once instead of the SDK sleeping on Retry-After (that sleep
    is what made one chat take 64 s). Groq / OpenAI-style SDK clients support with_options; others are left alone."""
    client = getattr(llm, "_client", None)
    if client is not None and hasattr(client, "with_options"):
        try:
            llm._client = client.with_options(max_retries=0)
        except Exception:
            pass


def parse_fallback(value: str) -> list[tuple[str, str | None]]:
    """'gemini, groq:llama-3.3-70b-versatile' -> [('gemini', None), ('groq', 'llama-3.3-70b-versatile')]."""
    out = []
    for item in (value or "").split(","):
        item = item.strip()
        if not item:
            continue
        provider, _, model = item.partition(":")
        provider = provider.strip().lower()
        if provider not in PROVIDERS:
            raise RuntimeError(f"Unknown provider {provider!r} in SJ_LLM_FALLBACK (use {', '.join(PROVIDERS)})")
        out.append((provider, model.strip() or None))
    return out


def get_llm(build=_build):
    provider = os.environ.get("SJ_LLM_PROVIDER", "groq").lower()
    main = build(provider)
    backups = parse_fallback(os.environ.get("SJ_LLM_FALLBACK", ""))
    if not backups:
        log.info("llm: %s %s (no backup provider: SJ_LLM_FALLBACK is not set)", provider, getattr(main, "model", ""))
        return main

    from bot.llm_fallback import FallbackChat

    chain = [(provider, main)]
    for name, model in backups:
        model = model or _default_model(name)
        try:
            chain.append((f"{name}:{model}", build(name, model)))
        except (Exception, SystemExit) as exc:                   # a broken backup must not stop the main provider
            log.error("SJ_LLM_FALLBACK: %s:%s is disabled: %s", name, model, exc)
    if len(chain) == 1:
        log.error("llm: %s %s with NO working backup (see the SJ_LLM_FALLBACK errors above)", provider,
                  getattr(main, "model", ""))
        return main
    for _, llm in chain[:-1]:
        _fail_fast(llm)
    log.info("llm chain: %s", " -> ".join(label for label, _ in chain))
    return FallbackChat(chain)
