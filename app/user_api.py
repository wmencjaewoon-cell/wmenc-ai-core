from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, Security
from fastapi.security import HTTPBearer
from pydantic import SecretStr

from app.errors import ApiError
from app.schemas import ErrorResponse
from app.supabase import SupabaseSession, auth_required, invalid_token
from app.user_context import UserContextService
from app.user_schema import UserContextResponse

router = APIRouter()
AUTH_RESPONSES = {
    401: {"model": ErrorResponse, "description": "로그인 필요, 유효하지 않거나 만료된 토큰 또는 발급 프로젝트 불일치"},
    403: {"model": ErrorResponse, "description": "현재 사용자나 요청 범위에 접근할 권한 없음"},
    502: {"model": ErrorResponse, "description": "Supabase 조회 또는 응답 오류"},
    503: {"model": ErrorResponse, "description": "Supabase 설정 누락 또는 연결 불가"},
    504: {"model": ErrorResponse, "description": "Supabase 응답 제한 시간 초과"},
}


class _Bearer(HTTPBearer):
    async def __call__(self, request: Request) -> SecretStr | None:
        headers = request.headers.getlist("authorization")
        if not headers:
            return None
        if len(headers) != 1:
            raise invalid_token()
        fields = headers[0].split()
        if len(fields) != 2 or fields[0].casefold() != "bearer":
            raise invalid_token()
        return SecretStr(fields[1])


_bearer = _Bearer(scheme_name="SupabaseBearer", bearerFormat="JWT", auto_error=False)


async def optional_session(
    request: Request, token: Annotated[SecretStr | None, Security(_bearer)],
) -> AsyncIterator[SupabaseSession | None]:
    if token is None:
        yield None
        return
    async with request.app.state.supabase.session(token) as session:
        yield session


OptionalUserSession = Annotated[SupabaseSession | None, Depends(optional_session)]


def require_session(session: OptionalUserSession) -> SupabaseSession:
    if session is None:
        raise auth_required()
    return session


@router.get(
    "/api/v1/user/context", summary="현재 로그인한 사용자의 컨텍스트 조회",
    description="Supabase Bearer 인증으로 확인한 본인의 마켓 프로필, 대표동네 및 반경을 조회합니다.",
    responses={400: {"model": ErrorResponse, "description": "지원하지 않는 사용자 또는 역할 파라미터"}, **AUTH_RESPONSES},
)
async def user_context(
    request: Request, response: Response, session: Annotated[SupabaseSession, Depends(require_session)],
) -> UserContextResponse:
    if request.query_params:
        raise ApiError(400, "unexpected_context_parameters", "사용자 ID·역할 등 조회 파라미터는 받을 수 없습니다.")
    response.headers.update({"Cache-Control": "no-store", "Vary": "Authorization"})
    return await UserContextService(session).context()
