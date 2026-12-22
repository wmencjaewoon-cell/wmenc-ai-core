import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import UUID

import httpx

from app.chat_memory import recent_messages
from app.config import Settings
from app.main import app
from app.product_catalog import product_recall
from app.product_schema import ProductSearchMetadata
from app.schemas import ChatMessage
from test_supabase_context import _ORIGIN, _PUBLISHABLE, _USER_A, _USER_B, bearer, token_for

ROOM_A = "00000000-0000-4000-8000-000000000101"
ROOM_B = "00000000-0000-4000-8000-000000000102"
ROOM_C = "00000000-0000-4000-8000-000000000103"
WEB_CHAT = "/api/v1/web/chat"
MEMORY_RPC = "/rest/v1/rpc/wm_ai_memory_context"
COUNTS_RPC = MEMORY_RPC + "_v2"
QUESTION = "욕실 타일의 색상은 무광 청록색이라고 정했어요."
RECALL = "이전 대화에서 욕실 타일 색상을 뭐라고 했어?"
ANSWER = "무광 청록색입니다."


class ChatHistoryTests(unittest.TestCase):
    def test_recall_accepts_reported_speech_but_not_new_requests(self):
        for question in ("저번에 찾은 줄자는 몇 미터였더라?", "전에 찾아 달라고 했던 경첩 규격이 뭐였지?",
                         "내가 전구를 몇 와트로 물어봤었지?", "그때 문의한 페인트 용량이 얼마였어?"):
            self.assertTrue(product_recall(question), question)
        for question in ("전에 봤던 줄자 5m 다시 찾아줘", "샤워기 호스 길이 추천해 줘", "줄자 3m로 새로 검색해줘",
                         "이전에 정한 욕실 타일 색상을 뭐라고 했어?", "내가 전에 욕실 폭을 몇 cm로 물어봤더라?"):
            self.assertFalse(product_recall(question), question)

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
        self.v2_status = 200
        self.counts = {}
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
        self.assertIn(uri, {MEMORY_RPC, COUNTS_RPC})
        self.assertEqual(request.method, "POST")
        body = json.loads(request.content)
        self.memory_requests.append((user, uri, body))
        if self.failure:
            return httpx.Response(503)
        rows = self.rows if self.foreign_row else [row for row in self.rows if row["user_id"] == user and (
            body["p_include_current"] or row["conversation_id"] != body["p_conversation_id"]
        )]
        if uri == COUNTS_RPC:
            same = sum(row["conversation_id"] == body["p_conversation_id"] for row in rows)
            return httpx.Response(self.v2_status, json={
                "version": 2, "has_history": bool(rows), "turns": rows,
                "same_room_candidates": same, "related_candidates": len(rows) - same,
                "without_completed_answer": 0, "excluded_by_policy": 0, **self.counts,
            })
        return httpx.Response(200, json=rows)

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

    async def test_recall_projects_only_the_requested_attribute_across_sellers(self):
        self.settings.web_test_user_ids = frozenset({UUID(_USER_A)})
        self.insert(_USER_A, ROOM_A, "쿠팡에서 샤워기 호스 2m 찾아줘", "상품 https://example.com/?key=private")
        self.insert(_USER_A, ROOM_B, "네이버 쇼핑에서 저렴한 샤워기 호스 200cm 찾아줘", "판매처 추천 5m")
        self.insert(_USER_B, ROOM_B, "옥션에서 샤워기 호스 7m 찾아줘", "타인 기록")
        self.insert(_USER_A, ROOM_C, "쿠팡에서 샤워기 호스 9m 찾아줘 test@example.com", "비공개")
        async with app.router.lifespan_context(app):
            with self.assertLogs("app.operations.memory") as logs, patch.object(app.state.products, "for_chat") as search:
                for stream, text in enumerate(("이전에 찾아던 샤워기 호스 길이가 몇 m였지?",
                                               "내가 샤워기 호스 길이를 몇 m로 물어봣었냐고")):
                    reply = await self.send(text, room=ROOM_C, product_search="auto", stream=bool(stream))
                    data = json.loads(reply.text.splitlines()[-1]) if stream else reply.json()
                    self.assertEqual(data["done_reason"], "chat_memory")
                    self.assertIn("2m", data["answer"])
                    self.assertNotRegex(data["answer"], "쿠팡|네이버|7m|9m|품목명")
                    trace = data["diagnostics"]["memory"]
                    self.assertEqual((trace["enabled"], trace["rpc"], trace["status"]), (True, "v2", "related_rooms"))
                    self.assertEqual((trace["returned"], trace["product_candidates"]), (3, 2))
                    self.assertEqual(trace["excluded"]["private_turn"], 1)
                    self.assertEqual((data["product_search_status"], data["diagnostics"]["model_calls"]), ("skipped", 0))
                store = (await self.send("이전에 샤워기 호스 어디에서 구매하려고 했지?", room=ROOM_C)).json()
                self.assertEqual(store["diagnostics"]["memory"]["status"], "ambiguous")
                self.assertNotRegex(store["answer"], "품목명|쿠팡|네이버")
                search.assert_not_awaited()
        self.assertFalse(self.model_requests)
        for sensitive in (_USER_A, ROOM_A, "샤워기", "example.com", "쿠팡", "2m"):
            self.assertNotIn(sensitive, str(logs.output))
            self.assertNotIn(sensitive, str(trace))

    async def test_conflicts_missing_values_and_exclusions_are_distinct(self):
        self.settings.web_test_user_ids = frozenset({UUID(_USER_A)})
        question = "내가 줄자 길이를 몇 m로 물어봣었냐고"
        async with app.router.lifespan_context(app):
            self.counts = {"has_history": True, "without_completed_answer": 1, "excluded_by_policy": 2}
            filtered = (await self.send(question, room=ROOM_C)).json()
            self.assertIn("완료된 답변", filtered["answer"])
            self.assertEqual(filtered["diagnostics"]["memory"]["excluded"],
                             {"without_completed_answer": 1, "excluded_by_policy": 2})
            self.counts = {}
            self.insert(_USER_A, ROOM_A, "쿠팡에서 줄자 찾아줘", "10m 추천")
            missing = (await self.send(question, room=ROOM_C)).json()
            self.assertIn("길이", missing["answer"])
            self.assertEqual(missing["diagnostics"]["memory"]["excluded"]["missing_spec"], 1)
            self.insert(_USER_A, ROOM_A, "쿠팡에서 줄자 3m 찾아줘", "상품")
            self.insert(_USER_A, ROOM_B, "쿠팡에서 줄자 5m 찾아줘", "상품")
            conflict = (await self.send(question, room=ROOM_C)).json()
            self.assertEqual(conflict["done_reason"], "context_required")
            self.assertIn("길이 정보가 다릅니다", conflict["answer"])
            self.assertNotRegex(conflict["answer"], "3m|5m|품목명")
            self.assertEqual(conflict["diagnostics"]["memory"]["excluded"]["conflicting_choices"], 2)

    async def test_recall_does_not_confuse_other_attributes_or_missing_evidence(self):
        self.insert(_USER_A, ROOM_A, "쿠팡에서 LED 전구 E26 10W 찾아줘", "판매처 추천 20W")
        self.insert(_USER_A, ROOM_B, "네이버 쇼핑에서 LED 전구 E14 10w 찾아줘", "검색")
        self.insert(_USER_A, ROOM_B, "옥션에서 LED 전구 E27 찾아줘", "12W")
        async with app.router.lifespan_context(app):
            result = (await self.send("내가 전구를 몇 와트로 물어봤었지?", room=ROOM_C)).json()
            self.assertIn("10W", result["answer"])
            self.assertNotRegex(result["answer"], "E26|E14|E27|20W|12W|쿠팡|네이버")
            self.assertFalse(self.model_requests)

    async def test_disabled_missing_rpc_and_permission_errors_are_distinct(self):
        text = "이전에 찾아던 샤워기 호스 길이가 몇 m였지?"
        async with app.router.lifespan_context(app):
            with patch.object(self.settings, "chat_memory_enabled", False):
                disabled = (await self.send(text)).json()
                self.assertIn("꺼져", disabled["answer"])
                self.assertIsNone(disabled["diagnostics"])
                self.assertFalse(self.memory_requests)
            empty = (await self.send(text)).json()
            self.assertIn("이전 대화 기록이 없습니다", empty["answer"])
            self.insert(_USER_A, ROOM_A, "쿠팡에서 샤워기 호스 2m 찾아줘", "검색")
            self.v2_status = 403
            forbidden = (await self.send(text, room=ROOM_C)).json()
            self.assertIn("조회하지 못했습니다", forbidden["answer"])
            self.assertEqual([r[1] for r in self.memory_requests], [COUNTS_RPC, COUNTS_RPC])
            self.v2_status = 404
            legacy = (await self.send(text, room=ROOM_C)).json()
            self.assertEqual([r[1] for r in self.memory_requests[-2:]], [COUNTS_RPC, MEMORY_RPC])
            self.assertIn("2m", legacy["answer"])
            for data in (disabled, empty, forbidden, legacy):
                self.assertNotIn("품목명", data["answer"])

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
