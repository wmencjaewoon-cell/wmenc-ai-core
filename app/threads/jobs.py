"""Durable single-account work queue. Never use customer sessions for background jobs."""

import asyncio
import logging
from time import monotonic

import httpx

from app.errors import ApiError
from app.threads.account import Account
from app.threads.analyzer import analyze, automatic
from app.threads.client import MetaClient
from app.threads.publisher import finish, publish, queue_publication
from app.threads.repository import (
    DAY,
    Repository,
    audit,
    enqueue,
    required,
    reserve,
    role,
    settings,
)

log = logging.getLogger("app.operations")
AUTH_ERRORS = {
    "threads_token_expired",
    "threads_permission_missing",
    "threads_account_mismatch",
    "threads_token_invalid",
    "threads_refresh_early",
    "threads_token_write_failed",
}
RETRY = {"threads_unavailable", "threads_timeout", "threads_rate_limited", "ollama_timeout", "ollama_unavailable"}
LOCK = "hashtextextended('wm_threads:' || bound_account(),0)"


async def stop(db, reason=None, *, all_jobs=False):
    await settings(db, True)
    await db.execute(
        """update settings set automation_enabled=false,next_run_at=null,
                        generation=generation+1,paused_reason=$1""",
        reason,
    )
    rows = await db.fetch(
        """update jobs set status='cancelled',finished_at=now(),error_code='threads_stopped'
                           where (generation is not null or $1) and status='queued' returning *""",
        all_jobs,
    )
    for row in rows:
        if row["kind"] == "publish":
            await finish(db, row, "failed", error="threads_stopped")


async def account_error(db, code):
    async with db.transaction():
        await stop(db, code, all_jobs=True)
        await db.execute(
            """update accounts set last_error=$1,connection_status=$2 where
                         connection_status!='disconnected'""",
            code,
            "permission_missing" if code == "threads_permission_missing" else "expired",
        )
        await audit(db, "connection_error", code=code)


async def current(db, job, lock=False):
    s = await settings(db, lock)
    if await db.fetchval("select connection_status='disconnected' from accounts"):
        raise ApiError(409, "threads_disconnected", "계정을 먼저 확인해 주세요.")
    if job["generation"] is not None:
        if not s["automation_enabled"] or s["generation"] != job["generation"]:
            raise ApiError(409, "threads_stopped", "이전 자동화 작업입니다.")
    else:
        await role(db, job["actor"], "admin" if job["kind"] == "search" else "reviewer")
    return s


async def due_search(db, cfg):
    async with db.transaction():
        s = await settings(db, True)
        if not s["automation_enabled"] or not await db.fetchval("select next_run_at<=now() from settings"):
            return
        # Rotate keywords instead of multiplying calls by the size of the keyword list.
        item = await db.fetchrow("""select * from keywords where enabled
                     order by last_searched_at nulls first,created_at limit 1""")
        if not item:
            await stop(db, "threads_no_keywords")
            return
        await db.execute("""update settings set next_run_at=now()+search_interval_minutes*interval '1 minute'""")
        if not await db.fetchval(
            "select exists(select from jobs where kind='search' and status in ('queued','running'))"
        ):
            await enqueue(db, cfg, "search", generation=s["generation"], keyword=item["keyword"])
            await db.execute("update keywords set last_searched_at=now() where id=$1", item["id"])


async def search(db, account, job):
    s = await current(db, job)
    token, name = await account.verify(db)
    key = job["keyword"]
    items = await account.client.search(token, name, key, s["search_limit"])
    async with db.transaction():
        s = await current(db, job, True)
        queued = inserted = 0
        available = await db.fetchval(f"select coalesce((select analyses from usage where day={DAY}),0)")
        pending = await db.fetchval("""select count(*) from jobs where status in ('queued','running')
                                       and kind in ('analyze','regenerate')""")
        limit = min(s["max_analyses_per_run"], s["daily_analysis_limit"] - available - pending)
        for post in items:
            pid = await db.fetchval(
                """insert into posts(remote_id,author,body,posted_at,permalink,keywords)
                values($1,$2,$3,$4,$5,array[$6::text]) on conflict do nothing returning id""",
                post["remote_id"],
                post["author"],
                post["body"],
                post["posted_at"],
                post["permalink"],
                key,
            )
            if pid:
                inserted += 1
            else:
                pid = await db.fetchval(
                    """update posts set keywords=case when $2=any(keywords) then keywords
                      else array_append(keywords,$2) end where remote_id=$1 and retention_until>now()
                      returning id""",
                    post["remote_id"],
                    key,
                )
            if not pid or queued >= limit:
                continue
            if await db.fetchval(
                """select exists(select from jobs where post_id=$1 and status!='cancelled')
                                   or exists(select from analyses where post_id=$1)""",
                pid,
            ):
                continue
            try:
                await enqueue(
                    db, account.cfg, "analyze", actor=job["actor"], generation=job["generation"], post=pid
                )
                queued += 1
            except ApiError as e:
                if e.detail.code != "threads_queue_full":
                    raise
        await db.execute(
            "insert into runs(keyword,found,inserted,queued) values($1,$2,$3,$4)",
            key,
            len(items),
            inserted,
            queued,
        )
        await completed(db, job)


