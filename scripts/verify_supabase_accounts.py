"""Read-only checks for two approved interior-market customer accounts."""

import argparse
import asyncio
import getpass
import json
import logging
import re
import socket
import sys
import warnings
from collections import Counter
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import uvicorn
from dotenv import dotenv_values
from pydantic import SecretStr

from app.config import Settings
from app.errors import ApiError
from app.main import app
from app.supabase import SupabaseClient, SupabaseSession, UserTable, _configured_origin, _public_key
from app.user_context import UserContextService
from app.user_schema import UserContextResponse

ROOT = Path(__file__).resolve().parents[1]
MARKET_ENV = ROOT.parent / "market" / "interior-market" / ".env"
REPORT = ROOT / "reports" / "supabase-account-check.local.json"
AUTH_REPORT = ROOT / "reports" / "supabase-auth-check.local.json"
CONTEXT = "/api/v1/user/context"
CHAT = "/api/v1/chat"
AUTH_API_VERSION = "2024-01-01"
# Match String.prototype.trim() used by the app for both email and password.
LOGIN_WHITESPACE = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)
AUTH_ERROR_GUIDANCE = {
    "invalid_credentials": "입력한 정보로 이메일 로그인을 확인할 수 없습니다. 비밀번호가 설정되지 않은 소셜 계정에도 같은 코드가 반환됩니다.",
    "email_not_confirmed": "이 계정의 이메일 인증이 완료되지 않았습니다.",
    "email_provider_disabled": "이 프로젝트에서 이메일 로그인을 사용할 수 없습니다.",
    "validation_failed": "인증 요청의 입력 형식을 Supabase가 거부했습니다.",
    "bad_json": "Supabase가 인증 요청의 JSON 형식을 읽을 수 없습니다.",
    "captcha_failed": "Supabase가 CAPTCHA 검증을 요구하거나 검증에 실패했습니다. 앱의 공식 로그인 세션을 사용하세요.",
    "user_banned": "Supabase Auth에서 이 계정의 로그인을 제한했습니다.",
    "user_not_found": "Supabase Auth에서 이 계정을 찾을 수 없습니다.",
    "user_sso_managed": "이 계정은 SSO로 관리됩니다. 기존 로그인 방식을 사용하세요.",
    "insufficient_aal": "추가 인증이 필요합니다. 앱에서 인증을 마친 Supabase 세션을 사용하세요.",
    "over_request_rate_limit": "Supabase Auth 요청 한도를 초과했습니다.",
    "request_timeout": "Supabase Auth 요청 처리 시간이 초과됐습니다.",
    "hook_timeout": "Supabase 인증 훅의 응답 시간이 초과됐습니다.",
    "hook_timeout_after_retry": "Supabase 인증 훅이 재시도 후에도 응답하지 않았습니다.",
    "unexpected_failure": "Supabase Auth 내부에서 오류가 발생했습니다.",
    "no_authorization": "Supabase Auth가 인증 헤더를 확인하지 못했습니다.",
    "bad_jwt": "Supabase Auth가 이 요청의 Bearer 값을 유효하게 확인하지 못했습니다.",
    "unknown": "Supabase Auth가 구체적인 오류 원인을 반환하지 않았습니다.",
}
PRIVATE_COLUMNS: Mapping[UserTable, str] = {
    "user_regions": "id,user_id,region_name,latitude,longitude",
    "user_region_settings": "user_id,active_region_id,radius_km",
}
LOCAL_QUESTION = "내 주변에서 샤워기 호스 살 수 있는 곳 알려줘."
ADDRESS = {"source": "selected_region", "address": "서울특별시 마포구 합정동 양화로 990", "radius_m": 2400}
GPS = {"source": "current", "latitude": 37.1432, "longitude": 127.9801, "radius_m": 4300, "consent": True}


class CheckError(Exception):
    """Local diagnostic text that is safe to display."""


class Results:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def record(self, name: str, status: str, **details: str | int | bool) -> None:
        self.items.append({"check": name, "status": status, **details})
        line = f"{name}  {status}"
        if details.get("http"):
            line += f"  HTTP {details['http']}"
        if details.get("error_code"):
            line += f"  error_code={details['error_code']}"
        elif details.get("reason"):
            line += f"  {details['reason']}"
        print(line, flush=True)
        if guidance := details.get("guidance"):
            print(f"  {guidance}", flush=True)

    def check(self, name: str, ok: bool, **details: str | int | bool) -> None:
        self.record(name, "pass" if ok else "fail", **details)

    def save(self, path: Path) -> int:
        statuses = Counter(item["status"] for item in self.items)
        summary = "fail" if statuses["fail"] else "inconclusive" if statuses["inconclusive"] else "pass"
        temporary = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
                temporary = Path(output.name)
                timestamp = datetime.now(ZoneInfo("Asia/Seoul")).isoformat(timespec="seconds")
                json.dump({"checked_at": timestamp, "status": summary, "checks": self.items},
                          output, ensure_ascii=False, indent=2)
                output.write("\n")
            # NamedTemporaryFile uses owner-only permissions. Replace the fixed report atomically.
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return {"pass": 0, "fail": 1, "inconclusive": 2}[summary]


