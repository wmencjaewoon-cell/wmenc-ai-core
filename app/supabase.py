import asyncio
import base64
import binascii
import json
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from time import time
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import SecretStr

from app.config import Settings
from app.errors import ApiError

_JWT = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_PUBLISHABLE = re.compile(r"sb_publishable_[A-Za-z0-9_-]+")
UserTable = Literal["profiles", "user_regions", "user_region_settings", "user_homes"]


def _jwt_claims(token: str) -> dict:
    """Read unsigned hints only. The project's Auth API is the authentication authority."""
    if not 0 < len(token) <= 16_384 or not _JWT.fullmatch(token):
        return {}
    payload = token.split(".")[1]
    try:
        value = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, UnicodeError, binascii.Error, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def auth_required() -> ApiError:
    return ApiError(401, "auth_required", "로그인한 사용자의 Supabase 액세스 토큰이 필요합니다.")


def invalid_token() -> ApiError:
    return ApiError(401, "invalid_access_token", "Supabase 액세스 토큰을 확인할 수 없습니다.")


def _expired_token() -> ApiError:
    return ApiError(401, "expired_access_token", "Supabase 액세스 토큰이 만료됐습니다.")


def _uuid(value: object) -> UUID | None:
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            pass
    return None


def _configured_origin(settings: Settings) -> str | None:
    if settings.supabase_url is None:
        return None
    url = urlsplit(str(settings.supabase_url))
    if url.path not in {"", "/"} or url.query or url.fragment or url.username is not None:
        return None
    if url.scheme == "https" or (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}):
        return str(settings.supabase_url).rstrip("/")
    return None


def _public_key(settings: Settings) -> SecretStr | None:
    if key := settings.supabase_publishable_key:
        return key if _PUBLISHABLE.fullmatch(key.get_secret_value()) else None
    if key := settings.supabase_anon_key:
        claims = _jwt_claims(key.get_secret_value())
        if claims.get("iss") == "supabase" and claims.get("role") == "anon" and "sub" not in claims:
            return key
    return None


def _claims_for_project(token: str, issuer: str) -> tuple[UUID, int]:
    claims = _jwt_claims(token)
    subject = _uuid(claims.get("sub"))
    expiration = claims.get("exp")
    audience = claims.get("aud")
    authenticated_audience = audience == "authenticated" or (
        isinstance(audience, list) and "authenticated" in audience
    )
    if (subject is None or type(expiration) is not int or not isinstance(claims.get("iss"), str)
            or claims.get("role") != "authenticated" or not authenticated_audience):
        raise invalid_token()
    if claims["iss"] != issuer:
        raise ApiError(401, "token_project_mismatch", "토큰에 표시된 발급자가 설정된 Supabase 프로젝트와 다릅니다.")
    if expiration <= time():
        raise _expired_token()
    return subject, expiration


async def _read_json(
    http: httpx.AsyncClient, path: str, timeout: float, *, params: Mapping[str, str] | None = None,
    authentication: bool = False, expires_at: int, body: dict[str, object] | None = None,
) -> object:
    try:
        async with asyncio.timeout(timeout):
            if body is None:
                response = await http.get(path, params=params)
            else:
                response = await http.post(path, json=body)
    except (TimeoutError, httpx.TimeoutException):
        raise ApiError(504, "supabase_timeout", "Supabase 응답 대기 시간이 초과됐습니다.") from None
    except httpx.RequestError:
        raise ApiError(503, "supabase_unavailable", "Supabase 서버에 연결할 수 없습니다.") from None

    if response.status_code == 429 or response.status_code >= 500:
        raise ApiError(503, "supabase_unavailable", "Supabase 요청을 일시적으로 처리할 수 없습니다.")
    if response.status_code in {401, 403} or (authentication and response.status_code in {400, 422}):
        if expires_at <= time():
            raise _expired_token()
        if authentication:
            raise invalid_token()
        raise ApiError(403, "supabase_read_forbidden", "이 사용자 정보에 접근할 수 없습니다.")
    if path == "functions/v1/nearby-as-places" and response.status_code in {400, 404, 422}:
        raise ApiError(response.status_code, "nearby_analysis_or_home_unavailable",
                       "완료된 본인 분석과 해당 분석에 연결된 집 위치를 확인해 주세요.")
    if response.status_code == 404 and path in {"rest/v1/rpc/wm_ai_memory_context_v2", "rest/v1/rpc/wm_ai_memory_context"}:
        raise ApiError(404, "memory_rpc_missing", "대화 기억 조회 함수를 찾을 수 없습니다.")
    if not response.is_success:
        raise ApiError(502, "supabase_read_failed", "Supabase 조회를 완료하지 못했습니다.")
    try:
        return response.json()
    except (ValueError, RecursionError):
        raise ApiError(502, "supabase_invalid_response", "Supabase 응답 형식을 확인할 수 없습니다.") from None


