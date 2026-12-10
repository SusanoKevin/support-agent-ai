"""Typed settings loaded from environment. Fails fast on invalid values."""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", frozen=True)

    gemini_api_key: str = ""
    # Flash-Lite labels and answers; 3.8 Flash backs both up when Lite is busy (log P3, P11).
    gemini_classify_model: str = "gemini-3.5-flash-lite"
    gemini_answer_model: str = "gemini-3.5-flash-lite"
    gemini_fallback_model: str = "gemini-3.8-flash"
    llm_timeout_s: float = Field(default=20.0, gt=0, le=120)
    # Empty = the model's default. "low" trades reasoning depth for speed (log P10); "minimal" 400s on 3.8 Flash.
    gemini_answer_thinking_level: Literal["", "low", "medium", "high"] = ""
    # Probed 2026-11-20: gemini-3.8-live and gemini-2.5-flash-native-audio-preview-12-2025 both work for this key.
    gemini_live_model: str = "gemini-3.8-live"
    voice_token_ttl_min: int = Field(default=30, ge=1, le=120)  # how long one voice session may last
    voice_new_session_window_s: int = Field(default=60, ge=10, le=600)  # the browser must connect within this
    gemini_embed_model: str = "gemini-embedding-001"
    embed_dim: int = Field(default=768, ge=64, le=3072)  # must match vector(768) in db/schema.sql

    database_url: str = ""

    # Calibrated 2026-11-18 on gemini-embedding-001 @768: in-scope 0.66-0.77, out-of-scope 0.51-0.59.
    rag_min_similarity: float = Field(default=0.62, ge=0.0, le=1.0)
    rag_min_chunks: int = Field(default=1, ge=1)
    agent_max_steps: int = Field(default=6, ge=1, le=20)
    simulate_tool_failure_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    # Log P1 and P16. In memory, one backend instance (app/ratelimit.py).
    rate_limit_per_minute: int = Field(default=20, ge=1)      # chat turns per session
    rate_limit_ip_per_minute: int = Field(default=60, ge=1)   # chat turns per client IP, any session
    voice_tokens_per_hour: int = Field(default=10, ge=1)      # Live sessions per client IP
    # Header that carries the real client IP. Empty = the socket address. Only set it behind a proxy
    # that overwrites the header (Render: "true-client-ip", set by Cloudflare); clients can forge it otherwise.
    client_ip_header: str = ""
    frontend_origin: str = "http://localhost:3000"
    # Shared secret for /api/agent/*, the handoff API a helpdesk, CRM or ITSM tool calls. Empty = API off.
    handoff_api_token: str = ""
    # Public demo only: the browser's support-team panel calls /api/agent/* without the token. Each call is still
    # scoped to the caller's own workspace (its own mock company), so a visitor can only act on their own data.
    handoff_demo_open: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
