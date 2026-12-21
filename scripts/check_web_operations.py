"""Check published WM AI Web HTTPS routes, optionally with an approved login session."""

import argparse
import getpass
import json
import logging
import sys
from functools import partial
from time import monotonic

import httpx
from pydantic import SecretStr

from app.supabase import _jwt_claims, _uuid
from scripts.check_deployment import BLOCKED_STATUSES, Checks, _check_http, _https_origin, _json_object
from scripts.verify_supabase_accounts import hidden

CONTEXT = "/api/v1/web/user/context"
CHAT = "/api/v1/web/chat"
_INTERNAL_ROUTES = (
    ("GET", "/docs"), ("GET", "/openapi.json"), ("GET", "/health"), ("GET", "/api/v1/models"),
    ("GET", "/api/v1/user/context"), ("POST", "/api/v1/chat"), ("POST", "/analyze-supabase/start"),
)
_check_web_http = partial(_check_http, report_elapsed=True)


def _public_stop(response: httpx.Response, *, shell: bytes | None, method: str) -> bool:
    # A static origin can reply to an unknown GET route with the SPA shell.
    return response.status_code in BLOCKED_STATUSES | {405} or (
        method == "GET" and response.status_code == 200 and _content_type(response) == "text/html"
        and response.content == shell
    )


def _content_type(response: httpx.Response) -> str:
    return response.headers.get("content-type", "").partition(";")[0].strip().lower()


def _private(response: httpx.Response) -> bool:
    cache = {value.strip().lower() for value in response.headers.get("cache-control", "").split(",")}
    vary = {value.strip().lower() for value in response.headers.get("vary", "").split(",")}
    return "no-store" in cache and "authorization" in vary


def _auth_denied(response: httpx.Response, code: str) -> bool:
    error = _json_object(response).get("error")
    return response.status_code == 401 and _private(response) and isinstance(error, dict) and error.get("code") == code


def _chat_body(text: str, *, stream: bool = False) -> dict:
    return {"messages": [{"role": "user", "content": text}], "stream": stream,
            "web_search": "off", "image_search": "off", "product_search": "off"}


def check_public(checks: Checks, client: httpx.Client, *, site: bool = False) -> None:
    shell = None

    def static_shell(response: httpx.Response) -> bool:
        nonlocal shell
        if response.status_code == 200 and _content_type(response) == "text/html" and response.content:
            shell = response.content
            return True
        return False

    if site:
        _check_web_http(checks, client, "정적 웹 HTTPS", "GET", "/", static_shell)
    _check_web_http(checks, client, "HTTPS 본인 컨텍스트 미인증 차단", "GET", CONTEXT,
                    lambda response: _auth_denied(response, "auth_required"))
    _check_web_http(checks, client, "HTTPS 채팅 미인증 차단", "POST", CHAT,
                    lambda response: _auth_denied(response, "auth_required"), json={})
    _check_web_http(checks, client, "HTTPS 채팅 잘못된 토큰 차단", "POST", CHAT,
                    lambda response: _auth_denied(response, "invalid_access_token"),
                    headers={"Authorization": "Bearer invalid.smoke.token"}, json=_chat_body("Hello"))
    for method, path in _INTERNAL_ROUTES:
        options = {"json": {}} if method == "POST" else {}
        _check_web_http(checks, client, f"내부 경로 차단 {path}", method, path,
                        lambda response: _public_stop(response, shell=shell, method=method), **options)


def _own_context(response: httpx.Response, subject: object) -> bool:
    data = _json_object(response)
    user_id = _uuid(data.get("user_id"))
    return (response.status_code == 200 and _private(response) and user_id is not None
            and user_id == _uuid(subject) and data.get("company_access") == "unverified")


def _date_response(response: httpx.Response) -> bool:
    data = _json_object(response)
    return (response.status_code == 200 and _private(response) and data.get("done_reason") == "system_time"
            and data.get("completion_status") == "complete" and bool(data.get("answer")))


