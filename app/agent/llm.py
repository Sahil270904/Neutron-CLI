"""LLM and embedding provider factory (configurable via .env)."""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Any

from langchain_core.embeddings import Embeddings

from app.config import get_settings


@lru_cache(maxsize=1)
def get_chat_model() -> Any:
    """Return the configured chat model (tool-calling capable, temperature 0)."""
    s = get_settings()

    if s.llm_provider == "openai":
        if not s.openai_api_key or not s.openai_api_key.get_secret_value():
            raise RuntimeError(
                "OPENAI_API_KEY is not set. Copy .env.example to .env and add your key "
                "(or set LLM_PROVIDER=ollama to run locally)."
            )
        from langchain_openai import ChatOpenAI

        kwargs: dict[str, Any] = {
            "model": s.llm_model,
            "api_key": s.openai_api_key.get_secret_value(),
            "temperature": 0,
            "streaming": True,
        }
        if s.openai_base_url:
            kwargs["base_url"] = s.openai_base_url
        return ChatOpenAI(**kwargs)

    if s.llm_provider == "anthropic":
        # Claude API or any Anthropic-format proxy (e.g. a local AgentRouter proxy).
        api_key = (
            s.anthropic_api_key.get_secret_value()
            if s.anthropic_api_key and s.anthropic_api_key.get_secret_value()
            else os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")
        )
        if not api_key:
            raise RuntimeError(
                "LLM_PROVIDER=anthropic needs ANTHROPIC_API_KEY (or ANTHROPIC_AUTH_TOKEN) in .env."
            )
        base_url = s.anthropic_base_url or os.environ.get("ANTHROPIC_BASE_URL") or None
        try:
            from langchain_anthropic import ChatAnthropic
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "LLM_PROVIDER=anthropic requires: pip install langchain-anthropic"
            ) from exc
        kwargs = {
            "model": s.llm_model,
            "api_key": api_key,
            "temperature": 0,
            "max_tokens": 4096,
            "streaming": True,
        }
        if base_url:
            kwargs["base_url"] = base_url
        return ChatAnthropic(**kwargs)

    if s.llm_provider == "ollama":
        try:
            from langchain_ollama import ChatOllama
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "LLM_PROVIDER=ollama requires the optional package: pip install langchain-ollama"
            ) from exc
        return ChatOllama(
            model=s.ollama_llm_model,
            base_url=s.ollama_base_url,
            temperature=0,
        )

    if s.llm_provider == "gemini":
        if not s.google_api_key or not s.google_api_key.get_secret_value():
            raise RuntimeError("GOOGLE_API_KEY is not set for LLM_PROVIDER=gemini.")
        try:
            from langchain_google_genai import ChatGoogleGenerativeAI
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "LLM_PROVIDER=gemini requires: pip install langchain-google-genai"
            ) from exc
        return ChatGoogleGenerativeAI(
            model=s.llm_model,
            google_api_key=s.google_api_key.get_secret_value(),
            temperature=0,
        )

    raise ValueError(f"Unsupported LLM_PROVIDER: {s.llm_provider!r}")


class LocalEmbeddings(Embeddings):
    """Local CPU embeddings via model2vec static models (numpy only, no API key).

    Default model: minishlab/potion-retrieval-32M (512 dims). Downloaded once from
    Hugging Face on first use, then cached locally (~/.cache/huggingface).
    """

    def __init__(self, model_name: str) -> None:
        self._model_name = model_name
        self._model: Any = None

    def _ensure(self) -> Any:
        if self._model is None:
            try:
                from model2vec import StaticModel
            except ImportError as exc:  # pragma: no cover
                raise RuntimeError(
                    "EMBEDDING_PROVIDER=local requires: pip install model2vec"
                ) from exc
            self._model = StaticModel.from_pretrained(self._model_name)
        return self._model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors = self._ensure().encode(list(texts))
        return [[float(x) for x in vec] for vec in vectors]

    def embed_query(self, text: str) -> list[float]:
        return [float(x) for x in self._ensure().encode([text])[0]]


@lru_cache(maxsize=1)
def get_embeddings() -> Any:
    """Return the configured embeddings model."""
    s = get_settings()
    provider = s.embedding_provider if s.embedding_provider != "auto" else s.llm_provider

    if provider == "openai":
        if not s.openai_api_key or not s.openai_api_key.get_secret_value():
            raise RuntimeError("OPENAI_API_KEY is not set (needed for embeddings).")
        from langchain_openai import OpenAIEmbeddings

        kwargs: dict[str, Any] = {
            "model": s.embedding_model,
            "api_key": s.openai_api_key.get_secret_value(),
        }
        if s.openai_base_url:
            kwargs["base_url"] = s.openai_base_url
        # `dimensions` is only supported by the text-embedding-3-* family
        if s.embedding_model.startswith("text-embedding-3"):
            kwargs["dimensions"] = s.embedding_dim
        return OpenAIEmbeddings(**kwargs)

    if provider == "ollama":
        try:
            from langchain_ollama import OllamaEmbeddings
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "Ollama embeddings require the optional package: pip install langchain-ollama"
            ) from exc
        return OllamaEmbeddings(
            model=s.ollama_embedding_model,
            base_url=s.ollama_base_url,
        )

    if provider == "gemini":
        if not s.google_api_key or not s.google_api_key.get_secret_value():
            raise RuntimeError("GOOGLE_API_KEY is not set (needed for embeddings).")
        try:
            from langchain_google_genai import GoogleGenerativeAIEmbeddings
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "Gemini embeddings require: pip install langchain-google-genai"
            ) from exc
        return GoogleGenerativeAIEmbeddings(
            model=s.embedding_model,
            google_api_key=s.google_api_key.get_secret_value(),
        )

    if provider == "local":
        return LocalEmbeddings(s.local_embedding_model)

    if provider == "anthropic":
        raise RuntimeError(
            "The Anthropic protocol has no embeddings endpoint. Set EMBEDDING_PROVIDER "
            "in .env (e.g. local, ollama, openai, or gemini)."
        )

    raise ValueError(f"Unsupported embedding provider: {provider!r}")
