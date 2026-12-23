import logging
import os
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr, field_validator

from app.system_context import DEFAULT_TIMEZONE
from app.threads.config import ThreadsSettings


class Settings(BaseModel):
    model_config = ConfigDict(validate_default=True, hide_input_in_errors=True)

    threads: ThreadsSettings | None = None
    system_timezone: ZoneInfo = Field(default=DEFAULT_TIMEZONE, validation_alias="WM_AI_TIMEZONE")
    ollama_base_url: HttpUrl = Field(
        default="http://127.0.0.1:11434", validation_alias="OLLAMA_BASE_URL"
    )
    ollama_model: str = Field(
        default="qwen3-vl:8b-instruct", validation_alias="OLLAMA_MODEL"
    )
    ollama_think: bool = Field(default=False, validation_alias="OLLAMA_THINK")
    ollama_connect_timeout: float = Field(
        default=5.0,
        gt=0,
        allow_inf_nan=False,
        validation_alias="OLLAMA_CONNECT_TIMEOUT_SECONDS",
    )
    ollama_metadata_timeout: float = Field(
        default=5.0,
        gt=0,
        allow_inf_nan=False,
        validation_alias="OLLAMA_METADATA_TIMEOUT_SECONDS",
    )
    ollama_chat_timeout: float = Field(
        default=180.0,
        gt=0,
        allow_inf_nan=False,
        validation_alias="OLLAMA_CHAT_TIMEOUT_SECONDS",
    )
    max_concurrent_chats: int = Field(
        default=1, gt=0, validation_alias="WM_AI_MAX_CONCURRENT_CHATS"
    )
    ollama_num_ctx: int = Field(
        default=4096, gt=0, validation_alias="OLLAMA_NUM_CTX"
    )
    chat_max_tokens: int = Field(default=2048, ge=64, le=8192, validation_alias="WM_AI_CHAT_MAX_TOKENS")
    chat_long_max_tokens: int = Field(default=3072, ge=64, le=8192, validation_alias="WM_AI_CHAT_LONG_MAX_TOKENS")
    chat_repeat_penalty: float = Field(default=1.12, ge=1, le=1.5, validation_alias="WM_AI_CHAT_REPEAT_PENALTY")
    chat_history_max_tokens: int = Field(default=1000, ge=0, le=4096, validation_alias="WM_AI_CHAT_HISTORY_MAX_TOKENS")
    chat_memory_enabled: bool = Field(default=False, validation_alias="WM_AI_CHAT_MEMORY_ENABLED")
    chat_memory_max_tokens: int = Field(default=420, ge=64, le=1024, validation_alias="WM_AI_CHAT_MEMORY_MAX_TOKENS")
    chat_memory_timeout: float = Field(default=1.5, gt=0, le=5, validation_alias="WM_AI_CHAT_MEMORY_TIMEOUT_SECONDS")
    searxng_base_url: HttpUrl | None = Field(default=None, validation_alias="SEARXNG_BASE_URL")
    searxng_language: str = Field(
        default="ko-KR", pattern=r"^[A-Za-z0-9-]{2,20}$", validation_alias="SEARXNG_LANGUAGE"
    )
    searxng_timeout: float = Field(
        default=20.0, gt=0, allow_inf_nan=False, validation_alias="SEARXNG_TIMEOUT"
    )
    searxng_max_results: int = Field(
        default=5, gt=0, validation_alias="SEARXNG_MAX_RESULTS"
    )
    web_search_enabled: bool = Field(default=True, validation_alias="WEB_SEARCH_ENABLED")
    construction_news_official_fallback: bool = Field(default=True, validation_alias="WM_AI_CONSTRUCTION_NEWS_OFFICIAL_FALLBACK")
    kma_service_key: SecretStr | None = Field(default=None, validation_alias="KMA_SERVICE_KEY")
    kakao_rest_api_key: SecretStr | None = Field(default=None, validation_alias="KAKAO_REST_API_KEY")
    provider_timeout: float = Field(default=5, gt=0, le=30, validation_alias="WM_AI_PROVIDER_TIMEOUT_SECONDS")
    nearby_radius_m: int = Field(default=3000, ge=1, le=20000, validation_alias="WM_AI_NEARBY_RADIUS_M")
    image_search_enabled: bool = Field(default=True, validation_alias="IMAGE_SEARCH_ENABLED")
    image_search_max_results: int = Field(default=5, ge=1, le=10, validation_alias="IMAGE_SEARCH_MAX_RESULTS")
    image_search_max_total: int = Field(default=10, ge=1, le=10, validation_alias="IMAGE_SEARCH_MAX_TOTAL")
    image_search_max_queries: int = Field(default=3, ge=1, le=3, validation_alias="IMAGE_SEARCH_MAX_QUERIES")
    image_search_timeout: float = Field(
        default=15.0, gt=0, allow_inf_nan=False, validation_alias="IMAGE_SEARCH_TIMEOUT"
    )
    product_search_enabled: bool = Field(default=True, validation_alias="PRODUCT_SEARCH_ENABLED")
    product_search_max_results: int = Field(default=5, ge=1, le=10, validation_alias="PRODUCT_SEARCH_MAX_RESULTS")
    product_search_max_queries: int = Field(default=3, ge=1, le=3, validation_alias="PRODUCT_SEARCH_MAX_QUERIES")
    product_search_max_total: int = Field(default=10, ge=1, le=10, validation_alias="PRODUCT_SEARCH_MAX_TOTAL")
    product_search_timeout: float = Field(default=15, gt=0, allow_inf_nan=False, validation_alias="PRODUCT_SEARCH_TIMEOUT")
    product_page_metadata_enabled: bool = Field(default=True, validation_alias="PRODUCT_PAGE_METADATA_ENABLED")
    product_image_search_enabled: bool = Field(default=True, validation_alias="PRODUCT_IMAGE_SEARCH_ENABLED")
    product_image_max_queries: int = Field(default=5, ge=1, le=5, validation_alias="PRODUCT_IMAGE_MAX_QUERIES")
    supabase_enabled: bool = Field(default=False, validation_alias="SUPABASE_ENABLED")
    supabase_url: HttpUrl | None = Field(default=None, validation_alias="SUPABASE_URL")
    supabase_publishable_key: SecretStr | None = Field(default=None, validation_alias="SUPABASE_PUBLISHABLE_KEY")
    supabase_anon_key: SecretStr | None = Field(default=None, validation_alias="SUPABASE_ANON_KEY")
    supabase_timeout: float = Field(default=10, gt=0, allow_inf_nan=False, validation_alias="SUPABASE_TIMEOUT")
    as_backend_secret: SecretStr | None = Field(default=None, validation_alias="AI_BACKEND_SECRET")
    as_callback_url: HttpUrl | None = Field(default=None, validation_alias="AS_AI_CALLBACK_URL")
    as_callback_secret: SecretStr | None = Field(default=None, validation_alias="AS_AI_CALLBACK_SECRET")
    as_pending_jobs: int = Field(default=2, ge=1, le=8, validation_alias="AS_AI_MAX_PENDING_JOBS")
    as_reviewed_guides_file: Path | None = Field(default=None, validation_alias="AS_REVIEWED_GUIDES_FILE")
    as_image_trusted_domains: frozenset[str] = Field(default_factory=frozenset, validation_alias="AS_IMAGE_TRUSTED_DOMAINS")
    web_test_enabled: bool = Field(default=False, validation_alias="WM_AI_WEB_TEST_ENABLED")
    web_test_user_ids: frozenset[UUID] = Field(default_factory=frozenset, validation_alias="WM_AI_WEB_TEST_USER_IDS")
    web_allow_all_users: bool = Field(default=False, validation_alias="WM_AI_WEB_ALLOW_ALL_USERS")
    web_max_concurrent_requests_per_user: int = Field(
        default=2, ge=1, validation_alias="WM_AI_WEB_MAX_CONCURRENT_REQUESTS_PER_USER",
    )
    web_rate_limit_requests: int = Field(default=30, ge=1, validation_alias="WM_AI_WEB_RATE_LIMIT_REQUESTS")
    web_rate_limit_window_seconds: int = Field(default=60, ge=1, validation_alias="WM_AI_WEB_RATE_LIMIT_WINDOW_SECONDS")

    @field_validator(
        "supabase_url", "supabase_publishable_key", "supabase_anon_key", "as_backend_secret",
        "as_callback_url", "as_callback_secret", "as_reviewed_guides_file", "kma_service_key", "kakao_rest_api_key",
        mode="before",
    )
    @classmethod
    def blank_optional_setting(cls, value: object) -> object:
        return (value.strip() or None) if isinstance(value, str) else value

    @field_validator("web_test_user_ids", "as_image_trusted_domains", mode="before")
    @classmethod
    def parse_comma_separated_values(cls, value: object) -> object:
        return [item.strip() for item in value.split(",") if item.strip()] if isinstance(value, str) else value

    @field_validator("as_image_trusted_domains")
    @classmethod
    def validate_image_domains(cls, domains: frozenset[str]) -> frozenset[str]:
        if any(not domain or "." not in domain or not all(char.isascii() and (char.isalnum() or char in ".-")
                                                         for char in domain) for domain in domains):
            raise ValueError("AS_IMAGE_TRUSTED_DOMAINS must contain hostnames")
        return frozenset(domain.lower().rstrip(".") for domain in domains)

    @field_validator("ollama_model")
    @classmethod
    def validate_model_name(cls, name: str) -> str:
        name = name.strip()
        if not name:
            raise ValueError("OLLAMA_MODEL must contain a model name")
        return name

    @field_validator("searxng_base_url")
    @classmethod
    def validate_search_base_url(cls, url: HttpUrl | None) -> HttpUrl | None:
        if url and any(part is not None for part in (url.username, url.password, url.query, url.fragment)):
            raise ValueError("SEARXNG_BASE_URL must be a base URL without credentials, query or fragment")
        return url


def load_settings() -> Settings:
    env_file = Path(__file__).resolve().parents[1] / ".env"
    values = {
        key: value for key, value in dotenv_values(env_file).items() if value is not None
    }
    values.update(os.environ)
    values.pop("threads", None)
    if values.get("WM_AI_THREADS_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}:
        try:
            values["threads"] = ThreadsSettings.model_validate(values)
        except ValueError:
            logging.getLogger("app.operations").error("threads_disabled reason=invalid_configuration")
    return Settings.model_validate(values)