async def completed(db, job):
    await db.execute(
        "update jobs set status='completed',finished_at=now(),error_code=null where id=$1", job["id"]
    )
    await audit(db, "completed_" + job["kind"], job["actor"], job["id"])


async def draft_version(db, pid, aid, body, *, approved=False):
    old = await db.fetchrow("select * from drafts where post_id=$1 and status!='superseded' for update", pid)
    if old:
        if old["status"] in {"queued", "published", "uncertain"}:
            raise ApiError(409, "threads_conflict", "이미 게시 중이거나 게시된 글입니다.")
        await db.execute("update drafts set status='superseded' where id=$1", old["id"])
    return required(
        await db.fetchrow(
            """insert into drafts(post_id,analysis_id,body,revision,status,approved_at)
        values($1,$2,$3,$4,$5,case when $5='approved' then now() end) returning *""",
            pid,
            aid,
            body,
            old["revision"] + 1 if old else 1,
            "approved" if approved else "unreviewed",
        )
    )


class Service:
    def __init__(self, cfg, ollama, market):
        self.cfg, self.ollama, self.market = cfg, ollama, market
        self.repo = Repository(cfg)
        self.http = httpx.AsyncClient(trust_env=False, timeout=cfg.timeout, follow_redirects=False)
        self.account = Account(MetaClient(cfg, self.http))
        self.maintenance_at = 0.0
        self.last_error = None
        self.task = asyncio.create_task(self.run()) if cfg.worker else None

    async def aclose(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        await self.http.aclose()
        await self.repo.close()

    async def analyze_job(self, db, job):
        if self.market.active:
            raise ApiError(429, "chat_busy", "A/S 우선 처리 중입니다.")
        pid = job["post_id"]
        automatic_job = job["generation"] is not None
        post = required(await db.fetchrow("select * from posts where id=$1 and retention_until>now()", pid))
        previous = ""
        if job["draft_id"]:
            previous = required(
                await db.fetchrow(
                    """select body from drafts where id=$1 and post_id=$2
                and status='unreviewed'""",
                    job["draft_id"],
                    pid,
                )
            )["body"]
        async with db.transaction():
            s = await current(db, job, True)
            if job["kind"] == "analyze" and await db.fetchval(
                "select exists(select from analyses where post_id=$1)", pid
            ):
                raise ApiError(409, "threads_already_analyzed", "이미 분석했습니다.")
            await reserve(db, "analyses", s["daily_analysis_limit"])
            day = await db.fetchval(f"select {DAY}")
            prompt = await db.fetchrow("select * from prompts where id=$1", s["active_prompt_id"])
        version = str(s["active_prompt_id"] or "interior-v1")
        try:
            output, usage = await analyze(
                self.ollama, self.cfg, post["body"], prompt, self.cfg.idle if automatic_job else 0, previous
            )
        except ApiError as exc:
            if exc.detail.code == "chat_busy":
                await db.execute("update usage set analyses=greatest(0,analyses-1) where day=$1", day)
            raise
        async with db.transaction():
            s = await current(db, job, True)
            if job["draft_id"] and not await db.fetchval(
                "select exists(select from drafts where id=$1 and status='unreviewed')", job["draft_id"]
            ):
                raise ApiError(409, "threads_revision_conflict", "초안이 변경됐습니다.")
            aid = await db.fetchval(
                """insert into analyses(post_id,decision,summary,facts,missing_info,reason,
                model,prompt_version,input_tokens,output_tokens,elapsed_ms)
                values($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) returning id""",
                pid,
                output.decision,
                output.summary,
                output.facts,
                output.missing_info,
                output.reason,
                self.ollama.settings.ollama_model,
                version,
                usage.input_tokens,
                usage.output_tokens,
                usage.elapsed_ms,
            )
            await completed(db, job)
            if output.decision != "skip":
                auto = (
                    automatic_job
                    and s["mode"] == "auto"
                    and self.cfg.auto_publish
                    and self.cfg.publish
                    and str(s["active_prompt_id"] or "interior-v1") == version
                    and automatic(post, output.comment, output.decision)
                )
                draft = await draft_version(db, pid, aid, output.comment, approved=auto)
                if auto:
                    await queue_publication(db, self.cfg, draft, generation=s["generation"])
            elif job["draft_id"]:
                await db.execute("update drafts set status='rejected' where id=$1", job["draft_id"])

    async def fail(self, db, job, code):
        async with db.transaction():
            if job["kind"] == "publish":
                phase = await db.fetchval("select status from publications where id=$1 for update", job["id"])
                if phase in ("published", "uncertain", "failed"):
                    return
                await finish(db, job, "uncertain" if phase == "publishing" else "failed", error=code)
            elif code == "chat_busy" or (code in RETRY and job["attempts"] < 3):
                wait = (
                    15
                    if code == "chat_busy"
                    else (900 if code == "threads_rate_limited" else 60 * job["attempts"])
                )
                await db.execute(
                    """update jobs set status='queued',due_at=now()+$2*interval '1 second',
                    error_code=$3,attempts=attempts-$4 where id=$1""",
                    job["id"],
                    wait,
                    code,
                    int(code == "chat_busy"),
                )
            else:
                await db.execute(
                    "update jobs set status=$2,finished_at=now(),error_code=$3 where id=$1",
                    job["id"],
                    "cancelled" if code == "threads_stopped" else "failed",
                    code,
                )
            if code != "chat_busy":
                await audit(db, "job_error", job["actor"], job["id"], code)
        if code in AUTH_ERRORS:
            await account_error(db, code)

    async def maintenance(self, db):
        if self.maintenance_at > monotonic():
            return
        async with db.transaction():
            await db.execute("""update analyses set summary='',facts='{}',missing_info='{}',reason=''
                where post_id in (select id from posts where retention_until<=now() and body!='')""")
            await db.execute("""update drafts set body='' where post_id in
                (select id from posts where retention_until<=now() and body!='')""")
            await db.execute("""update posts set author='',body='',permalink=null,keywords='{}'
                where retention_until<=now() and body!=''""")
        if await db.fetchval("""select connection_status in ('connected','expiring') from accounts"""):
            try:
                await self.account.verify(db, auto=True)
            except ApiError as e:
                if e.detail.code in AUTH_ERRORS:
                    await account_error(db, e.detail.code)
                self.maintenance_at = monotonic() + 900
                raise
        self.maintenance_at = monotonic() + 21600

    async def tick(self, db):
        # The session advisory lock guarantees an earlier worker no longer owns these rows.
        for previous in await db.fetch("select * from jobs where status='running'"):
            await self.fail(db, previous, "threads_unavailable")
        await self.maintenance(db)
        try:
            await due_search(db, self.cfg)
        except ApiError as exc:
            if exc.detail.code != "threads_queue_full":
                raise
        job = await db.fetchrow("""update jobs set status='running',attempts=attempts+1 where id=(
            select id from jobs where status='queued' and due_at<=now()
            order by (actor is not null) desc, (kind='publish') desc, due_at,created_at
            limit 1 for update skip locked) returning *""")
        if not job:
            return False
        try:
            async with asyncio.timeout(180):
                if job["kind"] == "search":
                    await search(db, self.account, job)
                elif job["kind"] == "publish":
                    await publish(db, self.account, job)
                else:
                    await self.analyze_job(db, job)
        except ApiError as e:
            await self.fail(db, job, e.detail.code)
        except Exception as e:  # noqa: BLE001 - isolate jobs and omit provider response bodies
            log.warning("threads_job_failed type=%s", type(e).__name__)
            await self.fail(db, job, "threads_job_failed")
        return True

    async def run(self):
        while True:
            delay = 5
            try:
                async with self.repo.connect() as db:
                    if await db.fetchval(f"select pg_try_advisory_lock({LOCK})"):
                        try:
                            if await self.tick(db):
                                delay = 1
                            self.last_error = None
                        finally:
                            await db.execute(f"select pg_advisory_unlock({LOCK})")
            except Exception as exc:  # noqa: BLE001 - keep unrelated Core routes running
                self.last_error = exc.detail.code if isinstance(exc, ApiError) else "threads_worker_error"
                log.warning("threads_worker_paused code=%s", self.last_error)
                delay = 30
            await asyncio.sleep(delay)
