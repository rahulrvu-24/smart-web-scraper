from functools import lru_cache

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_JWT_SECRET = "dev-only-insecure-secret-change-me-in-production"


class Settings(BaseSettings):
    """App settings, read from environment variables (and backend/.env in local dev)."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    environment: str = "development"
    database_url: str = "postgresql+psycopg://scraper:scraper@localhost:5432/smart_web_scraper"
    cors_origins: str = "http://localhost:3000"

    # Auth
    jwt_secret_key: str = DEV_JWT_SECRET
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60

    # LLM extraction (Groq, OpenAI-compatible API)
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str = "openai/gpt-oss-120b"
    groq_fallback_model: str = "openai/gpt-oss-20b"  # Llama models left Groq's free tier in Aug 2026
    llm_timeout_seconds: float = 60.0
    # Groq's free tier allows 8,000 tokens per minute per model, counting the prompt and the answer.
    # Each request is sized to stay under this; raise it on a paid tier.
    llm_request_token_budget: int = 7_000
    max_page_chars: int = 24_000
    # "Extract everything" answers are long; a smaller page keeps a request under Groq's per-minute token limit.
    auto_max_page_chars: int = 16_000
    # Price comparison. Without a SerpApi key, Google Shopping is skipped and only shops
    # we can read directly are searched. Get a free key at https://serpapi.com
    serpapi_api_key: str = ""
    serpapi_base_url: str = "https://serpapi.com"
    compare_cache_seconds: int = 6 * 3600
    compare_max_page_chars: int = 12_000
    compare_token_budget: int = 4_000

    # Scraping
    # Chromium on a small server (Render free: shared CPU, 512 MB) needs longer than plain HTTP.
    browser_timeout_seconds: float = 45.0
    fetch_timeout_seconds: float = 15.0
    max_page_bytes: int = 5_000_000
    playwright_enabled: bool = True
    browser_executable_path: str | None = None  # only needed if Chromium isn't where Playwright expects
    max_scrolls: int = 8  # "Render JavaScript" jobs scroll this many times at most to load more items
    min_text_chars_before_render: int = 400

    # Background worker and limits
    worker_enabled: bool = True
    worker_poll_seconds: float = 2.0
    job_max_attempts: int = 3
    job_stale_after_seconds: int = 300
    jobs_per_hour: int = 30
    max_active_jobs_per_user: int = 5

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]

    @field_validator("database_url")
    @classmethod
    def _use_psycopg_driver(cls, url: str) -> str:
        # Hosts like Neon and Render hand out "postgres://" or "postgresql://" URLs;
        # SQLAlchemy needs to be told to use the psycopg 3 driver.
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix):]
        return url

    @model_validator(mode="after")
    def _require_real_secret_in_production(self) -> "Settings":
        if self.environment == "production" and self.jwt_secret_key == DEV_JWT_SECRET:
            raise ValueError("Set JWT_SECRET_KEY to a long random value in production.")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()