def check_stream(checks: Checks, client: httpx.Client, headers: dict[str, str]) -> None:
    label = "인증된 Ollama NDJSON 완결 및 캐시 제외"
    started = monotonic()
    try:
        with client.stream("POST", CHAT, headers=headers, json=_chat_body("안녕, 너는 누구야?", stream=True),
                           timeout=httpx.Timeout(200, connect=5)) as response:
            if response.status_code != 200 or _content_type(response) != "application/x-ndjson" or not _private(response):
                checks.report(label, False, f"HTTP {response.status_code}, {monotonic() - started:.3f}s")
                return
            deltas, done, first_delta = [], None, None
            for line in response.iter_lines():
                if not line:
                    continue
                event = json.loads(line)
                if not isinstance(event, dict) or done is not None:
                    raise ValueError
                if event.get("type") == "delta" and isinstance(event.get("content"), str) and event["content"]:
                    if first_delta is None:
                        first_delta = monotonic() - started
                    deltas.append(event["content"])
                elif event.get("type") == "done":
                    done = event
                else:
                    checks.report(label, False, "NDJSON 오류 이벤트 또는 예상하지 못한 이벤트")
                    return
            passed = bool(deltas and done and done.get("completion_status") == "complete"
                          and done.get("answer") == "".join(deltas) and done.get("model")
                          and done.get("done_reason") in {"stop", "complete", None})
            first = f"{first_delta:.3f}s" if first_delta is not None else "없음"
            checks.report(label, passed, f"HTTP 200, 첫 delta {first}, 전체 {monotonic() - started:.3f}s")
    except (httpx.HTTPError, ValueError, RecursionError, TypeError) as error:
        checks.report(label, False, type(error).__name__)


def check_session(checks: Checks, client: httpx.Client, token: SecretStr) -> None:
    access_token = token.get_secret_value()
    subject = _jwt_claims(access_token).get("sub")
    headers = {"Authorization": f"Bearer {access_token}"}
    _check_web_http(checks, client, "인증된 본인 컨텍스트 및 캐시 제외", "GET", CONTEXT,
                    lambda response: _own_context(response, subject), headers=headers)
    if checks.failed:
        return
    _check_web_http(checks, client, "인증된 날짜 채팅 JSON", "POST", CHAT, _date_response,
                    headers=headers, json=_chat_body("오늘 날짜 알려줘"))
    check_stream(checks, client, headers)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--https-url", type=_https_origin, required=True, help="승인된 Windows Core 공개 HTTPS 기본 주소")
    parser.add_argument("--site", action="store_true", help="같은 출처에서 정적 웹이 제공될 때 루트도 검사합니다.")
    parser.add_argument("--signed-in", action="store_true", help="승인된 기존 세션으로 본인 컨텍스트와 채팅을 검사합니다.")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    checks = Checks()
    with httpx.Client(base_url=args.https_url, timeout=httpx.Timeout(20, connect=5), trust_env=False,
                      follow_redirects=False, headers={"User-Agent": "WM-AI production verification"}) as client:
        check_public(checks, client, site=args.site)
        if args.signed_in and not checks.failed:
            if not sys.stdin.isatty() or not sys.stderr.isatty():
                checks.report("로그인 세션", False, "입력이 표시되지 않는 대화형 터미널이 필요합니다.")
                return 2
            try:
                token = hidden(f"{args.https_url} 검증용 Supabase 액세스 토큰 ").strip()
            except (KeyboardInterrupt, EOFError, getpass.GetPassWarning):
                checks.report("로그인 세션", False, "숨김 입력 취소 또는 불가")
                return 2
            if not token:
                checks.report("로그인 세션", False, "승인된 세션 필요")
                return 2
            check_session(checks, client, SecretStr(token))
    return int(checks.failed)


if __name__ == "__main__":
    raise SystemExit(main())
