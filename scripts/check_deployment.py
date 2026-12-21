"""Check the Windows A/S deployment without creating analysis records or printing secrets."""

import argparse
import hmac
import shutil
import socket
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

from app.__main__ import DEFAULT_PORT, listen_port
from app.as_analysis.api import WORKER_AUTH_ERROR, WORKER_ID, WORKER_ID_HEADER, WORKER_START_PATH
from app.as_analysis.callback_client import SECRET_HEADER
from app.as_analysis.market import MarketProject
from app.config import Settings, load_settings

CALLBACK_VALIDATION_ERROR = "분석, 사용자 또는 lease 번호가 올바르지 않습니다."
BLOCKED_STATUSES = {403, 404, 410, 421}


class Checks:
    def __init__(self) -> None:
        self.failed = False

    def report(self, label: str, passed: bool, detail: str = "") -> None:
        self.failed |= not passed
        result = "PASS" if passed else "FAIL"
        print(f"{result} {label}" + (f" ({detail})" if detail else ""))


def _json_object(response: httpx.Response) -> dict:
    try:
        value = response.json()
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _check_http(
    checks: Checks, client: httpx.Client, label: str, method: str, url: str,
    expected: Callable[[httpx.Response], bool], *, report_elapsed: bool = False, **request_options,
) -> None:
    started = monotonic()
    try:
        response = client.request(method, url, **request_options)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as error:
        checks.report(label, False, type(error).__name__)
        return
    detail = f"HTTP {response.status_code}"
    if report_elapsed:
        detail += f", {monotonic() - started:.3f}s"
    checks.report(label, expected(response), detail)


def _has_model(response: httpx.Response, model: str) -> bool:
    models = _json_object(response).get("models")
    return response.status_code == 200 and isinstance(models, list) and any(
        isinstance(item, dict) and model in (item.get("name"), item.get("model")) for item in models
    )


def _worker_rejection(response: httpx.Response) -> bool:
    return (response.status_code == 401 and response.headers.get(WORKER_ID_HEADER) == WORKER_ID
            and _json_object(response).get("detail") == WORKER_AUTH_ERROR)


def _https_origin(url: str) -> str:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise argparse.ArgumentTypeError("유효한 HTTPS 기본 주소를 입력하세요.") from None
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment or port == 0):
        raise argparse.ArgumentTypeError("경로와 인증 정보가 없는 HTTPS 기본 주소를 입력하세요.")
    return f"https://{parsed.netloc}"


def verify_callback(checks: Checks, client: httpx.Client, project: MarketProject, settings: Settings) -> None:
    url, secret = project.callback_url, settings.as_callback_secret
    if not (settings.supabase_url and url and url.startswith("https://") and secret):
        checks.report("Supabase 콜백 인증", False, "같은 프로젝트의 HTTPS 콜백과 비밀값 필요")
        return
    # An empty body fails ID validation before the Edge Function creates a DB client.
    _check_http(checks, client, "Supabase 콜백 인증", "POST", url,
                lambda response: response.status_code == 400
                and _json_object(response).get("error") == CALLBACK_VALIDATION_ERROR,
                json={}, headers={SECRET_HEADER: secret.get_secret_value()})


def check_public_route(checks: Checks, client: httpx.Client, origin: str) -> None:
    _check_http(checks, client, "외부 HTTPS A/S 경로", "POST", origin + WORKER_START_PATH,
                _worker_rejection, json={})
    for path in ("/docs", "/openapi.json"):
        _check_http(checks, client, f"외부 차단 {path}", "GET", origin + path,
                    lambda response: response.status_code in BLOCKED_STATUSES)
    _check_http(checks, client, "외부 채팅 차단", "POST", origin + "/api/v1/chat",
                lambda response: response.status_code in BLOCKED_STATUSES, json={})