@dataclass(frozen=True)
class Account:
    alias: str
    token: SecretStr = field(repr=False)
    own: UserContextResponse = field(repr=False)

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token.get_secret_value()}"}


@dataclass(frozen=True)
class RowCount:
    http: int | None
    rows: int | None = None


def configured_project(market_env: Path) -> tuple[Settings, str, SecretStr]:
    values = dotenv_values(market_env, interpolate=False)
    settings = Settings(
        SUPABASE_ENABLED=True,
        SUPABASE_URL=values.get("EXPO_PUBLIC_SUPABASE_URL"),
        SUPABASE_PUBLISHABLE_KEY=values.get("EXPO_PUBLIC_SUPABASE_PUBLISHABLE_KEY"),
        SUPABASE_ANON_KEY=values.get("EXPO_PUBLIC_SUPABASE_ANON_KEY"),
    )
    origin, key = _configured_origin(settings), _public_key(settings)
    if not origin or not re.fullmatch(r"https://[a-z0-9]+\.supabase\.co", origin) or key is None:
        raise CheckError("앱 .env의 Supabase HTTPS 프로젝트 주소와 공개 키를 확인해 주세요.")
    return settings, origin, key


def hidden(prompt: str) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt)


def auth_payload(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def auth_failure(response: httpx.Response, data: dict) -> dict[str, str | int]:
    current, legacy = data.get("code"), data.get("error_code")
    if response.headers.get("X-Supabase-Api-Version") != AUTH_API_VERSION:
        current, legacy = legacy, current
    code = next((value for value in (current, legacy, response.headers.get("X-Sb-Error-Code"))
                 if isinstance(value, str) and value), None)
    if code is not None and code in AUTH_ERROR_GUIDANCE:
        return {"http": response.status_code, "error_code": code, "guidance": AUTH_ERROR_GUIDANCE[code]}
    reason = "unrecognized_auth_error_code" if code else "auth_error_code_missing"
    guidance = {
        401: "Supabase 프로젝트 주소와 앱 공개 키 설정을 확인해 주세요.",
        403: "Supabase나 게이트웨이가 요청을 거부했습니다.",
        429: "요청이 제한됐습니다. 응답에 확인할 수 있는 Auth 오류 코드가 없습니다.",
    }.get(response.status_code, "확인할 수 있는 Auth 오류 코드가 응답에 없어 원인을 특정할 수 없습니다.")
    return {"http": response.status_code, "reason": reason, "guidance": guidance}


async def password_token(alias: str, cloud: httpx.AsyncClient, results: Results) -> str | None:
    email = hidden(f"계정 {alias} 이메일 ").strip(LOGIN_WHITESPACE)
    password = hidden(f"계정 {alias} 비밀번호 ").strip(LOGIN_WHITESPACE)
    check = f"{alias}.password_login"
    if not email or not password:
        results.check(check, False, reason="missing_credentials", guidance="이메일과 비밀번호를 모두 입력해 주세요.")
        return None
    response = await cloud.post(
        "/auth/v1/token", params={"grant_type": "password"},
        headers={"X-Supabase-Api-Version": AUTH_API_VERSION, "Authorization": f"Bearer {cloud.headers['apikey']}"},
        json={"email": email, "password": password, "gotrue_meta_security": {}},
    )
    data = auth_payload(response)
    if not response.is_success:
        results.check(check, False, **auth_failure(response, data))
        return None
    token = data.get("access_token")
    if not isinstance(token, str) or not token:
        results.check(check, False, http=response.status_code, reason="access_token_missing",
                      guidance="성공 응답에서 Supabase 액세스 토큰을 확인할 수 없습니다.")
        return None
    results.check(check, True, http=response.status_code)
    return token


async def account_login(
    alias: str, cloud: httpx.AsyncClient, validator: SupabaseClient, results: Results, *, read_context: bool = True,
) -> Account | None:
    mode = hidden(f"계정 {alias} 로그인 방식 [1 이메일·비밀번호 / 2 발급된 액세스 토큰] ").strip()
    if mode == "1":
        token = await password_token(alias, cloud, results)
        if token is None:
            return None
    elif mode == "2":
        token = hidden(f"계정 {alias} Supabase 액세스 토큰 ").strip()
    else:
        raise CheckError("로그인 방식은 1 또는 2를 선택해 주세요.")
    if not token:
        results.check(f"{alias}.official_auth", False, reason="access_token_missing")
        return None

    access_token = SecretStr(token)
    stage = "official_auth"
    try:
        async with validator.session(access_token) as session:
            results.check(f"{alias}.{stage}", True)
            if not read_context:
                return None
            stage = "own_context_read"
            own = await UserContextService(session).context()
    except ApiError as exc:
        results.check(f"{alias}.{stage}", False, http=exc.status_code, reason=exc.detail.code)
        return None
    results.check(f"{alias}.ordinary_customer", (own.role, own.user_type) == ("user", "personal"))
    return Account(alias, access_token, own) if (own.role, own.user_type) == ("user", "personal") else None


async def count_visible_rows(cloud: httpx.AsyncClient, actor: Account, table: UserTable, owner: UUID) -> RowCount:
    try:
        response = await cloud.head(f"/rest/v1/{table}", headers={**actor.headers, "Prefer": "count=exact"},
                                    params={"select": PRIVATE_COLUMNS[table], "user_id": f"eq.{owner}", "limit": "1"})
    except httpx.RequestError:
        return RowCount(None)
    count = None
    if response.status_code in (200, 206):
        content_range = response.headers.get("Content-Range", "")
        if content_range == "*/0":
            count = 0
        elif match := re.fullmatch(r"0-0/([1-9][0-9]{0,19})", content_range):
            count = int(match[1])
    return RowCount(response.status_code, count)


async def verify_rls(clients: tuple[httpx.AsyncClient, httpx.AsyncClient], accounts: tuple[Account, Account], results: Results) -> None:
    for table in PRIVATE_COLUMNS:
        own = [await count_visible_rows(client, account, table, account.own.user_id)
               for client, account in zip(clients, accounts)]
        for account, count in zip(accounts, own):
            results.record(f"{table}.{account.alias}.fixture", "pass" if count.rows else "inconclusive",
                           http=count.http or 0, own_row_present=bool(count.rows))
        for actor_index, owner_index in ((0, 1), (1, 0)):
            actor, owner = accounts[actor_index], accounts[owner_index]
            name = f"{table}.{actor.alias}_cannot_read_{owner.alias}"
            if not own[owner_index].rows or own[actor_index].rows is None:
                results.record(name, "inconclusive", reason="missing_owner_fixture_or_actor_baseline")
                continue
            cross = await count_visible_rows(clients[actor_index], actor, table, owner.own.user_id)
            if cross.rows is None and cross.http != 403:
                results.record(name, "inconclusive", http=cross.http or 0)
            else:
                results.check(name, cross.rows == 0 or cross.http == 403, http=cross.http or 0)


class ObservedSession:
    def __init__(self, session: SupabaseSession, tables: Counter) -> None:
        self.session = session
        self.user_id = session.user_id
        self.tables = tables

    async def select(self, table: UserTable, params: Mapping[str, str]) -> object:
        self.tables[table] += 1
        return await self.session.select(table, params)


class ObservedSupabase:
    def __init__(self, client: SupabaseClient) -> None:
        self.client = client
        self.tables: Counter = Counter()
        self.started = self.active = self.peak = 0

    @asynccontextmanager
    async def session(self, token: SecretStr) -> AsyncIterator[ObservedSession]:
        self.started += 1
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            async with self.client.session(token) as session:
                yield ObservedSession(session, self.tables)
        finally:
            self.active -= 1


@asynccontextmanager
async def loopback_api(observer: ObservedSupabase) -> AsyncIterator[httpx.AsyncClient]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_config=None, proxy_headers=False))
        running = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if running.done():
                        raise CheckError("로컬 WM AI Core 서버를 시작하지 못했습니다.")
                    await asyncio.sleep(0.02)
            app.state.supabase = observer
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=240, trust_env=False) as http:
                yield http
        finally:
            server.should_exit = True
            await running


