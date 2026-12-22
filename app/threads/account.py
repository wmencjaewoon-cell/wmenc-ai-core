"""Single Windows account. Persist only verified long-lived tokens, never OAuth codes."""

import asyncio
import json
import os
import secrets
import tempfile
from time import monotonic, time
from urllib.parse import urlencode
from uuid import UUID

from app.errors import ApiError
from app.threads.client import PUBLISH, SEARCH, MetaClient


class Account:
    def __init__(self, client: MetaClient):
        self.client = client
        self.cfg = client.cfg
        self.lock = asyncio.Lock()
        self.pending: dict[str, tuple[UUID, float, str]] = {}

    def begin(self, actor: UUID) -> dict:
        if not self.cfg.oauth_enabled:
            raise ApiError(503, "threads_oauth_unconfigured", "OAuth 설정을 확인해 주세요.")
        self.pending = {k: v for k, v in self.pending.items() if v[0] != actor and v[1] > monotonic()}
        state = secrets.token_urlsafe(32)
        self.pending[state] = (actor, monotonic() + 300, "")
        scopes = PUBLISH if self.cfg.publish else SEARCH
        return {
            "authorization_url": "https://threads.com/oauth/authorize?"
            + urlencode(
                {
                    "client_id": self.cfg.app_id,
                    "redirect_uri": self.cfg.redirect,
                    "response_type": "code",
                    "scope": ",".join(sorted(scopes)),
                    "state": state,
                }
            )
        }

    def callback(self, state: str, code: str) -> None:
        entry = self.pending.get(state)
        if not entry or entry[1] <= monotonic() or entry[2] or not code:
            raise ApiError(400, "threads_oauth_invalid", "연결 요청을 다시 시작해 주세요.")
        self.pending[state] = (*entry[:2], code)

    def read(self) -> dict:
        try:
            saved = json.loads(self.cfg.path.read_text(encoding="utf-8-sig"))
            if (
                saved["token_kind"] != "long_lived"
                or str(saved["user_id"]) != self.cfg.account
                or not isinstance(saved["access_token"], str)
                or not saved["access_token"].strip()
                or int(saved["expires_at"]) <= time()
            ):
                raise ValueError
            return saved
        except (OSError, KeyError, TypeError, ValueError, RecursionError):
            raise ApiError(
                503, "threads_token_invalid", "장기 토큰 파일, 계정 및 만료 시각을 확인해 주세요."
            ) from None

    def save(self, data: dict) -> None:
        path = self.cfg.path
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
                tmp = f.name
                json.dump(data, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except OSError:
            if "tmp" in locals():
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            raise ApiError(503, "threads_token_write_failed", "토큰 저장 경로와 권한을 확인해 주세요.") from None

    async def exchange(self, actor: UUID) -> dict:
        item = next(
            ((k, v) for k, v in self.pending.items() if v[0] == actor and v[1] > monotonic() and v[2]), None
        )
        if not item:
            raise ApiError(409, "threads_oauth_pending", "같은 관리자 세션으로 계정 승인을 완료해 주세요.")
        state, (_, _, code) = item
        del self.pending[state]
        secret = self.cfg.secret.get_secret_value()
        data = await self.client.request(
            "oauth/access_token",
            post=True,
            oauth=True,
            client_id=self.cfg.app_id,
            client_secret=secret,
            grant_type="authorization_code",
            redirect_uri=self.cfg.redirect,
            code=code,
        )
        if str(data.get("user_id")) != self.cfg.account or not data.get("access_token"):
            raise ApiError(403, "threads_account_mismatch", "승인된 Threads 계정이 아닙니다.")
        return await self.client.request(
            "access_token",
            oauth=True,
            grant_type="th_exchange_token",
            client_secret=secret,
            access_token=data["access_token"],
        )

    async def verify(
        self, db, *, actor: UUID | None = None, refresh=False, auto=False, publish=False, connect=False
    ) -> tuple[str, str]:
        async with self.lock:
            status = await db.fetchval("select connection_status from accounts")
            if not connect and status == "disconnected":
                raise ApiError(409, "threads_disconnected", "관리자가 계정을 먼저 연결해 주세요.")
            now = int(time())
            new = None
            if actor:
                new = await self.exchange(actor)
            else:
                data = self.read()
                old = data["access_token"]
                if refresh or (auto and int(data["expires_at"]) - now <= self.cfg.refresh_days * 86400):
                    if now - int(data.get("obtained_at") or now) < 86400:
                        raise ApiError(
                            409, "threads_refresh_early", "발급 시각 또는 갱신 가능 시각을 확인해 주세요."
                        )
                    await self.client.identity(old, SEARCH)
                    new = await self.client.request(
                        "refresh_access_token", oauth=True, grant_type="th_refresh_token", access_token=old
                    )
            if new is not None:
                if (
                    not new.get("access_token")
                    or type(new.get("expires_in")) is not int
                    or new["expires_in"] <= 0
                ):
                    raise ApiError(502, "threads_invalid_response", "장기 토큰 발급을 확인할 수 없습니다.")
                data = dict(
                    access_token=new["access_token"],
                    token_kind="long_lived",
                    user_id=self.cfg.account,
                    obtained_at=now,
                    expires_at=now + new["expires_in"],
                )
            token = data["access_token"]
            name, scopes, expires = await self.client.identity(token, PUBLISH if publish else SEARCH)
            end = min(int(data["expires_at"]), expires or int(data["expires_at"]))
            if end <= now:
                raise ApiError(503, "threads_token_expired", "계정을 다시 연결해 주세요.")
            if new is not None:
                self.save(dict(data, username=name, scopes=scopes, expires_at=end))
            await db.execute(
                """update accounts set connection_status=$1, username=$2, scopes=$3,
                              verified_at=now(), expires_at=to_timestamp($4), last_error=null""",
                "expiring" if end - now <= self.cfg.refresh_days * 86400 else "connected",
                name,
                scopes,
                end,
            )
            return token, name