def check_legacy_env(checks: Checks, path: Path, settings: Settings, project: MarketProject) -> None:
    try:
        with path.open(encoding="utf-8-sig") as stream:
            legacy = dotenv_values(stream=stream)
    except (OSError, ValueError):
        checks.report("기존 워커 환경 파일", False, "읽기 실패")
        return
    for key, configured in (("AI_BACKEND_SECRET", settings.as_backend_secret),
                            ("AS_AI_CALLBACK_SECRET", settings.as_callback_secret)):
        original = legacy.get(key)
        matches = bool(original and configured and hmac.compare_digest(
            original.encode(), configured.get_secret_value().encode(),
        ))
        checks.report(f"기존 워커와 {key} 일치", matches)
    checks.report("기존 워커와 Supabase 프로젝트 일치",
                  bool(project.origin and (legacy.get("SUPABASE_URL") or "").rstrip("/") == project.origin))
    checks.report("기존 워커와 콜백 주소 일치", bool(project.callback_url == legacy.get("AS_AI_CALLBACK_URL")
                                                    and project.callback_url))
    checks.report("VISION_MODEL과 OLLAMA_MODEL 일치", legacy.get("VISION_MODEL") == settings.ollama_model)


def check_local_worker(checks: Checks, client: httpx.Client, port: int, settings: Settings) -> None:
    origin = f"http://127.0.0.1:{port}"
    _check_http(checks, client, "로컬 Core 상태", "GET", origin + "/health",
                lambda response: response.status_code == 200 and _json_object(response).get("status") == "ok")
    _check_http(checks, client, "로컬 워커 무인증 차단", "POST", origin + WORKER_START_PATH,
                _worker_rejection, json={})
    if settings.as_backend_secret:
        _check_http(checks, client, "로컬 워커 접수 헤더 검증", "POST", origin + WORKER_START_PATH,
                    lambda response: response.status_code == 422 and bool(_json_object(response).get("detail")),
                    json={}, headers={SECRET_HEADER: settings.as_backend_secret.get_secret_value()})


def _port_available(port: int) -> bool:
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=listen_port, default=DEFAULT_PORT)
    parser.add_argument("--running", action="store_true", help="실행 중인 로컬 Core를 점검합니다.")
    parser.add_argument("--legacy-env", type=Path, help="기존 워커의 로컬 .env 파일과 설정을 비교합니다.")
    parser.add_argument("--https-url", type=_https_origin, help="외부 HTTPS 기본 주소의 라우팅을 점검합니다.")
    parser.add_argument("--verify-callback", action="store_true", help="빈 콜백 요청으로 인증과 입력 검증을 점검합니다.")
    args = parser.parse_args()

    checks = Checks()
    try:
        settings = load_settings()
    except (OSError, ValueError):
        checks.report("Core 환경변수", False, "설정 형식 확인 필요")
        return 1
    project = MarketProject.from_settings(settings)
    checks.report("AI_BACKEND_SECRET 설정", bool(settings.as_backend_secret))
    checks.report("AS_AI_CALLBACK_SECRET 설정", bool(settings.as_callback_secret))
    checks.report("Supabase 프로젝트와 HTTPS 콜백 주소 일치", bool(
        settings.supabase_url and project.callback_url and project.callback_url.startswith("https://"),
    ))
    checks.report("Ollama 동시 실행 한도 1", settings.max_concurrent_chats == 1)
    for binary in ("ffmpeg", "ffprobe"):
        checks.report(f"{binary} PATH", shutil.which(binary) is not None)
    if args.legacy_env:
        check_legacy_env(checks, args.legacy_env, settings, project)

    with httpx.Client(timeout=httpx.Timeout(15, connect=5), follow_redirects=False, trust_env=False) as client:
        _check_http(checks, client, "Ollama 기본 모델 설치", "GET",
                    str(settings.ollama_base_url).rstrip("/") + "/api/tags",
                    lambda response: _has_model(response, settings.ollama_model))
        if settings.searxng_base_url:
            _check_http(checks, client, "SearXNG 상태", "GET", str(settings.searxng_base_url).rstrip("/") + "/healthz",
                        lambda response: response.status_code == 200)
        else:
            checks.report("SEARXNG_BASE_URL 설정", False)
        if args.running:
            check_local_worker(checks, client, args.port, settings)
        else:
            checks.report(f"로컬 포트 {args.port} 사용 가능", _port_available(args.port))
        if args.https_url:
            check_public_route(checks, client, args.https_url)
        if args.verify_callback:
            verify_callback(checks, client, project, settings)
    return int(checks.failed)


if __name__ == "__main__":
    raise SystemExit(main())