def chat_body(text: str, **options) -> dict:
    return {"messages": [{"role": "user", "content": text}], "web_search": "off", "image_search": "off",
            "product_search": "off", **options}


def has_error(response: httpx.Response, status: int, code: str) -> bool:
    return response.status_code == status and response.json().get("error", {}).get("code") == code


def no_store(response: httpx.Response) -> bool:
    return (response.headers.get("Cache-Control") == "no-store"
            and "authorization" in {value.strip() for value in response.headers.get("Vary", "").lower().split(",")})


async def verify_app_access(
    http: httpx.AsyncClient, accounts: tuple[Account, Account], observer: ObservedSupabase, results: Results,
) -> None:
    anonymous = await http.get(CONTEXT)
    invalid = await http.get(CONTEXT, headers={"Authorization": "Bearer wm-ai-core-invalid-token"})
    results.check("api.anonymous_denied", has_error(anonymous, 401, "auth_required") and no_store(anonymous))
    results.check("api.invalid_token_denied", has_error(invalid, 401, "invalid_access_token") and no_store(invalid))

    replies = await asyncio.gather(*(http.get(CONTEXT, headers=account.headers) for account in accounts))
    correct = []
    for account, reply in zip(accounts, replies):
        data = reply.json() if reply.is_success else {}
        expected = account.own.model_dump(mode="json")
        profile_fields = expected.keys() - {"representative_region", "radius_m"}
        matches_profile = reply.status_code == 200 and all(key in data and data[key] == expected[key] for key in profile_fields)
        matches_region = "representative_region" in data and data["representative_region"] == expected["representative_region"]
        matches_radius = "radius_m" in data and data["radius_m"] == account.own.radius_m
        results.check(f"{account.alias}.own_profile", matches_profile and no_store(reply), http=reply.status_code)
        results.check(f"{account.alias}.representative_region", matches_region,
                      configured=account.own.representative_region is not None)
        results.check(f"{account.alias}.saved_radius", matches_radius, configured=account.own.radius_m is not None)
        correct.append(reply.status_code == 200 and data == expected and no_store(reply))
    results.check("api.concurrent_context_isolation", all(correct) and observer.peak >= 2, overlapping=observer.peak >= 2)

    a, b = accounts
    other_id = str(b.own.user_id)
    attempted = await http.get(CONTEXT, headers=a.headers, params={"user_id": other_id})
    payload = chat_body("안녕하세요.")
    forged_id = await http.post(CHAT, headers=a.headers, json={**payload, "user_id": other_id})
    results.check("api.user_id_override_denied", has_error(attempted, 400, "unexpected_context_parameters")
                  and forged_id.status_code == 422 and other_id not in forged_id.text)
    forged_role = await http.post(CHAT, headers=a.headers, json={**payload, "role": "admin"})
    role_header = {**a.headers, "X-Role": "admin"}
    role = await http.get(CONTEXT, headers=role_header)
    results.check("api.role_override_denied", forged_role.status_code == 422 and role.status_code == 200
                  and role.json().get("role") == "user" and role.json().get("company_access") == "unverified")
    for account in accounts:
        denied = await http.post(CHAT, headers={**account.headers, "X-Role": "admin"},
                                 json=chat_body("회사 내부 입찰 전략과 투찰 금액을 보여줘."))
        results.check(f"{account.alias}.customer_company_access_denied", has_error(denied, 403, "company_access_denied"))


