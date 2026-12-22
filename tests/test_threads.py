import asyncio
import ssl
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import certifi
import httpx
from pydantic import ValidationError

from app.config import Settings
from app.errors import ApiError
from app.model_scheduler import ModelScheduler
from app.ollama import OllamaClient
from app.schemas import ChatMessage, ChatRequest
from app.threads.account import Account
from app.threads.analyzer import analyze, automatic, blocked, valid_comment
from app.threads.api import Preferences
from app.threads.client import PUBLISH, MetaClient, parse_post
from app.threads.config import ThreadsSettings
from app.threads.publisher import publication_enabled
from app.threads.repository import Repository

TEXT = "아파트 주방 인테리어 업체 추천 부탁드립니다."
COMMENT = "우명건축입니다. 동선과 주방 수납 공간도 확인해 보세요."


class ThreadsDatabaseTLSTests(unittest.IsolatedAsyncioTestCase):
    def repository(self, **kwargs):
        return Repository(ThreadsSettings(
            account="123", dsn="postgresql://wm_threads_runtime@db.example.test/postgres", **kwargs
        ))

    async def test_custom_ca_is_added_to_threads_pool_only(self):
        repo = self.repository(WM_AI_THREADS_SSL_CA_FILE=certifi.where())
        self.assertEqual(repo.cfg.ssl_ca_file, Path(certifi.where()))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with (
            patch("app.threads.repository.ssl.create_default_context", return_value=context) as factory,
            patch("app.threads.repository.asyncpg.create_pool", new_callable=AsyncMock) as create_pool,
        ):
            await repo._open()
            await repo._open()
        factory.assert_called_once_with()
        create_pool.assert_awaited_once()
        self.assertIs(create_pool.await_args.kwargs["ssl"], context)
        self.assertGreater(context.cert_store_stats()["x509_ca"], 0)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    async def test_missing_or_blank_setting_uses_default_context(self):
        for kwargs in ({}, {"WM_AI_THREADS_SSL_CA_FILE": ""}, {"WM_AI_THREADS_SSL_CA_FILE": "   "}):
            repo = self.repository(**kwargs)
            with (
                patch("app.threads.repository.ssl.create_default_context") as factory,
                patch("app.threads.repository.asyncpg.create_pool", new_callable=AsyncMock) as create_pool,
            ):
                await repo._open()
            factory.assert_called_once_with()
            factory.return_value.load_verify_locations.assert_not_called()
            self.assertIs(create_pool.await_args.kwargs["ssl"], factory.return_value)

    async def test_invalid_ca_never_opens_database_or_exposes_path(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "invalid.crt"
            for contents in (None, "invalid PEM"):
                if contents:
                    path.write_text(contents, encoding="ascii")
                repo = self.repository(WM_AI_THREADS_SSL_CA_FILE=str(path))
                with patch("app.threads.repository.asyncpg.create_pool", new_callable=AsyncMock) as create_pool:
                    with self.assertRaises(ApiError) as error:
                        await repo._open()
                self.assertEqual(error.exception.detail.code, "threads_db_ca_invalid")
                self.assertNotIn(str(path), str(error.exception))
                create_pool.assert_not_awaited()


class ThreadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.cfg = ThreadsSettings(
            account="123",
            dsn="unused",
            token_file=Path(directory) / "test.json",
            app_id="90",
            secret="test-secret",
            redirect="https://test.invalid/api/v1/web/threads/oauth/callback",
        )

    async def account(self, handler):
        http = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        return Account(MetaClient(self.cfg, http))

    def test_closed_by_default(self):
        self.assertIsNone(Settings().threads)
        for auto in (True, False):
            with self.assertRaises(ApiError):
                publication_enabled(self.cfg, auto)
        self.cfg.publish = True
        publication_enabled(self.cfg, False)
        with self.assertRaises(ApiError):
            publication_enabled(self.cfg, True)

    def test_reject_invalid_settings(self):
        for args in (
            {"daily_publish_limit": -1},
            {"mode": "manual"},
            {"search_interval_minutes": 1},
            {"daily_analysis_limit": None},
            {"enabled": True},
            {},
        ):
            with self.assertRaises(ValidationError):
                Preferences(**args)

    def test_post_policy(self):
        for text in ("업체 홍보 사절", "광고 댓글 달지 마세요", "전화 010-1234-5678", "인테리어 소송"):
            self.assertTrue(blocked(text))
        for text in ("상담받아요!", "우명건축입니다. 무조건 안전합니다.", "우명건축입니다. 100만원이면 돼요."):
            self.assertFalse(valid_comment(text))
        self.assertTrue(valid_comment(COMMENT))
        post = {"body": TEXT, "posted_at": datetime.now(timezone.utc)}
        self.assertTrue(automatic(post, COMMENT, "candidate"))
        self.assertFalse(automatic(post, COMMENT, "review"))
        self.assertFalse(automatic({**post, "body": "인테리어 고민 중"}, COMMENT, "candidate"))
        post["posted_at"] -= timedelta(days=2)
        self.assertFalse(automatic(post, COMMENT, "candidate"))

    def test_exclude_own_or_invalid_post(self):
        data = {
            "id": "456",
            "username": "owner",
            "timestamp": "2026-12-01T00:01:00Z",
            "text": "post",
            "permalink": "https://invalid.example/?token=secret",
        }
        self.assertIsNone(parse_post(data, "OWNER"))
        self.assertIsNone(parse_post({**data, "id": "../test"}, "other"))
        self.assertIsNone(parse_post(data, "other")["permalink"])

    async def test_token_validation_and_rotation(self):
        def handler(req):
            if req.url.path.endswith("refresh_access_token"):
                return httpx.Response(200, json={"access_token": "new", "expires_in": 5184000})
            if req.url.path.endswith("debug_token"):
                return httpx.Response(
                    200,
                    json={"data": {"is_valid": True, "app_id": "90", "user_id": "123", "scopes": list(PUBLISH)}},
                )
            return httpx.Response(200, json={"id": "123", "username": "ok"})

        account = await self.account(handler)
        db = AsyncMock()
        now = int(time.time())
        data = {
            "token_kind": "long_lived",
            "user_id": "123",
            "access_token": "old",
            "expires_at": now + 500,
            "obtained_at": now - 10,
        }
        for changes in ({"user_id": "9"}, {"token_kind": "short"}, {"expires_at": now - 1}):
            account.save({**data, **changes})
            with self.assertRaises(ApiError):
                account.read()
        account.save(data)
        with self.assertRaises(ApiError):
            await account.verify(db, refresh=True)
        self.assertEqual(account.read()["access_token"], "old")
        account.save({**data, "obtained_at": now - 100000})
        await account.verify(db, auto=True)
        self.assertEqual(account.read()["access_token"], "new")

    async def test_token_mismatch_never_overwrites(self):
        account = await self.account(
            lambda req: httpx.Response(
                200, json={"id": "999", "data": {"is_valid": True, "app_id": "90", "user_id": "999"}}
            )
        )
        account.save(
            {
                "token_kind": "long_lived",
                "user_id": "123",
                "access_token": "old",
                "expires_at": int(time.time()) + 500,
                "obtained_at": int(time.time()) - 100000,
            }
        )
        with self.assertRaises(ApiError):
            await account.verify(AsyncMock(), refresh=True)
        self.assertEqual(account.read()["access_token"], "old")

    async def test_oauth_is_single_use_and_bound_to_administrator(self):
        hits = []

        def raw(req):
            hits.append(req.url.path)
            if req.url.path == "/oauth/access_token":
                return httpx.Response(200, json={"user_id": "123", "access_token": "short"})
            return httpx.Response(200, json={"access_token": "long", "expires_in": 500})

        account = await self.account(raw)
        user = uuid4()
        result = account.begin(user)
        self.assertNotIn("test-secret", str(result))
        state = parse_qs(urlsplit(result["authorization_url"]).query)["state"][0]
        with self.assertRaises(ApiError):
            account.callback("wrong", "no")
        account.callback(state, "temporary")
        with self.assertRaises(ApiError):
            account.callback(state, "replay")
        with self.assertRaises(ApiError):
            await account.exchange(uuid4())
        await account.exchange(user)
        with self.assertRaises(ApiError):
            await account.exchange(user)
        self.assertEqual(len(hits), 2)

    async def test_provider_errors_are_sanitized(self):
        for status, code, expected in (
            (400, 190, "threads_token_expired"),
            (403, 10, "threads_permission_missing"),
            (429, 4, "threads_rate_limited"),
            (500, 2, "threads_unavailable"),
        ):
            account = await self.account(
                lambda req: httpx.Response(status, json={"error": {"code": code, "message": "secret"}})
            )
            with self.assertRaises(ApiError) as ctx:
                await account.client.request("me", "token-marker")
            self.assertEqual(ctx.exception.detail.code, expected)
            self.assertNotIn("secret", str(ctx.exception))

    async def test_analyze_avoids_model_for_blocked(self):
        result, usage = await analyze(None, self.cfg, "업체 광고 거절합니다", None, 0)
        self.assertEqual((result.decision, usage.calls), ("skip", 0))

    async def test_model_rejects_truncated_and_invalid_output(self):
        ollama = AsyncMock()
        ollama.scheduler = ModelScheduler()
        for reason, content in (("length", "{}"), ("stop", "invalid")):
            result = ollama.structured.return_value
            result.done_reason, result.message.content = reason, content
            with self.assertRaises(ApiError):
                await analyze(ollama, self.cfg, TEXT, None, 0)

    async def test_real_slot_preempts_background_and_releases(self):
        client = OllamaClient(Settings(OLLAMA_BASE_URL="http://ollama.test"))
        self.addAsyncCleanup(client.aclose)
        started = asyncio.Event()

        async def respond(req):
            if not started.is_set():
                started.set()
                await asyncio.Event().wait()
            return httpx.Response(
                200,
                json={
                    "model": "sample",
                    "done": True,
                    "message": {"role": "assistant", "content": "ok"},
                    "done_reason": "stop",
                },
            )

        await client._http.aclose()
        client._http = httpx.AsyncClient(base_url="http://ollama.test", transport=httpx.MockTransport(respond))
        low = asyncio.create_task(analyze(client, self.cfg, TEXT, None, 0))
        await asyncio.wait_for(started.wait(), 2)
        async with client.open_chat(ChatRequest(messages=[ChatMessage(role="user", content="hello")])) as chat:
            self.assertEqual((await chat.complete()).message.content, "ok")
        with self.assertRaises(ApiError) as exc:
            await low
        self.assertEqual(exc.exception.detail.code, "chat_busy")
        self.assertEqual(client.scheduler.foreground, 0)
        self.assertEqual(client._chat_slots.value, 1)
        with self.assertRaises(ApiError):
            await client.scheduler.when_idle(100, AsyncMock())
