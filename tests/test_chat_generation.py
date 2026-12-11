import asyncio
import json
import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import httpx

from app.config import Settings
from app.main import app
from app.product_schema import ProductSearchMetadata
from app.repetition import RepetitionGuard


def chunk(content, *, done=False, done_reason=None):
    return json.dumps({"model": "fixture", "message": {"role": "assistant", "content": content}, "done": done,
                       "done_reason": done_reason}, ensure_ascii=False).encode() + b"\n"


class UnfinishedRepeat(httpx.AsyncByteStream):
    def __init__(self):
        self.closed = asyncio.Event()
        self.read_to_end = False

    async def __aiter__(self):
        for days in (251, 10, 21):
            yield chunk("올해는 ")
            yield chunk(f"{days}일 남았습니다.\n")
        self.read_to_end = True
        await asyncio.Future()

    async def aclose(self):
        self.closed.set()


class RepetitionGuardTests(unittest.TestCase):
    def test_repeated_paragraphs_in_small_chunks_trigger(self):
        guard = RepetitionGuard()
        paragraphs = "처음에는 자료를 읽고 필요한 내용을 정리합니다.\n그다음에 단계별로 결과를 검토합니다.\n\n"
        accepted = ""
        for char in paragraphs * 4:
            accepted += guard.feed(char)
            if guard.stopped:
                break
        self.assertTrue(guard.stopped)
        self.assertEqual(accepted.count("처음에는 자료를 읽고"), 2)

    def test_continuous_loop_stops_before_stream_ends(self):
        guard = RepetitionGuard()
        for _ in range(8):
            guard.feed("응답 상태를 계속해서 점검합니다 ")
            if guard.stopped:
                break
        self.assertTrue(guard.stopped)

    def test_normal_long_text_and_repeated_code_or_tables_are_preserved(self):
        prose = "\n".join(f"작업 예시 {index}에서 확인할 대상을 순서대로 읽고 결과를 비교합니다." for index in range(60))
        code = "```python\n" + "print('응답 상태를 점검합니다.')\n" * 8 + "```\n"
        table = "A | B\n--- | ---\n" + "재료 | 동일한 열 값\n" * 8
        text = prose + "\n\n" + code + "\n" + table
        guard = RepetitionGuard()
        result = "".join(guard.feed(text[index:index + 5]) for index in range(0, len(text), 5)) + guard.feed("", final=True)
        self.assertEqual(result, text)
        self.assertFalse(guard.stopped)


class ChatGenerationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.replies = []
        self.http_client = httpx.AsyncClient
        settings = Settings(OLLAMA_BASE_URL="http://ollama.test", WEB_SEARCH_ENABLED=False, PRODUCT_SEARCH_ENABLED=False,
                            IMAGE_SEARCH_ENABLED=False, WM_AI_MAX_CONCURRENT_CHATS=1,
                            WM_AI_CHAT_MAX_TOKENS=640, WM_AI_CHAT_LONG_MAX_TOKENS=1600, WM_AI_CHAT_REPEAT_PENALTY=1.16)

        def make_client(**kwargs):
            return self.http_client(transport=httpx.MockTransport(self.ollama), **kwargs)

        self.enterContext(patch("app.main.load_settings", return_value=settings))
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=make_client))
        self.enterContext(patch("app.system_context.datetime")).now.return_value = datetime(2026, 12, 10, tzinfo=ZoneInfo("Asia/Seoul"))
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.http = await self.enterAsyncContext(self.http_client(base_url="http://127.0.0.1", transport=httpx.ASGITransport(app=app)))

    async def ollama(self, request):
        self.requests.append(json.loads(request.content))
        return self.replies.pop(0)

    async def chat(self, question, **data):
        return await self.http.post("/api/v1/chat", json={"messages": [{"role": "user", "content": question}], **data})

    @staticmethod
    def events(reply):
        *deltas, done = [json.loads(line) for line in reply.raise_for_status().text.splitlines()]
        assert done["type"] == "done"
        assert done["answer"] == "".join(line["content"] for line in deltas)
        return done

    async def test_standalone_date_uses_no_ollama_in_either_response_format(self):
        question = "올해 몇일 남았어"
        data = (await self.chat(question, web_search="on", image_search="on")).raise_for_status().json()
        done = self.events(await self.chat(question, stream=True))
        self.assertEqual(done["answer"], data["answer"])
        self.assertIn("오늘 제외 21일, 오늘 포함 22일", done["answer"])
        self.assertEqual(done["done_reason"], "calculation")
        self.assertEqual(done["tools"]["calculations"][0]["values"]["target_date"], "2026-12-31")
        self.assertEqual(done["tools"]["runs"][0]["name"], "calculation")
        self.assertFalse(done["search_used"] or self.requests)

    async def test_composite_calculation_is_given_to_the_model_as_server_context(self):
        self.replies.append(httpx.Response(200, content=chunk("할인 적용 후 결제 금액은 102,000원입니다.\n", done=True, done_reason="stop")))
        data = self.events(await self.chat("120,000원 15% 할인하면 얼마야? 그리고 고객에게 짧은 안내 문장을 써 줘.", stream=True))
        self.assertEqual(data["tools"]["calculations"][0]["values"]["result"], "102000")
        self.assertEqual(len(self.requests), 1)
        payload = self.requests[0]
        self.assertIn('"result":"102000"', payload["messages"][0]["content"])
        self.assertEqual(payload["messages"][-1]["content"], "고객에게 짧은 안내 문장을 써 줘.")
        self.assertIn("102,000원", data["answer"])

    async def test_invalid_calculation_does_not_fall_through_to_ollama(self):
        data = (await self.chat("25÷0")).raise_for_status().json()
        self.assertEqual(data["tools"]["calculations"][0]["error_code"], "division_by_zero")
        self.assertNotIn("result", data["tools"]["calculations"][0]["values"])
        self.assertFalse(self.requests)

    async def test_ndjson_repeat_aborts_the_upstream_and_releases_model_slot_before_products_finish(self):
        repeated = UnfinishedRepeat()
        first_question = "상품과 함께 대답해 줘."
        self.replies = [httpx.Response(200, stream=repeated), httpx.Response(200, content=chunk("안녕하세요.\n", done=True, done_reason="stop"))]
        allow_products = asyncio.Event()
        product_cancelled = asyncio.Event()

        async def products(mode, text, **kwargs):
            if text == first_question:
                try:
                    await asyncio.Future()
                finally:
                    product_cancelled.set()
                    await allow_products.wait()
            return ProductSearchMetadata()

        with patch.object(app.state.products, "for_chat", side_effect=products):
            first = asyncio.create_task(self.chat(first_question, stream=True))
            try:
                await asyncio.wait_for(repeated.closed.wait(), timeout=2)
                await asyncio.wait_for(product_cancelled.wait(), timeout=2)
                self.assertFalse(first.done())
                second = (await self.chat("안녕")).raise_for_status().json()
                self.assertEqual(second["completion_status"], "complete")
            finally:
                allow_products.set()
                if not repeated.closed.is_set():
                    first.cancel()
                await asyncio.gather(first, return_exceptions=True)
        data = self.events(first.result())
        self.assertFalse(repeated.read_to_end)
        self.assertEqual(data["done_reason"], "repetition")
        self.assertEqual(data["completion_status"], "incomplete")
        self.assertNotIn("21일", data["answer"])
        self.assertIn("생성을 중단했습니다", data["answer"])

    async def test_json_also_stops_a_repetition_before_upstream_completion(self):
        repeated = UnfinishedRepeat()
        self.replies = [httpx.Response(200, stream=repeated)]
        data = (await asyncio.wait_for(self.chat("대화해 줘"), timeout=2)).raise_for_status().json()
        self.assertTrue(repeated.closed.is_set())
        self.assertFalse(repeated.read_to_end)
        self.assertEqual(data["done_reason"], "repetition")
        self.assertEqual(data["completion_status"], "incomplete")
        self.assertTrue(self.requests[0]["stream"])
        self.assertEqual(self.requests[0]["options"]["num_predict"], 640)
        self.assertEqual(self.requests[0]["options"]["repeat_penalty"], 1.16)

    async def test_length_limit_marks_partial_answer_and_keeps_code_intact(self):
        sample = "```python\n" + "print('응답 상태를 점검합니다.')\n" * 5 + "```\n"
        self.replies = [httpx.Response(200, content=chunk(sample, done=True, done_reason="length"))]
        data = self.events(await self.chat("파이썬 코드를 작성해 줘", stream=True))
        self.assertEqual(data["done_reason"], "length")
        self.assertEqual(data["completion_status"], "incomplete")
        self.assertTrue(data["answer"].startswith(sample))
        self.assertIn("출력 한도", data["answer"])
        self.assertEqual(self.requests[0]["options"]["num_predict"], 1600)