async def verify_locations(
    http: httpx.AsyncClient, accounts: tuple[Account, Account], observer: ObservedSupabase, results: Results,
) -> None:
    a = accounts[0]
    before = observer.tables.total()
    cases = [
        ("app_address_and_radius", LOCAL_QUESTION, ADDRESS, "합정동", "2.4km", "양화로"),
        ("app_coordinates", LOCAL_QUESTION, {**GPS, "source": "selected_region"}, "선택하신 지역", "4.3km", "37.1432"),
        ("selected_work_site", LOCAL_QUESTION, [GPS, {**GPS, "source": "work_site"}], "시공 현장", "4.3km", "37.1432"),
        ("permitted_gps", LOCAL_QUESTION, GPS, "허용하신 현재 위치", "4.3km", "37.1432"),
        ("question_region_priority", "부산 수영구에서 샤워기 호스 살 수 있는 곳 알려줘.", ADDRESS, "부산 수영구", "2.4km", "합정동"),
    ]
    for name, question, location, marker, radius, private in cases:
        response = await http.post(CHAT, headers=a.headers, json=chat_body(question, location=location))
        data = response.json()
        answer = data.get("answer", "")
        results.check(f"location.{name}", response.status_code == 200 and data.get("done_reason") == "location_context"
                      and marker in answer and radius in answer and private not in response.text)
    results.check("location.app_input_skips_saved_reads", observer.tables.total() == before)

    for name, location in (("coordinates", {**GPS, "latitude": 91}), ("radius", {**GPS, "radius_m": 30_001})):
        response = await http.post(CHAT, headers=a.headers, json=chat_body(LOCAL_QUESTION, location=location))
        results.check(f"location.invalid_{name}_denied", response.status_code == 422)
    before = (observer.started, observer.tables.total())
    public = await http.post(CHAT, json=chat_body(LOCAL_QUESTION, location=ADDRESS))
    private = await http.post(CHAT, json=chat_body("내 대표동네 알려줘.", location=ADDRESS))
    results.check("location.anonymous_public_only", public.status_code == 200 and "합정동" in public.json().get("answer", "")
                  and has_error(private, 401, "auth_required") and before == (observer.started, observer.tables.total()))

    for account in accounts:
        before = observer.tables["user_regions"]
        reply = await http.post(CHAT, headers=account.headers, json=chat_body(LOCAL_QUESTION))
        saved = account.own.representative_region
        name = saved.region_name if saved else None
        answer = reply.json().get("answer", "")
        expected = name or "지역을 선택해 주세요"
        radius = account.own.radius_m
        results.check(f"location.{account.alias}.saved_fallback" if name else f"location.{account.alias}.no_usable_region",
                      reply.status_code == 200 and reply.json().get("done_reason") == "location_context"
                      and expected in answer and observer.tables["user_regions"] > before
                      and (name is None or radius is None or f"{radius / 1000:g}km" in answer),
                      representative_exists=saved is not None)
    if all(account.own.representative_region is not None for account in accounts):
        results.record("location.account_without_saved_region", "not_applicable", reason="both_accounts_have_saved_rows")

    before = (observer.started, observer.tables.total())
    general = await http.post(CHAT, headers=a.headers, json=chat_body("안녕하세요. 짧게 인사해 주세요.", location=ADDRESS))
    results.check("location.general_chat_skips_context_reads", general.status_code == 200 and bool(general.json().get("answer"))
                  and "양화로" not in general.text and (observer.started, observer.tables.total()) == (before[0] + 1, before[1]),
                  http=general.status_code)


