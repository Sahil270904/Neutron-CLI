"""Central configuration loaded from environment / .env (pydantic-settings)."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# NEUTRON_PROJECT_ROOT lets a packaged desktop build point at the real project
# folder (where .env, data/, logs/ live) instead of the bundled temp directory.
PROJECT_ROOT = Path(os.environ.get("NEUTRON_PROJECT_ROOT") or Path(__file__).resolve().parents[1])


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings,
        env_settings,
        dotenv_settings,
        file_secret_settings,
    ):
        # Neutron's own .env is authoritative. Ambient shell variables (for
        # example ANTHROPIC_BASE_URL injected by other CLIs/sessions) must not
        # silently redirect Neutron's LLM traffic to a different endpoint.
        return (init_settings, dotenv_settings, env_settings, file_secret_settings)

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
    # Only the most recent messages within these budgets are sent to the model
    # each turn (the full thread stays in the checkpoint). Long, stale histories
    # make the model ignore newly added tools and repeat old refusals.
    agent_history_max_messages: int = 16
    agent_history_max_chars: int = 24_000
    approval_required_email: bool = True
    approval_required_code_exec: bool = True
    approval_required_browser_actions: bool = True

    # --- Feature flags (web browsing / browser control / code execution) ---
    enable_web_browsing: bool = True
    enable_browser_control: bool = True
    enable_code_execution: bool = True
    enable_system_tools: bool = True
    enable_shell_tools: bool = True

    # --- Guardrail middleware / audit (new system, shell & browser tools) ---
    neutron_audit_log_path: Path = Path("logs/neutron_audit.jsonl")
    # Hard-blocked shell commands (format, diskpart, registry writes) are refused
    # unless this is explicitly enabled in .env (they then require typing YES).
    neutron_allow_hard_blocked_commands: bool = False
    # Playwright uses its own dedicated Chromium profile, never the user's Brave profile.
    neutron_browser_profile_dir: Path = Path(".neutron/browser_profile")
    # Headed by default so the user can watch browser automation happen.
    neutron_browser_headless: bool = False

    # --- Web browsing (web_fetch) ---
    web_fetch_timeout_sec: int = 15
    web_fetch_max_chars: int = 15000
    web_fetch_max_bytes: int = 5_242_880
    allow_local_network_fetch: bool = False

    # --- Browser control (Playwright) ---
    browser_headless: bool = True
    browser_idle_ttl_sec: int = 600
    browser_action_timeout_ms: int = 10000
    browser_nav_timeout_ms: int = 30000

    # --- Code execution (run_code) ---
    # "docker" = isolated ephemeral container (preferred); "local" = temp-dir
    # subprocess fallback (trusted dev machines only; still approval-gated).
    code_exec_backend: Literal["docker", "local"] = "docker"
    code_exec_default_timeout_sec: int = 30
    code_exec_max_timeout_sec: int = 60
    code_exec_max_output_chars: int = 10000
    code_exec_allow_network: bool = False

    # --- API / misc ---
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    log_level: str = "INFO"
    inbox_dir: Path = PROJECT_ROOT / "data" / "inbox"
    # Saved desktop conversations (shared by the desktop bridge and recall tools).
    neutron_desktop_chats_file: Path = Path(".neutron/desktop_chats.json")

    @property
    def psycopg_dsn(self) -> str:
        """Plain libpq DSN for psycopg3 / LangGraph PostgresSaver."""
        return self.database_url.replace("postgresql+psycopg://", "postgresql://", 1)

    @property
    def sender_address(self) -> str:
        return self.email_from or self.smtp_user

    @property
    def audit_log_file(self) -> Path:
        path = Path(self.neutron_audit_log_path).expanduser()
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def browser_profile_path(self) -> Path:
        path = Path(self.neutron_browser_profile_dir).expanduser()
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def desktop_chats_path(self) -> Path:
        path = Path(self.neutron_desktop_chats_file).expanduser()
        return path if path.is_absolute() else PROJECT_ROOT / path


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
