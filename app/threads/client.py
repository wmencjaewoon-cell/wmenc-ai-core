"""Narrow Meta transport. No user URLs, redirects, response bodies or token-bearing errors."""

from datetime import datetime
from urllib.parse import urlsplit

import httpx

from app.errors import ApiError
from app.threads.config import ThreadsSettings

SEARCH = {"threads_basic", "threads_keyword_search"}
PUBLISH = SEARCH | {"threads_content_publish", "threads_manage_replies", "threads_read_replies"}
FIELDS = "id,text,username,timestamp,permalink"


def remote_id(value: object) -> str:
    text = str(value)
    if not (text.isascii() and text.isdigit() and 0 < len(text) <= 50):
        raise ApiError(502, "threads_invalid_response", "Threads ID를 확인할 수 없습니다.")
    return text


def link(value: object) -> str | None:
    if isinstance(value, str):
        try:
            url = urlsplit(value)
            if url.scheme == "https" and url.netloc in {
                "threads.net",
                "threads.com",
                "www.threads.net",
                "www.threads.com",
            }:
                return url._replace(query="", fragment="").geturl()
        except ValueError:
            pass
    return None


def parse_post(item: dict, own: str) -> dict | None:
    try:
        author, body = item["username"].strip(), item["text"].strip()
        date = datetime.fromisoformat(item["timestamp"])
        if (
            not author
            or author.casefold() == own.casefold()
            or not body
            or len(body) > 5000
            or date.tzinfo is None
            or "\x00" in body + author
        ):
            return None
        return dict(
            remote_id=remote_id(item["id"]),
            author=author,
            body=body,
            posted_at=date,
            permalink=link(item.get("permalink")),
        )
    except (KeyError, AttributeError, ValueError, TypeError, ApiError):
        return None


class MetaClient:
    def __init__(self, cfg: ThreadsSettings, http: httpx.AsyncClient) -> None:
        self.cfg = cfg
        self.http = http

    async def request(self, path: str, token: str = "", *, post=False, oauth=False, **params) -> dict:
        prefix = "" if oauth else self.cfg.version + "/"
        url = "https://graph.threads.com/" + prefix + path
        headers = {"Authorization": "Bearer " + token} if token else {}
        try:
            response = await self.http.request(
                "POST" if post else "GET",
                url,
                headers=headers,
                follow_redirects=False,
                **({"data": params} if post else {"params": params}),
            )
        except httpx.TimeoutException:
            raise ApiError(504, "threads_timeout", "Threads 응답 시간이 초과됐습니다.") from None
        except (httpx.HTTPError, ValueError):
            raise ApiError(503, "threads_unavailable", "Threads 연결을 확인해 주세요.") from None
        try:
            data = response.json()
        except (ValueError, RecursionError):
            data = None
        if response.is_success and isinstance(data, dict) and "error" not in data and "error_type" not in data:
            return data
        error = data.get("error") if isinstance(data, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        if response.status_code == 429 or code in (4, 17, 32, 613):
            raise ApiError(503, "threads_rate_limited", "Meta API 사용 한도에 도달했습니다.")
        if response.status_code == 401 or code == 190:
            raise ApiError(503, "threads_token_expired", "계정을 다시 연결해 주세요.")
        if response.status_code == 403 or code in (10, 200):
            raise ApiError(503, "threads_permission_missing", "Meta 앱 권한을 확인해 주세요.")
        if response.status_code >= 500:
            raise ApiError(503, "threads_unavailable", "Meta 서비스가 응답하지 않습니다.")
        raise ApiError(502, "threads_invalid_response", "Meta 요청이 거절되었거나 응답을 확인할 수 없습니다.")

    async def identity(self, token: str, required: set[str]) -> tuple[str, list[str], int]:
        profile = await self.request("me", token, fields="id,username")
        info = (await self.request("debug_token", token, input_token=token)).get("data")
        if not isinstance(info, dict) or info.get("is_valid") is not True:
            raise ApiError(503, "threads_token_expired", "계정을 다시 연결해 주세요.")
        if (
            str(profile.get("id")) != self.cfg.account
            or str(info.get("user_id")) != self.cfg.account
            or not isinstance(profile.get("username"), str)
            or not profile["username"]
            or (self.cfg.app_id and str(info.get("app_id")) != self.cfg.app_id)
        ):
            raise ApiError(403, "threads_account_mismatch", "승인된 앱과 계정을 확인해 주세요.")
        scopes = info.get("scopes")
        if (
            not isinstance(scopes, list)
            or not all(isinstance(s, str) for s in scopes)
            or not required.issubset(scopes)
        ):
            raise ApiError(503, "threads_permission_missing", "필요한 Meta 권한이 없습니다.")
        return profile["username"], scopes, int(info.get("expires_at") or 0)

    async def search(self, token: str, own: str, keyword: str, limit: int) -> list[dict]:
        result = await self.request(
            "keyword_search",
            token,
            q=keyword,
            search_type="RECENT",
            search_mode="KEYWORD",
            fields=FIELDS,
            limit=limit,
        )
        if not isinstance(result.get("data"), list):
            raise ApiError(502, "threads_invalid_response", "검색 결과를 확인할 수 없습니다.")
        posts = {}
        for raw in result["data"][:limit]:
            if post := parse_post(raw, own):
                posts[post["remote_id"]] = post
        return list(posts.values())

    async def preflight(self, token: str, post: dict, own: str) -> None:
        remote = remote_id(post["remote_id"])
        latest = await self.request(remote, token, fields=FIELDS + ",has_replies")
        current = parse_post(latest, own)
        if not current or any(current[k] != post[k] for k in ("remote_id", "author", "body")):
            raise ApiError(409, "threads_post_changed", "원문 변경 또는 삭제 여부를 확인해 주세요.")
        if latest.get("has_replies") is not False:
            replies = await self.request(
                remote + "/replies", token, fields="id,username,is_reply_owned_by_me", limit=50
            )
            if (
                not replies.get("data")
                or replies.get("paging", {}).get("next")
                or any(
                    not isinstance(r, dict)
                    or r.get("is_reply_owned_by_me") is not False
                    or str(r.get("username", "")).casefold() == own.casefold()
                    for r in replies["data"]
                )
            ):
                raise ApiError(409, "threads_reply_unverified", "기존 답글 유무를 확인해 주세요.")
        result = await self.request("me/threads_publishing_limit", token, fields="reply_quota_usage,reply_config")
        try:
            item = result["data"][0]
            if 0 <= int(item["reply_quota_usage"]) < int(item["reply_config"]["quota_total"]):
                return
        except (TypeError, KeyError, IndexError, ValueError):
            pass
        raise ApiError(503, "threads_quota_unverified", "답글 게시 한도를 확인해 주세요.")