class SupabaseSession:
    def __init__(self, http: httpx.AsyncClient, user_id: UUID, timeout: float, expires_at: int) -> None:
        self._http = http
        self._user_id = user_id
        self._timeout = timeout
        self._expires_at = expires_at

    @property
    def user_id(self) -> UUID:
        return self._user_id

    async def select(self, table: UserTable, params: Mapping[str, str]) -> object:
        return await _read_json(self._http, f"rest/v1/{table}", self._timeout, params=params, expires_at=self._expires_at)

    async def nearby_as_places(self, analysis_id: UUID, home_id: UUID) -> object:
        return await _read_json(self._http, "functions/v1/nearby-as-places", self._timeout, expires_at=self._expires_at,
                                body={"analysis_id": str(analysis_id), "home_id": str(home_id)})

    async def chat_memory(self, conversation_id: UUID, *, include_current: bool, terms: list[str], timeout: float,
                          with_counts: bool = False) -> object:
        path = "rest/v1/rpc/wm_ai_memory_context_v2" if with_counts else "rest/v1/rpc/wm_ai_memory_context"
        return await _read_json(self._http, path, min(timeout, self._timeout),
                                expires_at=self._expires_at, body={
                                    "p_conversation_id": str(conversation_id), "p_include_current": include_current,
                                    "p_terms": terms,
                                })


class SupabaseClient:
    def __init__(self, settings: Settings) -> None:
        self._enabled = settings.supabase_enabled
        self._origin = _configured_origin(settings)
        self._key = _public_key(settings)
        self._timeout = settings.supabase_timeout

    @asynccontextmanager
    async def session(self, token: SecretStr) -> AsyncIterator[SupabaseSession]:
        if not self._enabled:
            raise ApiError(503, "supabase_disabled", "Supabase 사용자 조회가 비활성화되어 있습니다.")
        if self._origin is None or self._key is None:
            raise ApiError(503, "supabase_unconfigured", "Supabase 프로젝트 주소와 공개 키 설정을 확인해 주세요.")

        access_token = token.get_secret_value()
        subject, expiration = _claims_for_project(access_token, self._origin + "/auth/v1")
        # Each inbound request gets its own client and cookies, with the same user token for every read.
        async with httpx.AsyncClient(
            base_url=self._origin, headers={"apikey": self._key.get_secret_value(), "Authorization": f"Bearer {access_token}"},
            timeout=self._timeout, trust_env=False, follow_redirects=False,
        ) as http:
            data = await _read_json(http, "auth/v1/user", self._timeout, authentication=True, expires_at=expiration)
            if not isinstance(data, dict) or _uuid(data.get("id")) != subject:
                raise invalid_token()
            if data.get("is_anonymous") is True:
                raise ApiError(403, "auth_user_not_allowed", "로그인한 앱 계정으로 요청해 주세요.")
            if expiration <= time():
                raise _expired_token()
            yield SupabaseSession(http, subject, self._timeout, expiration)
