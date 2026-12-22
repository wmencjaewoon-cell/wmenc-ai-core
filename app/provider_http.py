import asyncio
import logging

import httpx

from app.errors import ApiError


def without_private_urls(record: logging.LogRecord) -> bool:
    if not isinstance(record.args, tuple):
        return True
    return not any(
        isinstance(value, httpx.URL) and (
            value.host in {"dapi.kakao.com", "apis.data.go.kr", "graph.threads.com", "graph.threads.net"} or value.path == "/rest/v1/user_homes"
        ) for value in record.args
    )


async def provider_response(
    http: httpx.AsyncClient, path: str, params: dict[str, str | int], timeout: float, provider: str,
) -> httpx.Response:
    try:
        async with asyncio.timeout(timeout):
            return await http.get(path, params=params)
    except (TimeoutError, httpx.TimeoutException):
        raise ApiError(504, f"{provider}_timeout", "외부 데이터 응답 대기 시간이 초과됐습니다.") from None
    except httpx.RequestError:
        raise ApiError(503, f"{provider}_unavailable", "외부 데이터 서버에 연결할 수 없습니다.") from None


def check_provider_status(response: httpx.Response, provider: str) -> None:
    if response.status_code in {401, 403}:
        raise ApiError(503, f"{provider}_credentials", "외부 데이터 서비스 인증 설정을 확인해 주세요.")
    if response.status_code == 429:
        raise ApiError(503, f"{provider}_quota", "외부 데이터 서비스의 사용 한도에 도달했습니다.")
    if not response.is_success:
        raise ApiError(502, f"{provider}_error", "외부 데이터 서버에서 오류가 발생했습니다.")


async def provider_json(
    http: httpx.AsyncClient, path: str, params: dict[str, str | int], timeout: float, provider: str,
) -> dict:
    response = await provider_response(http, path, params, timeout, provider)
    check_provider_status(response, provider)
    try:
        data = response.json()
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise ApiError(502, f"{provider}_invalid_response", "외부 데이터의 응답 형식을 확인할 수 없습니다.")
    return data
