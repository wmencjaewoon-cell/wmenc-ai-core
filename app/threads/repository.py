"""DB transactions only for short state changes. The worker holds a session lock across I/O."""

import asyncio
import ssl
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import asyncpg

from app.errors import ApiError

ROLES = ("viewer", "reviewer", "admin", "owner")
DAY = "(now() at time zone 'Asia/Seoul')::date"
BUSY = ("queued", "running")
HISTORY = {"posts", "analyses", "drafts", "publications", "jobs", "runs", "audit_logs", "prompts"}


class Repository:
    def __init__(self, cfg):
        self.cfg = cfg
        self.pool = None
        self.lock = asyncio.Lock()

    async def _open(self):
        async with self.lock:
            if self.pool is None:
                url = self.cfg.dsn.get_secret_value()
                parts = urlsplit(url)
                if (
                    parts.scheme not in {"postgres", "postgresql"}
                    or not parts.hostname
                    or parts.query
                    or parts.fragment
                    or (parts.username or "").split(".")[0] != "wm_threads_runtime"
                ):
                    raise ApiError(503, "threads_db_config", "Threads 전용 DB 설정을 확인해 주세요.")
                context = ssl.create_default_context()
                if self.cfg.ssl_ca_file is not None:
                    try:
                        context.load_verify_locations(cafile=str(self.cfg.ssl_ca_file))
                    except (OSError, ValueError):
                        raise ApiError(503, "threads_db_ca_invalid", "Threads DB CA 인증서 파일을 확인해 주세요.") from None
                self.pool = await asyncpg.create_pool(
                    url, min_size=0, max_size=4, command_timeout=8, timeout=6, ssl=context
                )

    @asynccontextmanager
    async def connect(self):
        try:
            await self._open()
            async with self.pool.acquire(timeout=8) as db:
                await db.execute("set search_path=pg_catalog,wm_threads")
                if (
                    await db.fetchval("select current_user") != "wm_threads_runtime"
                    or await db.fetchval("select bound_account()") != self.cfg.account
                ):
                    raise ApiError(503, "threads_db_scope", "Threads DB 연결 계정을 확인해 주세요.")
                yield db
        except asyncpg.UniqueViolationError:
            raise ApiError(409, "threads_conflict", "이미 등록됐거나 처리 중입니다.") from None
        except asyncpg.ForeignKeyViolationError:
            raise ApiError(422, "threads_reference", "연결된 항목을 확인해 주세요.") from None
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError, ValueError):
            raise ApiError(503, "threads_db_unavailable", "Threads 저장소를 확인해 주세요.") from None

    async def close(self):
        if self.pool:
            await self.pool.close()


def required(row):
    if row is None:
        raise ApiError(404, "threads_not_found", "요청한 항목을 찾지 못했습니다.")
    return dict(row)


async def role(db, actor, minimum="viewer"):
    value = await db.fetchval("select role from members where user_id=$1", actor)
    if value not in ROLES or ROLES.index(value) < ROLES.index(minimum):
        raise ApiError(403, "threads_access_denied", "Threads 관리 권한이 없습니다.")
    return value


async def audit(db, event, actor=None, target=None, code=None):
    await db.execute(
        "insert into audit_logs(actor,event,target,code) values($1,$2,$3,$4)", actor, event, target, code
    )


async def settings(db, lock=False):
    return required(await db.fetchrow("select * from settings" + (" for update" if lock else "")))


async def history(db, table, limit, offset):
    if table not in HISTORY:
        raise ApiError(404, "threads_not_found", "지원하지 않는 목록입니다.")
    rows = await db.fetch(
        f"select * from {table} order by created_at desc,id desc limit $1 offset $2", limit + 1, offset
    )
    return {
        "items": [dict(r) for r in rows[:limit]],
        "next_offset": offset + limit if len(rows) > limit else None,
    }


async def enqueue(db, cfg, kind, *, actor=None, generation=None, post=None, draft=None, keyword=None):
    if not cfg.worker:
        raise ApiError(503, "threads_worker_disabled", "Threads 작업 실행 설정을 확인해 주세요.")
    # All producers serialize admission via the same account settings row.
    await settings(db, lock=True)
    if await db.fetchval("select count(*) from jobs where status=any($1)", BUSY) >= cfg.max_pending:
        raise ApiError(429, "threads_queue_full", "대기 중인 작업이 많습니다.")
    job = await db.fetchval(
        """insert into jobs(kind,actor,generation,post_id,draft_id,keyword)
                            values($1,$2,$3,$4,$5,$6) returning id""",
        kind,
        actor,
        generation,
        post,
        draft,
        keyword,
    )
    await audit(db, "enqueue_" + kind, actor, job)
    return {"job_id": job, "status": "queued", "job_type": kind}


async def reserve(db, category: str, maximum: int):
    if category not in ("analyses", "publications"):
        raise ValueError
    if maximum > 0 and await db.fetchval(
        f"""insert into usage(day,{category}) values({DAY},1)
        on conflict(account_id,day) do update set {category}=usage.{category}+1
        where usage.{category} < $1 returning {category}""",
        maximum,
    ):
        return
    raise ApiError(429, "threads_daily_limit", "일일 실행 한도에 도달했습니다.")


async def dashboard(db, days: int):
    counts = await db.fetchrow(
        f"""with cutoff as (select ({DAY} - ($1::int-1))::timestamp
        at time zone 'Asia/Seoul' as since)
        select (select coalesce(sum(found),0) from runs,cutoff where created_at>=since) searched,
        (select count(*) from posts,cutoff where created_at>=since) discovered,
        (select count(*) from analyses,cutoff where created_at>=since) analyzed,
        (select count(*) from analyses,cutoff where decision='candidate' and created_at>=since) candidates,
        (select count(*) from publications,cutoff where status='published' and published_at>=since) published,
        (select count(*) from jobs,cutoff where status='failed' and finished_at>=since) failed,
        (select count(*) from drafts where status='unreviewed') review_pending,
        (select count(*) from jobs where status='uncertain') uncertain,
        (select count(*) from jobs where status in ('queued','running')) pending""",
        days,
    )
    usage = await db.fetchrow(f"select analyses,publications from usage where day={DAY}")
    return {
        "days": days,
        "statistics": dict(counts),
        "usage_today": dict(usage or {"analyses": 0, "publications": 0}),
        "account": required(await db.fetchrow("select * from accounts")),
        "settings": await settings(db),
    }
