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
    # Set to turn on the NVIDIA NIM backup (log D66); empty = Gemini alone. Bolt passed 41/43 in the P27 trial.
    nvidia_api_key: str = ""
    # Let the model reword safe fixed replies (identity asks, small talk) to fit the conversation; a gate falls
    # back to the fixed text (log D67).
    reword_fixed_replies: bool = True
    # Ultra labelled 15/16 in the D86 scoring (bolt 8/16). Checker: Super VL caught 20/21 bad drafts with 0/16 false
    # alarms and 4/4 condescending, twice (log D92); bolt, the first checker, is degraded at NVIDIA.
    nim_model: str = "nvidia/nemotron-3-ultra-550b-a55b"
    nim_checker_model: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"  # empty = no second-model review (log D86)
    # Upset customers only: the checker's tone verdict is awaited this long before the checked answer goes out
    # anyway (log D89, P36).
    tone_review_timeout_s: float = Field(default=4.0, gt=0, le=30)
    backup_cooldown_s: float = Field(default=60.0, ge=0, le=3600)  # how long a failed provider is skipped
    # Probed 2026-11-20: gemini-3.8-live and gemini-2.5-flash-native-audio-preview-12-2025 both work for this key.
    gemini_live_model: str = "gemini-3.8-live"
    voice_token_ttl_min: int = Field(default=30, ge=1, le=120)  # how long one voice session may last
    voice_new_session_window_s: int = Field(default=60, ge=10, le=600)  # the browser must connect within this
    gemini_embed_model: str = "gemini-embedding-001"
    embed_dim: int = Field(default=768, ge=64, le=3072)  # must match vector(768) in db/schema.sql

    database_url: str = ""  # the restricted support_app login (log D99)
    # Owner login for scripts/ingest.py only; never set it on the server. Empty = ingest uses database_url.
    database_admin_url: str = ""

    # Calibrated 2026-11-18 on gemini-embedding-001 @768: in-scope 0.66-0.77, out-of-scope 0.51-0.59.
    rag_min_similarity: float = Field(default=0.62, ge=0.0, le=1.0)
    rag_min_chunks: int = Field(default=1, ge=1)
    agent_max_steps: int = Field(default=6, ge=1, le=20)
    simulate_tool_failure_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    # Log P1 and P16. In memory, one backend instance (app/ratelimit.py).
    rate_limit_per_minute: int = Field(default=20, ge=1)      # chat turns per session
    rate_limit_ip_per_minute: int = Field(default=60, ge=1)   # chat turns per client IP, any session
    voice_tokens_per_hour: int = Field(default=10, ge=1)      # Live sessions per client IP
    # Caps for all visitors together, so a crowd cannot use up the free model quota (log D95).
    global_turns_per_day: int = Field(default=500, ge=1)
    global_voice_tokens_per_day: int = Field(default=100, ge=1)
    # Header that carries the real client IP. Empty = the socket address. Only set it behind a proxy
    # that overwrites the header (Render: "true-client-ip", set by Cloudflare); clients can forge it otherwise.
    client_ip_header: str = ""
    frontend_origin: str = "http://localhost:3000"
    api_docs: bool = True  # /docs, /redoc and /openapi.json; kept on for the portfolio, off in production (log D104)
    # Shared secret for /api/agent/*, the handoff API a helpdesk, CRM or ITSM tool calls. Empty = API off.
    handoff_api_token: str = ""
    # Public demo only: the browser's support-team panel calls /api/agent/* without the token. Each call is still
    # scoped to the caller's own workspace (its own mock company), so a visitor can only act on their own data.
    handoff_demo_open: bool = False
    # Optional: a URL that receives a JSON alert when a customer keeps waiting on a ticket (log D77). Empty = off.
    handoff_webhook_url: str = ""
    # Signs each alert (HMAC-SHA256, X-Signature header). Required: without it the webhook stays off (log D78).
    handoff_webhook_secret: str = ""

    @property
    def schema_database_url(self) -> str:
        return self.database_admin_url or self.database_url


@lru_cache
def get_settings() -> Settings:
    return Settings()
