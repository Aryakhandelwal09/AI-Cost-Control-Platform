"""Typed settings. Same code reads .env.local (dev) or Space secrets (prod).

Pick the env file with ENV_FILE (default .env.local). On Hugging Face Spaces the
values come from real environment variables (Space secrets), which always win.
"""
import os
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ALLOWED_PROVIDERS = {"groq", "gemini", "mock"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=os.getenv("ENV_FILE", ".env.local"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database: SQLite for dev, Supabase Postgres for prod
    database_url: str = "sqlite+aiosqlite:///./dev.db"

    # LLM switches
    mock_llm: bool = True  # True = zero network calls to providers, zero quota used
    provider_chain: str = "groq,gemini,mock"
    groq_api_key: str = ""
    gemini_api_key: str = ""

    # Timeouts and retries (seconds)
    provider_timeout_s: float = 15.0
    provider_tries: int = 2          # tries per provider before falling to the next
    default_max_tokens: int = 1024   # output limit when the caller sends none (bounds the cap reservation)
    db_write_timeout_s: float = 3.0
    db_read_timeout_s: float = 5.0

    auto_backfill_seconds: int = 60     # gateway retries the spillover file this often (0 = off)

    # Where things live
    gateway_base: str = "http://localhost:8000"
    spillover_path: str = "spillover/offline_log.jsonl"
    snapshot_path: str = "cache/last_snapshot.parquet"

    @field_validator("provider_chain")
    @classmethod
    def _check_chain(cls, v: str) -> str:
        names = [p.strip().lower() for p in v.split(",") if p.strip()]
        bad = [p for p in names if p not in ALLOWED_PROVIDERS]
        if bad or not names:
            raise ValueError(f"PROVIDER_CHAIN has unknown/empty providers: {bad or v!r}")
        return ",".join(names)  # fail at startup, not mid-demo

    @property
    def chain(self) -> list[str]:
        return self.provider_chain.split(",")


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
