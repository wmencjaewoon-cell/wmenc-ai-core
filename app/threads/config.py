import os
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class ThreadsSettings(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True, populate_by_name=True)
    worker: bool = Field(False, alias="WM_AI_THREADS_WORKER_ENABLED")
    publish: bool = Field(False, alias="WM_AI_THREADS_PUBLISH_ENABLED")
    auto_publish: bool = Field(False, alias="WM_AI_THREADS_AUTO_PUBLISH_ENABLED")
    dsn: SecretStr = Field(alias="WM_AI_THREADS_DATABASE_URL")
    ssl_ca_file: Path | None = Field(None, alias="WM_AI_THREADS_SSL_CA_FILE")
    account: str = Field(alias="THREADS_EXPECTED_USER_ID", pattern=r"^[0-9]{1,50}$")
    token_file: Path | None = Field(None, alias="THREADS_TOKEN_FILE")
    app_id: str = Field("", alias="THREADS_APP_ID")
    secret: SecretStr = Field(SecretStr(""), alias="THREADS_APP_SECRET")
    redirect: str = Field("", alias="THREADS_REDIRECT_URI")
    version: str = Field("v1.0", alias="THREADS_API_VERSION", pattern=r"^v[0-9]+\.[0-9]+$")
    timeout: int = Field(20, alias="THREADS_API_TIMEOUT_SECONDS", ge=2, le=60)
    idle: int = Field(30, alias="WM_AI_THREADS_IDLE_SECONDS", ge=0, le=3600)
    predict: int = Field(768, alias="WM_AI_THREADS_NUM_PREDICT", ge=128, le=2048)
    temperature: float = Field(0.3, alias="WM_AI_THREADS_TEMPERATURE", ge=0, le=1)
    refresh_days: int = Field(10, alias="WM_AI_THREADS_TOKEN_REFRESH_DAYS", ge=1, le=30)
    max_pending: int = Field(20, alias="WM_AI_THREADS_MAX_PENDING_JOBS", ge=1, le=100)

    @field_validator("ssl_ca_file", mode="before")
    @classmethod
    def optional_ca_file(cls, value):
        return (value.strip() or None) if isinstance(value, str) else value

    @field_validator("token_file", mode="before")
    @classmethod
    def default_path(cls, value):
        if value:
            if not Path(value).is_absolute():
                raise ValueError("Absolute token path required")
            return value
        return None

    @property
    def path(self) -> Path:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return self.token_file or base / "WMENC" / "threads_token.json"

    @property
    def oauth_enabled(self) -> bool:
        url = urlsplit(self.redirect)
        return bool(
            self.app_id.isdigit()
            and self.secret.get_secret_value()
            and url.scheme == "https"
            and url.hostname
            and not (url.username or url.password or url.query or url.fragment)
            and url.path == "/api/v1/web/threads/oauth/callback"
        )
