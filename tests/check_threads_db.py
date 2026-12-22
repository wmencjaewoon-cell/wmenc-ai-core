"""Local-only PostgreSQL integration suite. Requires initdb/pg_ctl; never reads the Core .env."""

import argparse
import asyncio
import json
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from time import time
from unittest.mock import patch
from uuid import UUID

import asyncpg
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_supabase_context import (
    _ORIGIN,
    _PUBLISHABLE,
    _USER_A,
    _USER_B,
    bearer,
    token_for,
)

from app.config import Settings
from app.main import app
from app.threads.client import PUBLISH
from app.threads.config import ThreadsSettings
from app.threads.jobs import LOCK, Service

A, B = UUID(_USER_A), UUID(_USER_B)
ROOT = Path(__file__).resolve().parents[1]


class Remote:
    def __init__(self):
        self.number = 100
        self.lost = False
        self.writes = []
        self.comment = "우명건축에서 말씀드리면 주방 수납 공간부터 살펴보면 좋겠어요."
        self.post = "인테리어 업체 추천 부탁드립니다"
        self.decision = "candidate"

    def handle(self, request):
        path = request.url.path.removeprefix("/v1.0/")
        item = dict(
            id=str(self.number),
            text=self.post,
            username=f"writer{self.number}",
            timestamp=datetime.now(timezone.utc).isoformat(),
            has_replies=False,
        )
        if request.url.host == "wm-supabase.test":
            assert request.url.path == "/auth/v1/user"
            data = {
                "id": _USER_A
                if request.headers["authorization"] == bearer(token_for(_USER_A))["Authorization"]
                else _USER_B,
                "app_metadata": {"role": "admin"},
            }
        elif request.url.host == "ollama.test":
            assert request.url.path == "/api/chat" and json.loads(request.content)["format"]["type"] == "object"
            value = dict(
                summary="인테리어",
                facts=[],
                missing_info=[],
                decision=self.decision,
                reason="게시글 내 상담 요청",
                comment=self.comment,
            )
            data = dict(
                model="test",
                done=True,
                done_reason="stop",
                prompt_eval_count=40,
                eval_count=20,
                message={"role": "assistant", "content": json.dumps(value)},
            )
        else:
            assert request.url.host == "graph.threads.com"
            if path == "me":
                data = dict(id="42", username="company")
            elif path == "debug_token":
                data = {"data": {"user_id": "42", "is_valid": True, "scopes": sorted(PUBLISH)}}
            elif path == "keyword_search":
                data = {"data": [item, item, {**item, "username": "company", "id": "200"}]}
            elif path == "me/threads_publishing_limit":
                data = {"data": [{"reply_quota_usage": 1, "reply_config": {"quota_total": 1000}}]}
            elif path == str(self.number):
                data = item
            elif path == "me/threads":
                self.writes.append(path)
                assert f"reply_to_id={self.number}" in request.content.decode()
                data = {"id": "999"}
            elif path == "999":
                data = {
                    "status": "PUBLISHED" if self.lost and self.writes[-1] == "me/threads_publish" else "FINISHED"
                }
            elif path == "me/threads_publish":
                self.writes.append(path)
                if self.lost:
                    raise httpx.ReadTimeout("mock")
                data = {"id": str(self.number + 1000)}
            else:
                raise AssertionError(path)
        return httpx.Response(200, json=data)


