"""Supabase-authenticated management endpoints. Only the state-bound OAuth return is public."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.errors import ApiError
from app.threads.analyzer import analyze, blocked, valid_comment
from app.threads.jobs import AUTH_ERRORS, Service, account_error, draft_version, stop
from app.threads.publisher import publication_enabled, queue_publication, reconcile
from app.threads.repository import (
    audit,
    dashboard,
    enqueue,
    history,
    required,
    reserve,
    role,
    settings,
)
from app.web_api import WebUser

PREFIX = "/api/v1/web/threads"
router = APIRouter(prefix=PREFIX, tags=["Threads 관리"])


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @model_validator(mode="after")
    def ensure_values(self):
        if not self.model_fields_set or any(getattr(self, k) is None for k in self.model_fields_set):
            raise ValueError("유효한 변경 값을 지정해 주세요.")
        return self


class Member(Input):
    role: Literal["viewer", "reviewer", "admin"]


class AddMember(Member):
    user_id: UUID


class Keyword(Input):
    keyword: str = Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f]+$")


class ChangeKeyword(Input):
    keyword: str | None = Field(None, min_length=1, max_length=80, pattern=r"^[^\x00-\x1f]+$")
    enabled: bool | None = None


class Preferences(Input):
    mode: Literal["semi_auto", "auto"] | None = None
    search_interval_minutes: int | None = Field(None, ge=15, le=1440)
    search_limit: int | None = Field(None, ge=1, le=50)
    max_analyses_per_run: int | None = Field(None, ge=1, le=20)
    daily_analysis_limit: int | None = Field(None, ge=0, le=500)
    daily_publish_limit: int | None = Field(None, ge=0, le=100)


class DraftChange(Input):
    body: str = Field(min_length=10, max_length=500)


class Prompt(Input):
    instructions: str = Field(min_length=1, max_length=600)
    tone: str = Field(min_length=1, max_length=100)


class Preview(Prompt):
    text: str = Field(min_length=1, max_length=1600)


@dataclass
class Access:
    service: Service
    db: asyncpg.Connection
    actor: UUID
    permission: str


def service(request: Request) -> Service:
    result = getattr(request.app.state, "threads", None)
    if not result:
        raise ApiError(404, "threads_disabled", "Threads 기능이 비활성화되어 있습니다.")
    return result


def access(minimum):
    async def check(user: WebUser, svc: Annotated[Service, Depends(service)]) -> AsyncIterator[Access]:
        async with svc.repo.connect() as db:
            permission = await role(db, user.user_id, minimum)
            yield Access(svc, db, user.user_id, permission)

    return Depends(check)


Viewer = Annotated[Access, access("viewer")]
Reviewer = Annotated[Access, access("reviewer")]
Admin = Annotated[Access, access("admin")]
Owner = Annotated[Access, access("owner")]


@router.get("/me")
async def me(a: Viewer):
    return {"role": a.permission, "account_id": a.service.cfg.account}


@router.get("/members")
async def members(a: Owner):
    return [dict(r) for r in await a.db.fetch("select user_id,role from members order by role,user_id")]


@router.post("/members", status_code=201)
async def add_member(body: AddMember, a: Owner):
    async with a.db.transaction():
        await a.db.execute("insert into members(user_id,role) values($1,$2)", body.user_id, body.role)
        await audit(a.db, "member_added", a.actor, body.user_id, body.role)
    return body


@router.patch("/members/{user_id}")
async def update_member(user_id: UUID, body: Member, a: Owner):
    async with a.db.transaction():
        row = required(
            await a.db.fetchrow(
                """update members set role=$2 where user_id=$1 and role!='owner'
                                          returning user_id,role""",
                user_id,
                body.role,
            )
        )
        await audit(a.db, "member_updated", a.actor, user_id, body.role)
        return row


@router.delete("/members/{user_id}")
async def delete_member(user_id: UUID, a: Owner):
    async with a.db.transaction():
        required(
            await a.db.fetchrow(
                "delete from members where user_id=$1 and role!='owner' returning user_id", user_id
            )
        )
        await audit(a.db, "member_deleted", a.actor, user_id)
        return {"deleted": True}


@router.get("/account")
async def account(a: Viewer):
    return required(await a.db.fetchrow("select * from accounts"))


@router.post("/account/connect")
async def connect(a: Owner):
    await audit(a.db, "oauth_start", a.actor)
    return a.service.account.begin(a.actor)


@router.get("/oauth/callback", response_class=PlainTextResponse)
async def callback(request: Request):
    query = request.query_params
    if (
        len(query.getlist("state")) != 1
        or len(query.getlist("code")) != 1
        or len(query["state"]) > 100
        or len(query["code"]) > 4096
        or "error" in query
    ):
        raise ApiError(400, "threads_oauth_invalid", "계정 연결을 다시 시작해 주세요.")
    service(request).account.callback(query["state"], query["code"])
    return PlainTextResponse(
        "승인 코드를 받았습니다. 관리 화면으로 돌아가 연결을 완료해 주세요.",
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'",
        },
    )


@router.post("/account/{action}")
async def connection(action: Literal["complete", "verify", "refresh", "disconnect"], a: Owner):
    db, svc = a.db, a.service
    if action == "disconnect":
        async with svc.account.lock, db.transaction():
            await stop(db, "threads_disconnected", all_jobs=True)
            svc.account.pending.clear()
            await db.execute("update accounts set connection_status='disconnected',scopes='{}',expires_at=null")
            await audit(db, "disconnect", a.actor)
    else:
        try:
            await svc.account.verify(
                db,
                actor=a.actor if action == "complete" else None,
                refresh=action == "refresh",
                connect=action in ("verify", "complete"),
            )
        except ApiError as exc:
            if exc.detail.code in AUTH_ERRORS:
                await account_error(db, exc.detail.code)
            raise
        await audit(db, "account_" + action, a.actor)
    return await account(a)


@router.get("/keywords")
async def keywords(a: Viewer):
    return [dict(row) for row in await a.db.fetch("select * from keywords order by created_at")]


@router.post("/keywords", status_code=201)
async def add_keyword(body: Keyword, a: Admin):
    async with a.db.transaction():
        row = required(await a.db.fetchrow("insert into keywords(keyword) values($1) returning *", body.keyword))
        await audit(a.db, "keyword_added", a.actor, row["id"])
        return row


@router.patch("/keywords/{item_id}")
async def edit_keyword(item_id: UUID, body: ChangeKeyword, a: Admin):
    async with a.db.transaction():
        row = required(
            await a.db.fetchrow(
                """update keywords set keyword=coalesce($2,keyword),
              enabled=coalesce($3,enabled) where id=$1 returning *""",
                item_id,
                body.keyword,
                body.enabled,
            )
        )
        await audit(a.db, "keyword_edited", a.actor, item_id)
        return row


@router.delete("/keywords/{item_id}")
async def remove_keyword(item_id: UUID, a: Admin):
    async with a.db.transaction():
        required(await a.db.fetchrow("delete from keywords where id=$1 returning id", item_id))
        await audit(a.db, "keyword_deleted", a.actor, item_id)
        return {"deleted": True}


@router.get("/settings")
async def get_settings(a: Viewer):
    return await settings(a.db)


@router.patch("/settings")
async def change_settings(body: Preferences, a: Admin):
    async with a.db.transaction():
        s = await settings(a.db, True)
        if body.mode and body.mode != s["mode"]:
            if body.mode == "auto":
                publication_enabled(a.service.cfg, True)
            await stop(a.db, "mode_changed")
        changes = body.model_dump(exclude_unset=True)
        columns = ",".join(f"{name}=${i}" for i, name in enumerate(changes, 1))
        await a.db.execute("update settings set " + columns, *changes.values())
        await audit(a.db, "settings_updated", a.actor, code=body.mode)
        return await settings(a.db)


@router.get("/automation/status")
async def status(a: Viewer):
    cfg, s = a.service.cfg, await settings(a.db)
    state = "running" if s["automation_enabled"] else "paused" if s["paused_reason"] else "stopped"
    if a.service.last_error or (not cfg.worker and s["automation_enabled"]):
        state = "error"
    return {
        "status": state,
        "worker_enabled": cfg.worker,
        "publish_enabled": cfg.publish,
        "auto_publish_enabled": cfg.auto_publish,
        "last_error": a.service.last_error,
        **s,
    }


@router.post("/automation/run", status_code=202)
async def run_once(a: Admin):
    async with a.db.transaction():
        await settings(a.db, True)
        item = required(
            await a.db.fetchrow("""select id,keyword from keywords where enabled
                        order by last_searched_at nulls first,created_at limit 1""")
        )
        await a.db.execute("update keywords set last_searched_at=now() where id=$1", item["id"])
        return await enqueue(a.db, a.service.cfg, "search", actor=a.actor, keyword=item["keyword"])


@router.post("/automation/{action}")
async def automation(action: Literal["start", "stop"], a: Admin):
    async with a.db.transaction():
        s = await settings(a.db, True)
        if action == "stop":
            await stop(a.db)
        else:
            if not a.service.cfg.worker:
                raise ApiError(503, "threads_worker_disabled", "작업 실행을 허용해 주세요.")
            if s["mode"] == "auto":
                publication_enabled(a.service.cfg, True)
            if not await a.db.fetchval("select exists(select from keywords where enabled)"):
                raise ApiError(409, "threads_no_keywords", "키워드를 등록해 주세요.")
            if not await a.db.fetchval("select connection_status in ('connected','expiring') from accounts"):
                raise ApiError(409, "threads_disconnected", "계정을 먼저 확인해 주세요.")
            await a.db.execute("""update settings set automation_enabled=true,paused_reason=null,
                    next_run_at=coalesce(next_run_at,now())""")
        await audit(a.db, "automation_" + action, a.actor)
        return await status(a)


@router.post("/search", status_code=202)
async def search(body: Keyword, a: Admin):
    async with a.db.transaction():
        return await enqueue(a.db, a.service.cfg, "search", keyword=body.keyword, actor=a.actor)


@router.post("/posts/{item_id}/analyze", status_code=202)
async def analyze_post(item_id: UUID, a: Reviewer):
    async with a.db.transaction():
        await settings(a.db, True)
        required(await a.db.fetchrow("select id from posts where id=$1 and retention_until>now()", item_id))
        if await a.db.fetchval("select exists(select from analyses where post_id=$1)", item_id):
            raise ApiError(409, "threads_already_analyzed", "이미 분석했습니다.")
        return await enqueue(a.db, a.service.cfg, "analyze", actor=a.actor, post=item_id)


async def draft(db, item_id):
    await settings(db, True)
    result = required(
        await db.fetchrow(
            """select d.*,p.body original from drafts d join posts p on p.id=d.post_id
                                   where d.id=$1 and p.retention_until>now() for update of d""",
            item_id,
        )
    )
    if result["status"] not in ("unreviewed", "approved"):
        raise ApiError(409, "threads_revision_conflict", "편집 가능한 최신 초안이 아닙니다.")
    if blocked(result["original"]):
        raise ApiError(422, "threads_policy_rejected", "댓글 제외 대상입니다.")
    return result


@router.patch("/drafts/{item_id}")
async def edit_draft(item_id: UUID, body: DraftChange, a: Reviewer):
    async with a.db.transaction():
        row = await draft(a.db, item_id)
        if not valid_comment(body.body):
            raise ApiError(422, "threads_policy_rejected", "회사 표시 및 허용 표현을 확인해 주세요.")
        result = await draft_version(a.db, row["post_id"], row["analysis_id"], body.body)
        await audit(a.db, "edit", a.actor, result["id"])
        return result


@router.post("/drafts/{item_id}/publish", status_code=202)
async def submit(item_id: UUID, a: Admin):
    async with a.db.transaction():
        row = await draft(a.db, item_id)
        return await queue_publication(a.db, a.service.cfg, row, actor=a.actor)


@router.post("/drafts/{item_id}/regenerate", status_code=202)
async def regenerate(item_id: UUID, a: Reviewer):
    async with a.db.transaction():
        row = await draft(a.db, item_id)
        await a.db.execute(
            "update drafts set status='unreviewed',approved_by=null,approved_at=null where id=$1", item_id
        )
        return await enqueue(a.db, a.service.cfg, "regenerate", actor=a.actor, post=row["post_id"], draft=item_id)


@router.post("/drafts/{item_id}/{action}")
async def review(item_id: UUID, action: Literal["approve", "reject"], a: Reviewer):
    async with a.db.transaction():
        row = await draft(a.db, item_id)
        approve = action == "approve"
        if approve and not valid_comment(row["body"]):
            raise ApiError(422, "threads_policy_rejected", "유효한 댓글 초안을 먼저 작성해 주세요.")
        result = required(
            await a.db.fetchrow(
                """update drafts set status=$2, approved_by=$3,
            approved_at=case when $2='approved' then now() end where id=$1 returning *""",
                item_id,
                "approved" if approve else "rejected",
                a.actor if approve else None,
            )
        )
        await audit(a.db, action, a.actor, item_id)
        return result


@router.post("/jobs/{item_id}/reconcile")
async def check_publication(item_id: UUID, a: Admin):
    await audit(a.db, "reconcile", a.actor, item_id)
    return await reconcile(a.db, a.service.account, item_id)


@router.post("/jobs/{item_id}/retry", status_code=202)
async def retry(item_id: UUID, a: Admin):
    async with a.db.transaction():
        job = required(await a.db.fetchrow("select * from jobs where id=$1 for update", item_id))
        if job["status"] != "failed" or job["kind"] == "publish":
            raise ApiError(409, "threads_retry_forbidden", "재실행할 수 없는 작업입니다.")
        return await enqueue(
            a.db,
            a.service.cfg,
            job["kind"],
            actor=a.actor,
            post=job["post_id"],
            draft=job["draft_id"],
            keyword=job["keyword"],
        )


@router.post("/prompts", status_code=201)
async def add_prompt(body: Prompt, a: Admin):
    async with a.db.transaction():
        row = required(
            await a.db.fetchrow(
                """insert into prompts(instructions,tone,created_by)
                           values($1,$2,$3) returning *""",
                body.instructions,
                body.tone,
                a.actor,
            )
        )
        await audit(a.db, "prompt_added", a.actor, row["id"])
        return row


@router.post("/prompts/test")
async def test_prompt(body: Preview, a: Admin):
    if a.service.market.active:
        raise ApiError(429, "chat_busy", "A/S 우선 처리 중입니다.")
    async with a.db.transaction():
        s = await settings(a.db, True)
        await reserve(a.db, "analyses", s["daily_analysis_limit"])
        await audit(a.db, "prompt_test", a.actor)
    result, usage = await analyze(a.service.ollama, a.service.cfg, body.text, body.model_dump(), 0)
    return {"analysis": result, "elapsed_ms": usage.elapsed_ms, "published": False}


@router.post("/prompts/{item_id}/activate")
async def activate(item_id: UUID, a: Admin):
    async with a.db.transaction():
        await stop(a.db, "prompt_changed")
        await a.db.execute("update settings set active_prompt_id=$1", item_id)
        await audit(a.db, "prompt_activated", a.actor, item_id)
        return await settings(a.db)


@router.get("/dashboard")
async def overview(a: Viewer):
    return await dashboard(a.db, 1)


@router.get("/statistics")
async def statistics(a: Viewer, days: int = Query(7, ge=1, le=365)):
    return await dashboard(a.db, days)


@router.get("/{table}")
async def listing(
    table: Literal["posts", "analyses", "drafts", "publications", "jobs", "runs", "logs", "prompts"],
    a: Viewer,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=100000),
):
    return await history(a.db, "audit_logs" if table == "logs" else table, limit, offset)


@router.get("/{table}/{item_id}")
async def detail(table: Literal["posts", "analyses", "drafts", "publications", "jobs"], item_id: UUID, a: Viewer):
    return required(await a.db.fetchrow(f"select * from {table} where id=$1", item_id))
