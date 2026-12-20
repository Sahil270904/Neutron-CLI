"""Central configuration loaded from environment / .env (pydantic-settings)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- LLM & embeddings ---
    llm_provider: Literal["openai", "ollama", "gemini", "anthropic"] = "openai"
    openai_api_key: SecretStr | None = None
    # Optional OpenAI-compatible endpoint (e.g. AgentRouter, OpenRouter, vLLM, LiteLLM)
    openai_base_url: str | None = None
    google_api_key: SecretStr | None = None
    # Anthropic-compatible endpoint (Claude API or a local Anthropic-format proxy)
    anthropic_api_key: SecretStr | None = None
    anthropic_base_url: str | None = None
    llm_model: str = "gpt-4o-mini"
    # Embeddings provider: auto = follow llm_provider; or force openai|ollama|gemini|local
    embedding_provider: Literal["auto", "openai", "ollama", "gemini", "local"] = "auto"
    embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 1536
    local_embedding_model: str = "minishlab/potion-retrieval-32M"  # 512 dims, CPU, no API key

    # Optional local Ollama
    ollama_base_url: str = "http://localhost:11434"
    ollama_llm_model: str = "llama3.2"
    ollama_embedding_model: str = "nomic-embed-text"

    # --- Database ---
    database_url: str = "postgresql+psycopg://neutron:neutron@localhost:5433/neutron"

    # --- Email (SMTP) ---
    email_mode: Literal["dry_run", "smtp"] = "dry_run"
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: SecretStr | None = None
    email_from: str = ""

    # --- Agent behavior ---
    rag_top_k: int = 4
    agent_max_iterations: int = 8
    approval_required_email: bool = True

    # --- API / misc ---
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    log_level: str = "INFO"
    inbox_dir: Path = PROJECT_ROOT / "data" / "inbox"

    @property
    def psycopg_dsn(self) -> str:
        """Plain libpq DSN for psycopg3 / LangGraph PostgresSaver."""
        return self.database_url.replace("postgresql+psycopg://", "postgresql://", 1)

    @property
    def sender_address(self) -> str:
        return self.email_from or self.smtp_user


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