async def scenarios(root):
    kwargs = dict(host=str(root), user="postgres", database="postgres", ssl=False)
    admin = await asyncpg.connect(**kwargs)
    await admin.execute("""create role anon; create role authenticated; create role service_role;
        create schema auth; create table auth.users(id uuid primary key);""")
    await admin.execute((ROOT / "docs" / "supabase-threads.sql").read_text())
    await admin.execute("insert into auth.users values($1),($2)", A, B)
    await admin.execute("""insert into wm_threads.accounts(id,runtime_role) values ('42','wm_threads_runtime'),('43','other');
        insert into wm_threads.settings(account_id) values ('42'),('43')""")
    await admin.execute("insert into wm_threads.members values('42',$1,'owner'),('43',$2,'owner')", A, B)
    await admin.execute("set role authenticated")
    try:
        await admin.fetch("select * from wm_threads.members")
        raise AssertionError("authenticated read")
    except asyncpg.InsufficientPrivilegeError:
        pass
    await admin.execute("reset role")
    await admin.close()

    async def as_worker(db):
        await db.execute("set role wm_threads_runtime")

    session = await asyncpg.create_pool(**kwargs, min_size=1, max_size=3, setup=as_worker)
    cfg = ThreadsSettings(
        dsn="unused", account="42", publish=True, auto_publish=True, idle=0, token_file=root / "token.json"
    )
    cfg.path.write_text(
        json.dumps(
            dict(
                token_kind="long_lived", user_id="42", access_token="fake-token", expires_at=int(time()) + 2000000
            )
        )
    )
    config = Settings(
        OLLAMA_BASE_URL="http://ollama.test",
        SUPABASE_ENABLED=True,
        SUPABASE_URL=_ORIGIN,
        SUPABASE_PUBLISHABLE_KEY=_PUBLISHABLE,
        WM_AI_WEB_TEST_ENABLED=True,
        WM_AI_WEB_ALLOW_ALL_USERS=True,
        WM_AI_WEB_RATE_LIMIT_REQUESTS=500,
        threads=cfg,
    )
    mock = Remote()
    http = httpx.AsyncClient

    def factory(**kwargs):
        return http(transport=httpx.MockTransport(mock.handle), **kwargs)

    owner = bearer(token_for(_USER_A))
    guest = bearer(token_for(_USER_B))
    owner_header = owner["Authorization"]
    # Bind the mock to actual request headers, independent of time-dependent fixture JWTs.
    with (
        patch("app.main.load_settings", return_value=config),
        patch.object(httpx, "AsyncClient", side_effect=factory),
        patch(__name__ + ".token_for", side_effect=lambda _: owner_header.split()[1]),
    ):
        async with (
            app.router.lifespan_context(app),
            http(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as web,
        ):
            svc = app.state.threads
            assert isinstance(svc, Service) and svc.task is None
            svc.cfg.worker = True  # advance the worker deterministically with tick()
            svc.repo.pool = session

            async def call(method, path, status=200, body=None, headers=owner):
                response = await web.request(method, "/api/v1/web/threads/" + path, json=body, headers=headers)
                assert response.status_code == status, (method, path, response.status_code, response.text[:200])
                assert "fake-token" not in response.text
                return response.json()

            async with svc.repo.connect() as db:
                assert await db.fetchval(f"select pg_try_advisory_lock({LOCK})")
                async with svc.repo.connect() as second:
                    assert not await second.fetchval(f"select pg_try_advisory_lock({LOCK})")
                assert await db.fetchval(f"select pg_advisory_unlock({LOCK})")
                assert await db.fetchval("select count(*) from accounts") == 1
                assert not await db.fetchval("select exists(select from members where user_id=$1)", B)
                try:
                    await db.execute("insert into keywords(account_id,keyword) values('43','bad')")
                    raise AssertionError("cross-account write")
                except asyncpg.InsufficientPrivilegeError:
                    pass
                assert await db.execute("delete from members where role='owner'") == "DELETE 0"
                await call("GET", "me", 401, headers={})
                await call("GET", "account", 403, headers=guest)
                await call("POST", "members", 201, {"role": "viewer", "user_id": _USER_B})
                await call("POST", "automation/start", 403, headers=guest)
                await call("GET", "me", headers=guest)
                await call("DELETE", "members/" + _USER_B)
                await call("POST", "account/verify")
                assert (await call("GET", "settings"))["mode"] == "semi_auto"
                await call("POST", "keywords", 201, {"keyword": "시공"})
                await call("POST", "automation/start")

                async def cycle():
                    await db.execute("update settings set next_run_at=now()")
                    assert await svc.tick(db)
                    assert await svc.tick(db)
                    return (await call("GET", "drafts"))["items"][0]

                async def send():
                    await svc.tick(db)
                    assert mock.writes[-1] == "me/threads"
                    await db.execute("update jobs set due_at=now() where status='queued'")
                    await svc.tick(db)
                    return (await call("GET", "publications"))["items"][0]

                draft = await cycle()
                assert draft["status"] == "unreviewed" and not mock.writes
                old = "drafts/" + draft["id"]
                await call("POST", old + "/publish", 409)
                await call("POST", old + "/approve")
                edited = await call(
                    "PATCH", old, body={"body": "우명건축입니다. 공사 전에 마감재와 동선을 살펴보세요."}
                )
                assert edited["status"] == "unreviewed" and edited["revision"] == 2
                await call("POST", old + "/publish", 409)
                path = "drafts/" + edited["id"]
                await call("POST", path + "/approve")
                await call("POST", path + "/publish", 202)
                await call("POST", path + "/publish", 409)
                assert (await send())["status"] == "published"
                assert (await call("GET", "dashboard"))["statistics"]["published"] == 1
                await db.execute("update settings set next_run_at=now()")
                await svc.tick(db)
                assert await db.fetchval("select count(*) from analyses") == 1
                await call("PATCH", "settings", body={"mode": "auto", "daily_analysis_limit": 10})
                assert not (await call("GET", "automation/status"))["automation_enabled"]
                await call("POST", "automation/start")
                mock.number += 1
                draft = await cycle()
                assert draft["status"] == "queued"
                await svc.tick(db)
                mock.lost = True
                await db.execute("update jobs set due_at=now() where status='queued'")
                await svc.tick(db)
                unknown = (await call("GET", "publications"))["items"][0]
                assert unknown["status"] == "uncertain"
                await call("POST", "jobs/" + unknown["id"] + "/retry", 409)
                await call("POST", "jobs/" + unknown["id"] + "/reconcile")
                assert mock.writes.count("me/threads_publish") == 2
                mock.number += 1
                mock.decision = "review"
                assert (await cycle())["body"] == ""
                mock.number += 1
                mock.decision = "candidate"
                assert (await cycle())["status"] == "queued"
                await call("POST", "automation/stop")
                assert not await svc.tick(db)
                assert len(mock.writes) == 4
                assert (await call("GET", "statistics"))["statistics"]["published"] == 2
                # Simulate restart after the irreversible dispatch marker was committed.
                mock.number += 1
                await call("POST", "automation/start")
                draft = await cycle()
                assert draft["status"] == "queued"
                await db.execute(
                    "update publications set status='publishing',container_id='999' where status='reserved'"
                )
                await db.execute("update jobs set status='running' where kind='publish' and status='queued'")
                await svc.tick(db)
                assert (await call("GET", "publications"))["items"][0]["status"] == "uncertain"
                assert len(mock.writes) == 4
                await call("POST", "automation/stop")
                await call("PATCH", "settings", body={"daily_analysis_limit": 0})
                await call(
                    "POST", "prompts/test", 429, {"instructions": "test", "tone": "neutral", "text": mock.post}
                )
                await call("POST", "automation/run", 202)
                await svc.tick(db)
                assert not await svc.tick(db)
                await call("POST", "account/disconnect")
                await call("POST", "automation/start", 409)
                print(
                    "PASS: PostgreSQL migration, RLS, JWT roles, semi-auto, revisions, auto, duplicate suppression, lost response, stop"
                )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pg-bin", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="wmthr-", dir="/tmp") as tmp:
        root = Path(tmp).resolve()
        data = root / "data"
        subprocess.run(
            [args.pg_bin / "initdb", "-D", data, "-A", "trust", "-U", "postgres", "--no-locale", "-E", "UTF8"],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        ctl = [args.pg_bin / "pg_ctl", "-D", data]
        subprocess.run(
            [
                *ctl,
                "-l",
                root / "pg.log",
                "-o",
                f"-k {root} -c listen_addresses='' -c unix_socket_permissions=0700",
                "-w",
                "start",
            ],
            check=True,
        )
        try:
            asyncio.run(scenarios(root))
        finally:
            subprocess.run([*ctl, "-m", "fast", "-w", "stop"], check=True)


if __name__ == "__main__":
    main()
