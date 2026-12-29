import asyncio
import json
import os
import unittest
from unittest.mock import patch

import httpx

from app.as_analysis.reviewed_guides import ReviewedGuides
from app.main import app
from repair_fixtures import review_fixture, is_repair_format, repair_draft, shower_guide

_HOSE = "샤워기 호스 교체 방법을 자세히 알려줘."
_LIGHT = "주방 전등이 안 켜져요."
_TOILET = "변기 뒤쪽에서 물이 새요."
_MODEL = "qwen3-vl:8b-instruct"


def image(index: int, **updates) -> dict:
    return {
        "title": "<b>샤워기 호스</b> 교체 참고",
        "img_src": f"https://cdn.example.com/image-{index}.jpg",
        "thumbnail_src": f"https://thumbnails.example.com/image-{index}.jpg",
        "url": f"https://publisher.example.com/page-{index}",
        "engine": "bing images",
        "resolution": "800 × 600",
        "content": "이미지 설명",
        "score": 3,
        **updates,
    }


class ImageSearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.ollama = []
        self.image_payload = None
        self.generated_answer = "안녕하세요. WM AI입니다."
        self.repair_draft = repair_draft()
        self.fail_images = False
        self.image_delay = 0
        self.active = 0
        self.peak = 0
        real_client = httpx.AsyncClient

        def build_client(**kwargs):
            url = httpx.URL(kwargs["base_url"])
            handler = self.mock_search if url.host == "searx.test" else self.mock_ollama
            return real_client(transport=httpx.MockTransport(handler), **kwargs)

        config = {
            "SEARXNG_BASE_URL": "http://searx.test:8888",
            "SEARXNG_LANGUAGE": "ko-KR",
            "SEARXNG_TIMEOUT": "0.5",
            "SEARXNG_MAX_RESULTS": "5",
            "WEB_SEARCH_ENABLED": "true",
            "PRODUCT_SEARCH_ENABLED": "false",
            "IMAGE_SEARCH_ENABLED": "true",
            "IMAGE_SEARCH_MAX_RESULTS": "5",
            "IMAGE_SEARCH_MAX_TOTAL": "10",
            "IMAGE_SEARCH_MAX_QUERIES": "3",
            "IMAGE_SEARCH_TIMEOUT": "0.1",
            "OLLAMA_BASE_URL": "http://ollama.test:11434",
            "OLLAMA_MODEL": _MODEL,
        }
        lifespan = app.router.lifespan_context(app)
        with patch.dict(os.environ, config), patch.object(httpx, "AsyncClient", side_effect=build_client):
            await lifespan.__aenter__()
        app.state.analysis.guides = ReviewedGuides()
        self.addAsyncCleanup(lifespan.__aexit__, None, None, None)
        self.client = real_client(base_url="http://127.0.0.1", transport=httpx.ASGITransport(app=app))
        self.addAsyncCleanup(self.client.aclose)

    async def mock_search(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual((request.url.host, request.url.path), ("searx.test", "/search"))
        params = dict(request.url.params)
        category, query = params.pop("categories"), params.pop("q")
        self.assertEqual(params, {"format": "json", "language": "ko-KR", "safesearch": "2"})
        self.requests.append((category, query))
        if category == "general":
            return httpx.Response(200, json={"results": [{
                "url": "https://publisher.example.com/guide",
                "title": f"{query} 안내",
                "content": "기존 호스의 연결부를 풀고 새 패킹을 확인합니다.",
            }]})
        self.assertEqual(category, "images")
        self.active += 1
        self.peak = max(self.active, self.peak)
        try:
            if self.image_delay:
                await asyncio.sleep(self.image_delay)
            if self.fail_images:
                raise httpx.ConnectError("image service refused", request=request)
            if self.image_payload is not None:
                return httpx.Response(200, json=self.image_payload)
            start = self.requests.index((category, query)) * 20
            title = f"{query} 참고"
            results = [image(0, title=title), *(image(start + i + 1, title=title) for i in range(6))]
            return httpx.Response(200, json={"results": results})
        finally:
            self.active -= 1

    async def mock_ollama(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual((request.url.host, request.url.path), ("ollama.test", "/api/chat"))
        payload = json.loads(request.content)
        if review := review_fixture(self, request):
            return review
        self.ollama.append(payload)
        output_format = payload.get("format", {}).get("type")
        if is_repair_format(payload):
            content = json.dumps(self.repair_draft, ensure_ascii=False)
        elif output_format == "object":
            content = '{"search":false}'
        else:
            content = self.generated_answer

        def frame(text, done=False):
            return {"model": _MODEL, "message": {"role": "assistant", "content": text}, "done": done,
                    "done_reason": "stop" if done else None}

        if payload["stream"]:
            frames = [frame(content[:3]), frame(content[3:]), frame("", True)]
            return httpx.Response(200, content="\n".join(map(json.dumps, frames)) + "\n")
        return httpx.Response(200, json=frame(content, True))

    async def find_images(self, query="샤워기 호스", **params):
        return await self.client.get("/api/v1/search/images", params={"query": query, **params})

    async def chat(self, question, **options):
        return await self.client.post("/api/v1/chat", json={
            "messages": [{"role": "user", "content": question}], **options,
        })

    async def test_image_fields_url_validation_ranking_limit_and_cache(self):
        self.image_payload = {"results": [
            image(1), image(1, img_src="http://cdn.example.com/image-1.jpg#photo"),
            image(2, img_src=None, image_url="https://cdn.example.com/shower-hose.png", title=None,
                  thumbnail_src="data:image/png;base64,AA", resolution=None, width="640", engines=["mock"],
                  engine=None, url="https://cdn.example.com/shower-hose.png", content=None),
            image(9, img_src="http://127.0.0.1/a.jpg"),
            image(9, img_src="http://[::ffff:127.0.0.1]/a.jpg"),
            image(9, img_src="http://0x7f.0x0.0x0.0x1/a.jpg"),
            image(9, img_src="https://user@cdn.example.com/a.jpg"),
            image(9, img_src="http://cdn.localtest.me/a.jpg"),
            image(9, img_src="http://service.home.arpa/a.jpg"),
            image(9, img_src="file:///image.jpg"),
            image(9, img_src=None, thumbnail_src="https://cdn.example.com/thumbnail-only.jpg"),
            *(image(i, score=1) for i in range(3, 9)),
        ]}
        first = (await self.find_images(limit=2)).raise_for_status().json()
        self.assertEqual(first["status"], "success")
        self.assertFalse(first["cached"])
        self.assertEqual(len(first["results"]), 2)
        a = first["results"][0]
        self.assertEqual((a["width"], a["height"]), (800, 600))
        self.assertEqual(a["source_domain"], "publisher.example.com")
        self.assertEqual(a["usage_rights"], "verification_required")
        self.assertEqual(a["origin"], "search_result")
        self.assertNotEqual(a["source_url"], a["image_url"])
        regular = (await self.find_images(" 샤워기   호스 ")).raise_for_status().json()
        self.assertTrue(regular["cached"])
        self.assertEqual(len(regular["results"]), 5)
        all_images = (await self.find_images(limit=10)).raise_for_status().json()["results"]
        self.assertEqual(len(all_images), 8)
        b = next(item for item in all_images if item["engine"] == "mock")
        self.assertEqual(b["width"], 640)
        for field in ("title", "thumbnail_url", "source_url", "source_domain", "height", "description"):
            self.assertIsNone(b[field])
        self.assertEqual(self.requests, [("images", "샤워기 호스")])
        self.assertEqual((await self.find_images(limit=11)).status_code, 422)

    async def test_concurrent_cache_and_expiry(self):
        self.image_delay = 0.02
        with patch("app.searxng.monotonic", return_value=100):
            a, b = await asyncio.gather(self.find_images(), self.find_images(limit=1))
        self.assertEqual((a.status_code, b.status_code), (200, 200))
        self.assertEqual(len(self.requests), 1)
        with patch("app.searxng.monotonic", return_value=401):
            expired = (await self.find_images()).raise_for_status().json()
        self.assertFalse(expired["cached"])
        self.assertEqual(len(self.requests), 2)

    async def test_independent_modes_and_no_image_inference(self):
        for question in ("안녕하세요. 너는 누구야?", "2+2를 계산해줘.", "오늘 기분이 좋아요."):
            response = (await self.chat(question, web_search="off")).raise_for_status().json()
            self.assertEqual(response["image_search_status"], "skipped")
            if question.startswith("2+2"):
                self.assertEqual(response["done_reason"], "calculation")
                self.assertEqual(response["tools"]["calculations"][0]["values"]["result"], "4")
        self.assertEqual(self.requests, [])
        self.assertEqual(len(self.ollama), 2)
        self.generated_answer = "너트 크기에 맞춰 턱 간격을 조절하는 조절식 스패너입니다."
        data = (await self.chat("몽키스패너가 어떻게 생겼는지 보여줘.", web_search="off")).raise_for_status().json()
        self.assertEqual(data["image_groups"][0]["type"], "tool")
        self.assertEqual(data["search_status"], "skipped")
        self.assertEqual(self.requests, [("images", "몽키스패너")])
        self.assertIn("조절식 스패너", data["answer"])
        self.assertEqual(len(self.ollama), 3)
        self.generated_answer = "요청하신 스타일의 이미지를 참고 카드에 담았습니다."
        data = (await self.chat("모던한 거실 인테리어 보여줘", web_search="off")).raise_for_status().json()
        self.assertEqual(data["image_groups"][0]["type"], "interior_reference")
        self.assertEqual(data["image_queries"], ["모던한 거실 인테리어"])
        self.assertNotIn("cdn.example.com", json.dumps(self.ollama[-1]))
        data = (await self.chat("원목 책상", web_search="off", image_search="on")).raise_for_status().json()
        self.assertTrue(data["image_search_used"])
        data = (await self.chat(_HOSE, image_search="off")).raise_for_status().json()
        self.assertEqual(data["image_search_status"], "skipped")
        self.assertEqual(self.requests[-1][0], "general")

    async def test_chat_parallel_grounding_groups_and_stream_compatibility(self):
        self.image_delay = 0.015
        self.repair_draft = shower_guide()
        self.repair_draft["safe_checks"] = ["5~10년마다 교체하고 조이기 전에 누수 확인", "https://bad.example.com/image.jpg"]
        response = (await self.chat(_HOSE, stream=True)).raise_for_status()
        *deltas, done = [json.loads(line) for line in response.text.splitlines()]
        self.assertTrue(all(item["type"] == "delta" for item in deltas))
        self.assertEqual(done["type"], "done")
        self.assertEqual(done["answer"], "".join(item["content"] for item in deltas))
        self.assertTrue(done["search_used"] and done["image_search_used"])
        self.assertEqual(len(done["images"]), 10)
        self.assertEqual(len({image["image_url"] for image in done["images"]}), 10)
        self.assertEqual({group["type"] for group in done["image_groups"]}, {"part", "tool", "repair_step"})
        for group in done["image_groups"]:
            self.assertIsNone(group["related_step_id"])
            self.assertTrue(group["reference_only"])
            self.assertTrue(set(group["image_ids"]) <= {image["id"] for image in done["images"]})
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(self.peak, 2)
        self.assertEqual(len(self.ollama), 1)
        self.assertTrue(is_repair_format(self.ollama[0]))
        self.assertFalse(self.ollama[0]["stream"])
        self.assertEqual(done["repair_result"]["recommended_action"], "self_repair")
        step = done["repair_result"]["repair_steps"][1]
        self.assertEqual(step["step_id"], "step-2")
        self.assertEqual(step["source_ids"], [1])
        self.assertTrue(set(step["image_ids"]) <= {image["id"] for image in done["images"]})
        self.assertIn("[1] 기존 호스의 연결부를 풀고 새 패킹을 확인합니다.", done["answer"])
        self.assertIn("체결이 끝난 뒤", done["answer"])
        for hallucination in ("999", "5~10년", "조이기 전에", "bad.example.com"):
            self.assertNotIn(hallucination, done["answer"])

    async def test_image_timeout_partial_and_chat_fallback(self):
        self.image_delay = 0.3
        timeout = await self.find_images()
        self.assertEqual(timeout.status_code, 504)
        self.image_delay = 0
        self.fail_images = True
        fallback = (await self.chat("공구 사진 보여줘", web_search="off")).raise_for_status().json()
        self.assertEqual(fallback["image_search_status"], "unavailable")
        self.assertEqual(fallback["images"], [])
        self.assertIn("WM AI", fallback["answer"])
        self.generated_answer = "조절 나사로 두 턱 사이의 간격을 바꾸는 도구입니다."
        wrench = (await self.chat("몽키스패너가 어떻게 생겼는지 보여줘.", web_search="off")).raise_for_status().json()
        self.assertEqual(wrench["image_search_status"], "unavailable")
        self.assertIn("두 턱 사이의 간격", wrench["answer"])
        self.fail_images = False
        self.image_payload = {"results": [image(1)], "unresponsive_engines": [["bing", "timeout"]]}
        partial = (await self.find_images()).raise_for_status().json()
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["failed_engines"], ["bing"])
        self.image_payload = {"results": [], "unresponsive_engines": [["bing", "timeout"]]}
        self.assertEqual((await self.find_images()).status_code, 502)

    async def test_image_privacy_and_web_disabled_are_independent(self):
        settings = app.state.searxng.settings
        with patch.object(settings, "web_search_enabled", False):
            result = (await self.chat(_HOSE + " 연락처 010-1234-5678", image_search="on")).raise_for_status().json()
            self.assertEqual(result["image_search_status"], "blocked")
            self.assertEqual(result["image_queries"], [])
            self.assertEqual((await self.find_images("http://192.168.0.198:8888/private")).status_code, 400)
            self.assertEqual(self.requests, [])
            self.assertEqual((await self.find_images()).status_code, 200)
        with patch.object(settings, "image_search_enabled", False):
            self.assertEqual((await self.find_images()).status_code, 503)
            result = (await self.chat(_HOSE, image_search="on")).raise_for_status().json()
            self.assertEqual(result["image_search_status"], "disabled")
            self.assertTrue(result["search_used"])

    async def test_symptom_uncertainty_and_electrical_safety(self):
        self.repair_draft = repair_draft(
            issue_area="변기",
            safe_checks=["급수부를 먼저 살펴보되 원인을 확정하기 어렵습니다."],
            possible_causes=[{
                "name": "급수 연결부 누수", "reason": "외부 뒤쪽의 물기는 급수 연결부에서 흐를 수 있습니다.",
                "unverified": "처음 물방울이 맺히는 곳은 미확인입니다.",
            }],
        )
        leak = (await self.chat(_TOILET, web_search="off")).raise_for_status().json()
        self.assertIn("알려주신 증상", leak["answer"])
        self.assertIn("가능한 원인", leak["answer"])
        self.assertIn("원인을 확정하기 어렵습니다", leak["answer"])
        self.assertIn("cause", {group["type"] for group in leak["image_groups"]})
        self.repair_draft = repair_draft(issue_area="전기 설비", risk_level="high",
                                         professional_checks=["광원과 스위치 이상 여부"])
        light = (await self.chat(_LIGHT + " 전등에서 탄 냄새가 나요.")).raise_for_status().json()
        self.assertEqual(light["image_search_status"], "skipped")
        self.assertIn("전기 전문가", light["answer"])
        self.assertIn("사용을 중단", light["answer"])
        self.assertEqual(len(self.ollama), 1)
        self.assertEqual(light["done_reason"], "observed_safety")
        self.assertFalse(light["repair_result"]["repair_steps"])

    async def test_image_ranking_rejects_wrong_subjects_even_with_high_scores(self):
        self.image_payload = {"results": [
            image(1, title="Glass measuring cup", description="kitchen measuring cup", score=1000),
            image(2, title="싱크대 수납장 기름때 제거", score=99),
            image(3, title="Cabinet hinge installation", url="https://example.com/hinge.jpg", score=1),
            image(3, title="싱크대 경첩 조정", img_src="http://cdn.example.com/image-3.jpg?utm_source=abc"),
        ]}
        data = (await self.find_images("싱크대 경첩 교체 방법", limit=10)).raise_for_status().json()
        self.assertEqual([item["title"] for item in data["results"]], ["싱크대 경첩 조정"])
        self.assertEqual(data["results"][0]["relevance_basis"], "search_metadata")
        self.assertEqual(data["results"][0]["content_verification"], "not_checked")
        self.assertEqual(data["results"][0]["asset_availability"], "not_checked")
        self.image_payload = {"results": [
            image(4, title="IBC 물탱크 연결부 패킹", score=900),
            image(5, title="바닥 배수구 누수 방지", score=800),
            image(6, title="변기 뒤쪽 급수 호스 누수", score=700),
            image(9, title="싱크대 하부장 누수 사례", img_src="https://cdn.example.com/toilet-leak.jpg", score=600),
            image(7, title="변기 앞쪽 바닥 누수 원인"),
            image(8, title="Toilet floor leak near the front", url="https://example.com/front.jpg"),
        ]}
        leak = (await self.find_images("변기 앞쪽 누수", limit=10)).raise_for_status().json()
        self.assertEqual(len(leak["results"]), 2)
        self.assertEqual(leak["results"][0]["title"], "변기 앞쪽 바닥 누수 원인")
        self.assertIsNone(leak["results"][1]["source_url"])

    async def test_image_search_preserves_user_location_and_prefers_visual_intent(self):
        for symptom, wanted in [
            ("변기 왼쪽에서 물이 새요.", "변기 왼쪽 누수"),
            ("변기 물탱크 아래에서 물이 떨어져요.", "변기 물탱크 아래 누수"),
            ("샤워기 호스 중간에서 물이 새요.", "샤워기 호스 중간 누수"),
        ]:
            data = (await self.chat(symptom, web_search="off")).raise_for_status().json()
            self.assertIn(wanted, data["image_queries"])
            self.assertNotIn("뒤쪽", " ".join(data["image_queries"]))
        self.generated_answer = (
            "참고 이미지가 제공되지 않았습니다.\n검색 결과의 원목 거실장 형태를 참고해 보세요."
        )
        data = (await self.chat("원목 거실장 보여줘.")).raise_for_status().json()
        self.assertEqual(data["search_status"], "skipped")
        self.assertTrue(data["image_search_used"])
        self.assertNotIn("이미지가 제공되지", data["answer"])
        system_prompt = self.ollama[-1]["messages"][0]["content"]
        self.assertIn("이번 검색으로 제공되는 참고 이미지는 5개", system_prompt)
        self.assertNotIn("인용 가능한 웹 검색 요약이 없습니다", system_prompt)
        self.generated_answer = "원목 거실장은 우명건축의 제품군에 포함되지 않습니다.\n원목 거실장 참고 카드 5개를 확인해 보세요."
        forced = (await self.chat("원목 거실장", image_search="on", web_search="off")).raise_for_status().json()
        self.assertEqual(len(forced["images"]), 5)
        self.assertNotIn("제품군에 포함되지", forced["answer"])
        self.assertIn("참고 카드 5개", forced["answer"])

    async def test_tool_appearance_gets_a_standard_name_without_a_second_model_call(self):
        self.generated_answer = "표준 명칭으로 공구의 생김새를 설명합니다."
        question = "멍키 렌치는 어떻게 생겼어?"
        data = (await self.chat(question)).raise_for_status().json()
        self.assertEqual(data["image_groups"][0]["type"], "tool")
        self.assertTrue(data["search_used"])
        self.assertCountEqual(self.requests, [
            ("general", "조절식 스패너"), ("images", "멍키 렌치"),
        ])
        self.assertEqual(len(self.ollama), 1)
        self.assertIn("adjustable wrench", self.ollama[0]["messages"][0]["content"])
        self.assertIn(question, self.ollama[0]["messages"][-1]["content"])
        self.assertIn("턱 간격 조절 나사", self.ollama[0]["messages"][0]["content"])
