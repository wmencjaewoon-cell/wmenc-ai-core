import asyncio
import json
import os
import unittest
from unittest.mock import patch

import httpx

from app.as_analysis.reviewed_guides import ReviewedGuides
from app.main import app
from repair_fixtures import is_repair_format, repair_draft, shower_guide

_MODEL = "qwen3-vl:8b-instruct"


def hit(url, title, content="", **metadata):
    return {"url": url, "title": title, "content": content, "engine": "mock", **metadata}


class ProductSearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.searches = []
        self.models = []
        self.delay = 0
        self.unavailable = False
        self.failures = []
        self.custom = None
        self.draft = repair_draft()
        original = httpx.AsyncClient

        def client_factory(**kwargs):
            target = httpx.URL(kwargs["base_url"]).host
            return original(transport=httpx.MockTransport(self.search_stub if target == "searx.test" else self.ollama_stub), **kwargs)

        config = {
            "OLLAMA_BASE_URL": "http://ollama.test:11434",
            "OLLAMA_MODEL": _MODEL,
            "SEARXNG_BASE_URL": "http://searx.test:8888",
            "WEB_SEARCH_ENABLED": "false", "IMAGE_SEARCH_ENABLED": "false",
            "PRODUCT_SEARCH_ENABLED": "true", "PRODUCT_SEARCH_TIMEOUT": ".06",
        }
        lifecycle = app.router.lifespan_context(app)
        with patch.dict(os.environ, config), patch.object(httpx, "AsyncClient", side_effect=client_factory):
            await lifecycle.__aenter__()
        app.state.analysis.guides = ReviewedGuides()
        self.addAsyncCleanup(lifecycle.__aexit__, None, None, None)
        self.client = original(base_url="http://localhost", transport=httpx.ASGITransport(app=app))
        self.addAsyncCleanup(self.client.aclose)

    async def search_stub(self, request):
        args = dict(request.url.params)
        self.assertEqual(request.url.path, "/search")
        self.assertEqual(args.pop("categories"), "general")
        query = args.pop("q")
        self.assertEqual(args, {"format": "json", "language": "ko-KR", "safesearch": "2"})
        self.searches.append(query)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.unavailable:
            raise httpx.ConnectError("test disconnect", request=request)
        name = query.removesuffix(" 구매")
        if self.custom is None:
            hits = [
                hit("https://www.coupang.com/vp/products/1234567", f"{name} 제품", "판매가 12,900원",
                    thumbnail="http://192.168.0.10/sample.jpg"),
                hit("https://www.gmarket.co.kr/n/search?keyword=item", f"{name} 검색결과"),
            ]
        elif callable(self.custom):
            hits = self.custom(query)
        else:
            hits = self.custom
        return httpx.Response(200, json={"results": hits, "unresponsive_engines": self.failures})

    async def ollama_stub(self, request):
        payload = json.loads(request.content)
        self.models.append(payload)
        text = json.dumps(self.draft, ensure_ascii=False) if is_repair_format(payload) else "기존 일반 응답입니다."
        data = {"model": _MODEL, "message": {"role": "assistant", "content": text}, "done": True, "done_reason": "stop"}
        if payload["stream"]:
            return httpx.Response(200, content=json.dumps(data, ensure_ascii=False) + "\n")
        return httpx.Response(200, json=data)

    async def chat(self, question, **options):
        return (await self.client.post("/api/v1/chat", json={
            "messages": [{"role": "user", "content": question}], **options
        })).raise_for_status()

    async def direct(self, q, **params):
        return await self.client.get("/api/v1/search/products", params={"query": q, **params})

    async def test_direct_classifies_and_deduplicates_preserving_actual_urls(self):
        listing = "https://www.coupang.com/vp/products/1234567?utm_source=search"
        self.custom = [
            hit("https://www.gmarket.co.kr/n/search?keyword=spanner", "몽키스패너 검색결과", "최저가 7,000원"),
            hit("https://blog.naver.com/user/1", "몽키스패너 구매 안내"),
            hit("http://127.0.0.1/vp/products/1234567", "몽키스패너 제품"),
            hit("https://example.com/products/12345?next=http://127.0.0.1", "몽키스패너 제품"),
            hit(listing, "몽키스패너 10인치", "판매가 12,900원", thumbnail="http://10.1.1.1/x"),
            hit(listing.replace("search", "other"), "몽키스패너 10인치"),
            hit("https://prod.danawa.com/info/?pcode=274532", "몽키스패너 가격비교"),
            hit("https://www.coupang.com/vp/products/3456789", "십자 드라이버"),
        ]
        data = (await self.direct("몽키스패너")).raise_for_status().json()
        self.assertEqual([a["link_type"] for a in data["results"]], ["product_page", "comparison_page", "search_page"])
        item, comparison, search = data["results"]
        self.assertEqual((item["product_url"], item["price"], item["currency"], item["price_basis"]),
                         (listing, 12900, "KRW", "search_snippet"))
        self.assertEqual(item["verification_status"], "search_result_only")
        self.assertIsNone(item["availability"])
        self.assertIsNone(item["image_url"])
        self.assertTrue(all(row["price"] is None and row["product_url"] is None for row in (comparison, search)))
        cached = (await self.direct("몽키스패너", limit=1)).raise_for_status().json()
        self.assertEqual(len(cached["results"]), 1)
        self.assertTrue(cached["cached"])
        self.assertEqual(self.searches, ["몽키스패너 구매", "몽키스패너 구매 site:smartstore.naver.com",
                                         "몽키스패너 구매 site:gmarket.co.kr"])

    async def test_spec_filter_and_the_only_external_input(self):
        self.custom = [
            hit("https://store.hanssem.com/goods/12345", "싱크대 경첩 26mm"),
            hit("https://store.hanssem.com/goods/12346", "싱크대 경첩 35mm"),
            hit("https://store.hanssem.com/goods/12347", "가구 경첩 제품"),
            hit("https://store.hanssem.com/goods/12348", "싱크대 경첩 타공지그 35mm"),
        ]
        products = (await self.direct("김철수 고객 싱크대 경첩 35mm")).raise_for_status().json()["results"]
        self.assertEqual(self.searches, ["싱크대 경첩 35mm 구매", "싱크대 경첩 35mm 구매 site:coupang.com",
                                         "싱크대 경첩 35mm 구매 site:smartstore.naver.com"])
        self.assertEqual([p["specification_match"] for p in products], ["matched_in_search_metadata", "unconfirmed"])
        blocked = await self.direct("서울 테헤란로 152 싱크대 경첩")
        self.assertEqual(blocked.status_code, 400)
        self.assertEqual(len(self.searches), 3)

    async def test_online_hose_excludes_other_uses_and_both_channels_keep_online_results(self):
        bath = "https://www.coupang.com/vp/products/5134567"
        self.custom = [
            hit("https://www.coupang.com/vp/products/5134568", "세차용 샤워기 호스 10m", "판매가 9,000원"),
            hit("https://www.coupang.com/vp/products/5134569", "샤워기 호스용 고무 패킹"),
            hit(bath, "욕실 손샤워기 호스", "판매가 11,900원"),
            hit(bath + "?utm_source=fixture", "욕실 손샤워기 호스"),
        ]
        local = (await self.chat("부산 기장읍 주변 샤워기 호스 구매처 알려줘", product_search="on")).json()
        self.assertEqual(local["product_search_status"], "skipped")
        self.assertFalse(self.searches)
        online = (await self.chat("샤워기 호스 온라인 구매처 알려줘")).json()
        self.assertEqual([item["product_url"] for item in online["products"]], [bath])
        self.assertIsNone(online["tools"]["nearby"])
        both = (await self.chat("샤워기 호스 온라인 및 오프라인 구매처 알려줘")).json()
        self.assertEqual([item["product_url"] for item in both["products"]], [bath])
        self.assertIn("kakao_unconfigured", both["tools"]["nearby"]["errors"])
        online_only = (await self.chat("샤워기 호스 오프라인 구매처 말고 온라인으로만 찾아줘")).json()
        self.assertEqual([item["product_url"] for item in online_only["products"]], [bath])
        self.assertIsNone(online_only["tools"]["nearby"])
        self.assertFalse(online["products"][0]["availability"])

    async def test_auto_on_off_and_plain_stream_use_independent_modes(self):
        normal = (await self.chat("몽키스패너가 어떻게 생겼어?")).json()
        purchase = (await self.chat("몽키스패너 어디서 사?")).json()
        off = (await self.chat("몽키스패너 어디서 사?", product_search="off")).json()
        forced = await self.chat("드라이버가 어떻게 생겼어?", product_search="on", stream=True)
        events = [json.loads(line) for line in forced.text.splitlines()]
        self.assertEqual(normal["product_search_status"], "skipped")
        self.assertEqual(off["product_search_status"], "skipped")
        self.assertEqual(purchase["done_reason"], "product_search")
        self.assertTrue(purchase["product_search_used"])
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(events[-1]["answer"], "".join(event["content"] for event in events[:-1]))
        self.assertEqual(events[-1]["product_search_status"], "success")
        self.assertEqual(events[-1]["image_search_status"], "disabled")
        self.assertEqual(len(self.searches), 4)
        self.assertEqual(len(self.models), 2)

    async def test_merchant_and_specifications_follow_the_product_without_mixing_venues(self):
        def listings(query):
            if "site:search.shopping.naver.com" in query or "site:smartstore.naver.com" in query:
                return [
                    hit("https://smartstore.naver.com/bath/products/11232", "샤워기 호스 150cm", "판매가 7,000원"),
                    hit("https://smartstore.naver.com/bath/products/11233", "샤워기 호스 1.5m", "판매가 5,000원"),
                    hit("https://smartstore.naver.com/bath/products/11234", "샤워기 호스 2m", "판매가 3,000원"),
                    hit("https://www.coupang.com/vp/products/4321", "샤워기 호스 1.5m", "판매가 1,000원"),
                ]
            return [
                hit("https://www.coupang.com/vp/products/4321", "샤워기 호스 1.5m", "판매가 1,000원"),
                hit("https://dr-piel.com/drpiel_total/?idx=895", "닥터피엘 샤워기 호스"),
            ]

        self.custom = listings
        history = []
        results = []
        for text in ("샤워기 호스 온라인 구매처 알려줘", "쿠팡에서 찾아줘", "네이버 쇼핑에서도 찾아줘",
                     "1.5m짜리로 찾아줘", "더 저렴한 제품은?"):
            history.append({"role": "user", "content": text})
            reply = (await self.client.post("/api/v1/chat", json={"messages": history})).raise_for_status().json()
            history.append({"role": "assistant", "content": reply["answer"]})
            results.append(reply)
        self.assertEqual({item["merchant_id"] for item in results[1]["products"]}, {"coupang"})
        self.assertEqual({item["merchant_id"] for item in results[2]["products"]}, {"naver"})
        self.assertEqual({item["specification_match"] for item in results[3]["products"]}, {"matched_in_search_metadata"})
        self.assertEqual(results[3]["product_queries"], ["샤워기 호스 1.5m 구매 site:smartstore.naver.com"])
        self.assertEqual([item["price"] for item in results[4]["products"]], [5000, 7000])
        self.assertIn("배송비와 옵션", results[4]["answer"])
        self.assertFalse(self.models)

    async def test_requested_merchant_search_page_is_separate_when_no_details_were_found(self):
        self.custom = []
        data = (await self.chat("쿠팡에서 샤워기 호스 1.5m 온라인 구매처 알려줘")).json()
        self.assertEqual(data["product_search_status"], "no_results")
        self.assertFalse(data["products"] or data["product_search_used"])
        self.assertEqual(data["product_queries"], ["샤워기 호스 1.5m 구매 site:coupang.com", "샤워기 호스 구매 site:coupang.com"])
        link, = data["merchant_search_links"]
        self.assertEqual(link["link_type"], "search_page")
        self.assertTrue(link["url"].startswith("https://www.coupang.com/np/search?"))
        self.assertIn("공식 상품 검색 페이지", data["display_answer"])
        count = len(self.searches)
        data = (await self.chat("쿠팡에서 찾아줘")).json()
        self.assertEqual(data["done_reason"], "context_required")
        self.assertEqual(len(self.searches), count)

    async def test_suspended_search_engines_return_official_links_without_more_store_probes(self):
        self.custom = []
        self.failures = [["duckduckgo", "Suspended: CAPTCHA"], ["google cse", "Suspended: too many requests"]]
        data = (await self.chat("샤워기 호스 온라인 구매처 알려줘")).json()
        self.assertEqual(self.searches, ["샤워기 호스 구매"])
        self.assertEqual(data["product_search_status"], "error")
        self.assertTrue(data["merchant_search_links"])
        attempt, = data["product_attempts"]
        self.assertEqual(attempt["provider_candidates"], 0)
        self.assertEqual({engine["reason"] for engine in attempt["engine_failures"]}, {"captcha", "rate_limited"})

    async def test_verified_repair_links_items_and_reuses_a_single_model_call(self):
        self.draft = shower_guide()
        self.draft["guide"]["tools"].extend(["조절식 스패너", "고무 패킹"])
        reply = await self.chat("샤워기 호스 교체 방법 알려줘.", stream=True, web_search="off", image_search="off")
        *_, done = [json.loads(line) for line in reply.text.splitlines()]
        report = done["repair_result"]
        items = report["tools"] + report["parts"]
        self.assertEqual(report["recommended_action"], "self_repair")
        self.assertEqual(len(report["tools"]), 1)
        self.assertEqual(len(items), 3)
        self.assertEqual(len(self.searches), 2)
        self.assertEqual(len(self.models), 1)
        packing = next(item for item in report["parts"] if item["name"] == "고무 패킹")
        self.assertIn("포함되거나 내장", packing["purchase_condition"])
        self.assertFalse(packing["product_ids"])
        self.assertEqual({item["id"] for item in items if item != packing}, {group["item_id"] for group in done["product_groups"]})
        self.assertTrue(all(group["compatibility_status"] == "unverified" for group in done["product_groups"]))
        self.assertTrue(all(item["product_ids"] for item in items if item != packing))

    async def test_unknown_or_hazard_does_not_recommend_parts(self):
        self.draft = shower_guide()
        for question in ("싱크대 경첩 교체 방법 알려줘.", "싱크대 경첩이 고장났어요. 경첩 사야 해요?",
                         "콘센트에서 타는 냄새가 나요. 드라이버 어디서 살까요?"):
            data = (await self.chat(question, product_search="on")).json()
            self.assertIn(data["repair_result"]["recommended_action"], {"needs_more_info", "complex"})
            self.assertEqual(data["product_search_status"], "blocked")
            self.assertEqual(data["products"], [])
        self.assertEqual(self.searches, [])

    async def test_product_error_and_timeout_preserve_repair_analysis(self):
        self.draft = shower_guide()
        self.unavailable = True
        data = (await self.chat("샤워기 호스 교체 방법 알려줘.")).json()
        self.assertEqual(data["repair_result"]["recommended_action"], "self_repair")
        self.assertEqual(data["product_search_status"], "unavailable")
        self.delay = .3
        timed = (await self.direct("싱크대 경첩")).raise_for_status().json()
        self.assertEqual(timed["status"], "timeout")
        self.assertEqual(timed["results"], [])

    async def test_engine_failure_differs_from_empty_and_opens_swagger(self):
        self.custom = []
        self.failures = [["google cse", "CAPTCHA"]]
        data = (await self.direct("몽키스패너")).raise_for_status().json()
        self.assertEqual(data["status"], "error")
        self.assertEqual(data["failed_engines"], ["google cse"])
        self.failures = []
        data = (await self.direct("몽키스패너")).raise_for_status().json()
        self.assertEqual(data["status"], "no_results")
        spec = (await self.client.get("/openapi.json")).raise_for_status().json()
        self.assertIn("/api/v1/search/products", spec["paths"])
        self.assertIn("product_search", spec["components"]["schemas"]["ChatRequest"]["properties"])

    async def test_search_page_only_is_partial(self):
        self.custom = [hit("https://www.gmarket.co.kr/n/search?keyword=hinge", "싱크대 경첩 검색결과")]
        result = (await self.direct("싱크대 경첩")).raise_for_status().json()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["results"][0]["link_type"], "search_page")
