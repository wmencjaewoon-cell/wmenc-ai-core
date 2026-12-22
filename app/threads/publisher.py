"""Only this module issues external writes. An ambiguous publish never creates another container."""

from datetime import datetime, timezone

from app.errors import ApiError
from app.threads.analyzer import automatic, blocked, valid_comment
from app.threads.client import remote_id
from app.threads.repository import (
    DAY,
    audit,
    enqueue,
    required,
    reserve,
    role,
    settings,
)


def publication_enabled(cfg, automated):
    if not cfg.publish or (automated and not cfg.auto_publish):
        raise ApiError(403, "threads_publish_disabled", "서버에서 게시를 허용하지 않았습니다.")


async def queue_publication(db, cfg, draft, actor=None, generation=None):
    publication_enabled(cfg, generation is not None)
    if draft["status"] != "approved":
        raise ApiError(409, "threads_approval_required", "최신 초안을 먼저 승인해 주세요.")
    job = await enqueue(
        db, cfg, "publish", actor=actor, generation=generation, post=draft["post_id"], draft=draft["id"]
    )
    await db.execute("update drafts set status='queued' where id=$1", draft["id"])
    await db.execute(
        """insert into publications(id,post_id,draft_id,status)
                        values($1,$2,$3,'reserved')""",
        job["job_id"],
        draft["post_id"],
        draft["id"],
    )
    return job


async def guard(db, cfg, job):
    automated = job["generation"] is not None
    publication_enabled(cfg, automated)
    s = await settings(db, True)
    if not await db.fetchval("select connection_status in ('connected','expiring') from accounts"):
        raise ApiError(409, "threads_disconnected", "계정 연결을 확인해 주세요.")
    if automated:
        if not s["automation_enabled"] or s["generation"] != job["generation"] or s["mode"] != "auto":
            raise ApiError(409, "threads_stopped", "자동 게시가 중지되었습니다.")
    else:
        await role(db, job["actor"], "admin")
    data = required(
        await db.fetchrow(
            """select p.*,d.body as comment,d.approved_by,d.status,
            a.decision,a.prompt_version,pub.container_id,pub.status phase,pub.created_at reserved_at
            from posts p join drafts d on d.post_id=p.id join analyses a on a.id=d.analysis_id
            join publications pub on pub.draft_id=d.id and pub.id=$1
            where p.id=$2 and d.id=$3 for update of d,pub""",
            job["id"],
            job["post_id"],
            job["draft_id"],
        )
    )
    if data["status"] != "queued" or data["phase"] not in ("reserved", "creating"):
        raise ApiError(409, "threads_already_published", "게시 이력을 확인해 주세요.")
    if not automated:
        await role(db, data["approved_by"], "reviewer")
    if (
        not valid_comment(data["comment"])
        or blocked(data["body"])
        or data["decision"] == "skip"
        or data["retention_until"] <= datetime.now(timezone.utc)
        or (
            automated
            and (
                not automatic(data, data["comment"], data["decision"])
                or data["prompt_version"] != str(s["active_prompt_id"] or "interior-v1")
            )
        )
    ):
        raise ApiError(422, "threads_policy_rejected", "게시 정책을 통과하지 못했습니다.")
    if await db.fetchval(
        """select exists(select from publications r join posts p on r.post_id=p.id
            join drafts d on d.id=r.draft_id where r.status in ('published','uncertain','publishing')
            and r.created_at > now()-interval '7 days'
            and (lower(p.author)=lower($1) or lower(trim(d.body))=lower(trim($2))))""",
        data["author"],
        data["comment"],
    ):
        raise ApiError(409, "threads_duplicate_reply", "동일 작성자 또는 유사 댓글 이력을 검토해 주세요.")
    if (
        await db.fetchval(f"select coalesce((select publications from usage where day={DAY}),0)")
        >= s["daily_publish_limit"]
    ):
        raise ApiError(429, "threads_daily_limit", "일일 게시 한도에 도달했습니다.")
    return data, s


async def finish(db, job, status, *, reply=None, error=None):
    draft = {"published": "published", "failed": "unreviewed", "uncertain": "uncertain"}[status]
    await db.execute(
        """update publications set status=$2,reply_id=$3,error_code=$4,
        published_at=case when $2='published' then now() else null end where id=$1""",
        job["id"],
        status,
        reply,
        error,
    )
    await db.execute(
        """update drafts set status=$2,
           approved_by=case when $2='unreviewed' then null else approved_by end,
           approved_at=case when $2='unreviewed' then null else approved_at end where id=$1""",
        job["draft_id"],
        draft,
    )
    await db.execute(
        "update jobs set status=$2,error_code=$3,finished_at=now() where id=$1",
        job["id"],
        "completed" if status == "published" else status,
        error,
    )
    await audit(db, "publication_" + status, job["actor"], job["id"], error)


async def publish(db, account, job):
    cfg = account.cfg
    async with db.transaction():
        post, _ = await guard(db, cfg, job)
    token, own = await account.verify(db, publish=True)
    client = account.client
    container = post["container_id"]
    if not container:
        await client.preflight(token, post, own)
        async with db.transaction():
            post, _ = await guard(db, cfg, job)
            await db.execute("update publications set status='creating' where id=$1", job["id"])
        data = await client.request(
            "me/threads", token, post=True, media_type="TEXT", reply_to_id=post["remote_id"], text=post["comment"]
        )
        container = remote_id(data.get("id"))
        async with db.transaction():
            await db.execute("update publications set container_id=$2 where id=$1", job["id"], container)
            await db.execute(
                "update jobs set status='queued',due_at=now()+interval '30 seconds' where id=$1", job["id"]
            )
        return
    result = await client.request(remote_id(container), token, fields="status")
    if result.get("status") == "PUBLISHED":
        async with db.transaction():
            await finish(db, job, "published")
        return
    if result.get("status") == "IN_PROGRESS" and job["attempts"] < 6:
        await db.execute(
            "update jobs set status='queued',due_at=now()+interval '30 seconds' where id=$1", job["id"]
        )
        return
    if result.get("status") != "FINISHED":
        raise ApiError(409, "threads_container_unavailable", "게시 준비 상태를 확인해 주세요.")
    await client.preflight(token, post, own)
    async with db.transaction():
        post, s = await guard(db, cfg, job)
        await reserve(db, "publications", s["daily_publish_limit"])
        # Commit before dispatch. A lost response or restart must never resend this write.
        await db.execute("update publications set status='publishing' where id=$1", job["id"])
    data = await client.request("me/threads_publish", token, post=True, creation_id=container)
    reply = remote_id(data.get("id"))
    async with db.transaction():
        await finish(db, job, "published", reply=reply)


async def reconcile(db, account, job_id):
    job = required(
        await db.fetchrow(
            """select j.*,p.container_id from jobs j join publications p on j.id=p.id
                                  where j.id=$1 and j.status='uncertain'""",
            job_id,
        )
    )
    token, _ = await account.verify(db)
    result = await account.client.request(remote_id(job["container_id"]), token, fields="status")
    status = result.get("status")
    if status not in ("PUBLISHED", "ERROR", "EXPIRED"):
        raise ApiError(409, "threads_publish_uncertain", "게시 결과를 아직 확정할 수 없습니다.")
    async with db.transaction():
        if await db.fetchval("select status from jobs where id=$1 for update", job_id) != "uncertain":
            raise ApiError(409, "threads_conflict", "이미 확인한 작업입니다.")
        await finish(db, job, "published" if status == "PUBLISHED" else "failed")
    return {"status": status.lower()}
