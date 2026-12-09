import os
from pathlib import Path

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr, field_validator


class Settings(BaseModel):
    model_config = ConfigDict(validate_default=True, hide_input_in_errors=True)

    ollama_base_url: HttpUrl = Field(
        default="http://127.0.0.1:11434", validation_alias="OLLAMA_BASE_URL"
    )
    ollama_model: str = Field(
        default="qwen3-vl:8b-instruct", validation_alias="OLLAMA_MODEL"
    )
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
    supabase_enabled: bool = Field(default=False, validation_alias="SUPABASE_ENABLED")
    supabase_url: HttpUrl | None = Field(default=None, validation_alias="SUPABASE_URL")
    supabase_publishable_key: SecretStr | None = Field(default=None, validation_alias="SUPABASE_PUBLISHABLE_KEY")
    supabase_anon_key: SecretStr | None = Field(default=None, validation_alias="SUPABASE_ANON_KEY")
    supabase_timeout: float = Field(default=10, gt=0, allow_inf_nan=False, validation_alias="SUPABASE_TIMEOUT")
    as_backend_secret: SecretStr | None = Field(default=None, validation_alias="AI_BACKEND_SECRET")
    as_callback_url: HttpUrl | None = Field(default=None, validation_alias="AS_AI_CALLBACK_URL")
    as_callback_secret: SecretStr | None = Field(default=None, validation_alias="AS_AI_CALLBACK_SECRET")
    as_pending_jobs: int = Field(default=2, ge=1, le=8, validation_alias="AS_AI_MAX_PENDING_JOBS")

    @field_validator(
        "supabase_url", "supabase_publishable_key", "supabase_anon_key", "as_backend_secret",
        "as_callback_url", "as_callback_secret", mode="before",
    )
    @classmethod
    def blank_optional_setting(cls, value: object) -> object:
        return (value.strip() or None) if isinstance(value, str) else value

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
    return Settings.model_validate(values)
