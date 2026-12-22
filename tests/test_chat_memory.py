import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import httpx

from app.chat_memory import recent_messages
from app.config import Settings
from app.main import app
from app.product_schema import ProductSearchMetadata
from app.schemas import ChatMessage
from test_supabase_context import _ORIGIN, _PUBLISHABLE, _USER_A, _USER_B, bearer, token_for

ROOM_A = "00000000-0000-4000-8000-000000000101"
ROOM_B = "00000000-0000-4000-8000-000000000102"
WEB_CHAT = "/api/v1/web/chat"
MEMORY_RPC = "/rest/v1/rpc/wm_ai_memory_context"
QUESTION = "욕실 타일의 색상은 무광 청록색이라고 정했어요."
RECALL = "이전 대화에서 욕실 타일 색상을 뭐라고 했어?"
ANSWER = "무광 청록색입니다."


class ChatHistoryTests(unittest.TestCase):
    def test_budget_retains_recent_pairs_and_entire_latest_question(self):
        messages = [ChatMessage(role=role, content=content) for role, content in (
            ("user", "오래된 요청 " * 100), ("assistant", "남은 답변"),
            ("user", "최근 요청"), ("assistant", "최근 답변"), ("user", "지금 요청 " * 900),
        )]
        kept, used = recent_messages(messages, 65)
        self.assertEqual(kept, messages[-3:])
        self.assertLessEqual(used, 65)
        self.assertEqual(recent_messages(messages, 0), (messages[-1:], 0))


class ChatMemoryAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.settings = Settings(OLLAMA_BASE_URL="http://ollama.test", SUPABASE_ENABLED=True, SUPABASE_URL=_ORIGIN,
                                 SUPABASE_PUBLISHABLE_KEY=_PUBLISHABLE, WM_AI_WEB_TEST_ENABLED=True,
                                 WM_AI_WEB_ALLOW_ALL_USERS=True, WM_AI_CHAT_MEMORY_ENABLED=True)
        self.users = {value: bearer(token_for(value)) for value in (_USER_A, _USER_B)}
        self.actors = {headers["Authorization"]: user for user, headers in self.users.items()}
        self.rows, self.memory_requests, self.model_requests = [], [], []
        self.failure = self.foreign_row = False
        self.reason = "stop"
        http_client = httpx.AsyncClient

        def transport(**kwargs):
            handler = self.ollama if httpx.URL(kwargs.get("base_url", "")).host == "ollama.test" else self.supabase
            return http_client(transport=httpx.MockTransport(handler), **kwargs)

        self.enterContext(patch("app.main.load_settings", return_value=self.settings))
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=transport))
        self.http = await self.enterAsyncContext(http_client(
            base_url="http://127.0.0.1", transport=httpx.ASGITransport(app=app),
        ))

    def insert(self, user: str, room: str, question: str, answer: str) -> dict:
        row = {"user_id": user, "conversation_id": room, "user_text": question, "assistant_text": answer,
               "created_at": datetime.now(timezone.utc).isoformat()}
        self.rows.append(row)
        return row

    def supabase(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual(request.headers.get("apikey"), _PUBLISHABLE)
        user = self.actors[request.headers["Authorization"]]
        uri = request.url.path
        if uri == "/auth/v1/user":
            return httpx.Response(200, json={"id": user})
        self.assertEqual(uri, MEMORY_RPC)
        self.assertEqual(request.method, "POST")
        body = json.loads(request.content)
        self.memory_requests.append((user, uri, body))
        if self.failure:
            return httpx.Response(503)
        if self.foreign_row:
            return httpx.Response(200, json=self.rows)
        return httpx.Response(200, json=[row for row in self.rows if row["user_id"] == user and (
            body["p_include_current"] or row["conversation_id"] != body["p_conversation_id"]
        )])

    def ollama(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual(request.url.path, "/api/chat")
        self.assertNotIn("Authorization", request.headers)
        self.model_requests.append(json.loads(request.content))
        return httpx.Response(200, text=json.dumps({
            "model": self.settings.ollama_model, "done": True, "done_reason": self.reason,
            "message": {"role": "assistant", "content": ANSWER},
        }) + "\n")

    async def send(self, text: str, *, user: str | None = _USER_A, room: str = ROOM_A,
                   route: str = WEB_CHAT, previous: tuple[dict, ...] = (), **options) -> httpx.Response:
        response = await self.http.post(route, headers=self.users.get(user, {}), json={
            "messages": [*previous, {"role": "user", "content": text}], "conversation_id": room,
            "web_search": "off", "image_search": "off", "product_search": "off", **options,
        })
        self.assertEqual(response.status_code, 200, response.text[:180])
        return response

    async def test_web_delivers_client_history_in_order_and_conversation_overrides_stored_room(self):
        self.insert(_USER_A, ROOM_A, "저장된 방의 질문", "이미 오래된 답변")
        previous = ({"role": "user", "content": "사용자가 제공한 이전 질문"},
                    {"role": "assistant", "content": "사용자가 제공한 이전 답변"})
        async with app.router.lifespan_context(app):
            response = await self.send("질문에 이어서 답해 줘.", previous=previous, stream=True)
        self.assertEqual(self.model_requests[-1]["messages"][1:-1], list(previous))
        self.assertFalse(self.memory_requests[0][2]["p_include_current"])
        self.assertNotIn("이미 오래된 답변", str(self.model_requests[-1]))
        self.assertEqual(json.loads(response.text.splitlines()[-1])["type"], "done")
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    async def test_web_synced_current_room_is_read_after_a_fresh_core_lifespan(self):
        async with app.router.lifespan_context(app):
            await self.send(QUESTION, stream=True)
        self.assertEqual(self.rows, [])
        self.insert(_USER_A, ROOM_A, QUESTION, ANSWER)
        async with app.router.lifespan_context(app):
            await self.send("여기서 앞서 정한 색은 뭐야?", route="/api/v1/chat")
        model_messages = self.model_requests[-1]["messages"]
        self.assertEqual([item["content"] for item in model_messages[1:3]], [QUESTION, ANSWER])

    async def test_cross_room_relevance_and_isolation_for_two_verified_accounts(self):
        self.insert(_USER_A, ROOM_A, QUESTION, ANSWER)
        self.insert(_USER_A, ROOM_A, "욕실 선반만 정리하고 싶어요.", "관련 없는 답변")
        self.insert(_USER_B, ROOM_A, "욕실 타일 색상은 자주색입니다.", "상대 계정의 답변")
        async with app.router.lifespan_context(app):
            await self.send(RECALL, room=ROOM_B)
            await self.send(RECALL, room=ROOM_B, user=_USER_B)
        prompt_a, prompt_b = (request["messages"][0]["content"] for request in self.model_requests)
        self.assertIn(ANSWER, prompt_a)
        self.assertNotIn("관련 없는 답변", prompt_a)
        self.assertNotIn("자주색", prompt_a)
        self.assertIn("자주색", prompt_b)
        self.assertNotIn("청록색", prompt_b)

    async def test_links_are_removed_without_discarding_safe_turns(self):
        self.insert(_USER_A, ROOM_A, QUESTION, ANSWER + " [참조](https://example.com/item?key=private-value)")
        self.insert(_USER_A, ROOM_A, "욕실 타일 색상 대안도 있었나요?", "https://example.com/offer API key: sample-secret")
        self.insert(_USER_A, ROOM_A, "욕실 타일 색상 test@example.com", "기밀 사용자 답변")
        async with app.router.lifespan_context(app):
            await self.send(RECALL, room=ROOM_B)
            await self.send("어떤 색이었지?")
        for request in self.model_requests:
            context = str(request["messages"][:-1])
            self.assertIn(ANSWER, context)
            self.assertIn("대안", context)
            for forbidden in ("https:", "example.com", "private-value", "sample-secret", "기밀 사용자 답변"):
                self.assertNotIn(forbidden, context)

    async def test_product_memory_across_rooms_uses_only_user_choices_and_replays_filters(self):
        self.insert(_USER_A, ROOM_A, "쿠팡에서 샤워기 호스 2m 찾아줘", "옥션 5m https://example.com/?token=secret")
        previous = []
        async with app.router.lifespan_context(app):
            with patch.object(app.state.products, "for_chat", return_value=ProductSearchMetadata()) as search:
                for text, expected in (("이전에 찾았던 호스 길이는?", "2m"), ("이전에 구매하려던 곳은?", "쿠팡"),
                                       ("이전에 어디에서 구매하려고 했지?", "쿠팡")):
                    reply = (await self.send(text, previous=previous, room=ROOM_B, product_search="auto")).json()
                    self.assertIn(expected, reply["answer"])
                    self.assertNotIn("옥션", reply["answer"])
                    self.assertEqual(reply["product_search_status"], "skipped")
                    previous.extend(({"role": "user", "content": text}, {"role": "assistant", "content": reply["answer"]}))
                search.assert_not_awaited()
                for text, merchant in (("다시 찾아줘", "coupang"), ("네이버에서 찾아줘", "naver")):
                    reply = await self.send(text, previous=previous, room=ROOM_B, product_search="auto")
                    choice = search.await_args.kwargs["criteria"]
                    self.assertEqual((choice.merchant, choice.terms), (merchant, "샤워기 호스 2m"))
                    previous.extend(({"role": "user", "content": text}, {"role": "assistant", "content": reply.json()["answer"]}))
                self.assertEqual(search.await_count, 2)
        self.assertIn("호스", self.memory_requests[0][2]["p_terms"])
        self.assertFalse(self.model_requests)

    async def test_product_recall_cannot_use_disabled_foreign_or_ambiguous_memory(self):
        self.insert(_USER_A, ROOM_A, "옥션에서 싱크대 경첩 35mm 찾아줘", "https://example.com/")
        prompt = "이전에 어디에서 구매하려고 했지?"
        async with app.router.lifespan_context(app):
            self.assertEqual((await self.send(prompt, memory="off")).json()["done_reason"], "context_required")
            self.assertFalse(self.memory_requests)
            self.assertIn("옥션", (await self.send(prompt)).json()["answer"])
            self.foreign_row = True
            self.assertEqual((await self.send(prompt, user=_USER_B)).json()["done_reason"], "context_required")
            self.foreign_row = False
            self.insert(_USER_A, ROOM_B, "쿠팡에서 줄자 5m 찾아줘", "상품 정보")
            ambiguous = await self.send(prompt, room="00000000-0000-4000-8000-000000000103")
            self.assertEqual(ambiguous.json()["done_reason"], "context_required")
        self.assertFalse(self.model_requests)

    async def test_stored_recall_in_current_room_resumes_only_the_referenced_product(self):
        self.insert(_USER_A, ROOM_A, "쿠팡에서 싱크대 경첩 35mm 찾아줘", "https://example.com/item")
        self.insert(_USER_A, ROOM_A, "옥션에서 줄자 5m 찾아줘", "다른 상품")
        self.insert(_USER_A, ROOM_B, "이전에 찾았던 경첩 규격은?", "판매처나 규격을 답변에서 가져오면 안 됩니다.")
        self.insert(_USER_A, ROOM_B, "네이버에서 찾아줘", "검색 결과")
        async with app.router.lifespan_context(app):
            with patch.object(app.state.products, "for_chat", return_value=ProductSearchMetadata()) as search:
                await self.send("같은 조건으로 다시 찾아줘", room=ROOM_B, product_search="auto")
                choice = search.await_args.kwargs["criteria"]
                self.assertEqual((choice.merchant, choice.terms), ("naver", "싱크대 경첩 35mm"))
                await self.send("쿠팡에서 줄자 3m 찾아줘", room=ROOM_B, product_search="auto")
                self.assertIsNone(search.await_args.kwargs.get("criteria"))
                self.assertEqual(len(self.memory_requests), 1)

    async def test_foreign_rows_and_memory_failure_do_not_affect_the_chat(self):
        self.insert(_USER_B, ROOM_A, QUESTION, ANSWER)
        self.foreign_row = True
        async with app.router.lifespan_context(app):
            await self.send(RECALL, room=ROOM_B)
            self.failure = True
            await self.send(RECALL, room=ROOM_B, stream=True)
        self.assertEqual(len(self.rows), 1)
        self.assertTrue(all(ANSWER not in str(request) for request in self.model_requests))

    async def test_opt_out_anonymous_and_private_questions_skip_memory_reads(self):
        async with app.router.lifespan_context(app):
            await self.send(QUESTION, memory="off")
            await self.send(QUESTION, user=None, route="/api/v1/chat")
            await self.send("API key: sample-secret", stream=True)
            self.assertEqual(self.memory_requests, [])
            self.reason = "length"
            response = await self.send(QUESTION, stream=True)
        self.assertEqual(json.loads(response.text.splitlines()[-1])["completion_status"], "incomplete")
        self.assertEqual([path for _, path, _ in self.memory_requests], [MEMORY_RPC])

    async def test_unrelated_empty_memory_uses_an_explicit_honesty_rule(self):
        async with app.router.lifespan_context(app):
            await self.send("예전에 말했던 작업등 색상을 기억해?")
        system = self.model_requests[-1]["messages"][0]["content"]
        self.assertIn("근거가 없으면 확인할 수 없다고", system)
        self.assertNotIn("다른 대화방에서 찾은 관련 참고 기록입니다", system)

    async def test_safety_and_system_answers_do_not_read_or_persist_memory(self):
        self.insert(_USER_A, ROOM_A, QUESTION, ANSWER)
        async with app.router.lifespan_context(app):
            risky = await self.send("주방 전등에서 탄 냄새가 나")
            clock = await self.send("오늘 날짜 알려줘")
        self.assertEqual(risky.json()["done_reason"], "observed_safety")
        self.assertEqual(clock.json()["done_reason"], "system_time")
        self.assertEqual(self.memory_requests, [])
        self.assertEqual(self.model_requests, [])