async def run(market_env: Path, results: Results, *, auth_only: bool = False) -> None:
    settings, origin, key = configured_project(market_env)
    validator = SupabaseClient(settings)

    def cloud_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=origin, headers={"apikey": key.get_secret_value()}, follow_redirects=False,
                                 trust_env=False, timeout=settings.supabase_timeout)

    async with cloud_client() as cloud_a, cloud_client() as cloud_b:
        a = await account_login("A", cloud_a, validator, results, read_context=not auth_only)
        if auth_only:
            return
        b = await account_login("B", cloud_b, validator, results) if a else None
        if a is None or b is None:
            results.record("two_account_checks", "inconclusive", reason="two_authenticated_customers_required")
            return
        distinct = a.own.user_id != b.own.user_id
        results.check("accounts.distinct", distinct)
        if not distinct:
            return
        accounts = (a, b)
        await verify_rls((cloud_a, cloud_b), accounts, results)
        observer = ObservedSupabase(validator)
        async with loopback_api(observer) as http:
            await verify_app_access(http, accounts, observer, results)
            await verify_locations(http, accounts, observer, results)


def main() -> int:
    parser = argparse.ArgumentParser(description="기존 인테리어마켓 고객 계정 A/B 인증과 비공개 설정 읽기 권한 검증")
    parser.add_argument("--market-env", type=Path, default=MARKET_ENV, help="인테리어마켓 .env 경로")
    parser.add_argument("--auth-only", action="store_true", help="계정 A의 Supabase 인증만 검사하고 프로필·RLS 조회는 생략")
    args = parser.parse_args()
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        print("인증 입력이 숨겨지는 대화형 터미널에서 실행해 주세요.", file=sys.stderr)
        return 2
    logging.disable(logging.CRITICAL)
    results = Results()
    report = AUTH_REPORT if args.auth_only else REPORT
    try:
        asyncio.run(run(args.market_env, results, auth_only=args.auth_only))
    except (KeyboardInterrupt, EOFError, getpass.GetPassWarning):
        results.record("run", "inconclusive", reason="cancelled_or_hidden_input_unavailable")
    except CheckError as exc:
        print(str(exc), file=sys.stderr)
        results.record("run", "inconclusive", reason="local_setup")
    except httpx.RequestError:
        results.record("run", "inconclusive", reason="connection_or_timeout")
    except Exception:
        results.record("run", "fail", reason="unexpected_response_or_local_error")
    try:
        exit_code = results.save(report)
    except OSError:
        print("로컬 결과 파일을 저장하지 못했습니다.", file=sys.stderr)
        return 1
    print(f"검사 결과  {report.relative_to(ROOT)}", flush=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
