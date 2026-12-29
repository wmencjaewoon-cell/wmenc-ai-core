import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app.as_analysis.reviewed_guides import ReviewedGuides
from app.main import app
from app.product_pages import PublicProductPages
from repair_fixtures import review_fixture, is_repair_format, repair_draft, shower_guide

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
            "PRODUCT_SEARCH_ENABLED": "true", "PRODUCT_SEARCH_TIMEOUT": ".12", "PRODUCT_PAGE_METADATA_ENABLED": "false",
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
        query = args.pop("q")
        if " site:" in query:
            self.assertLessEqual(set(args.pop("engines").split(",")), {"naver", "yahoo", "bing", "google"})
        else:
            self.assertEqual(args.pop("categories"), "general")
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
        if review := review_fixture(self, request):
            return review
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

    async def test_direct_deduplicates_detail_urls_and_keeps_product_options(self):
        clean_listing = "https://www.coupang.com/vp/products/1234567?itemId=431&vendorItemId=773"
        listing = clean_listing + "&sourceType=srp_product_ads&utm_source=search"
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
        item, = data["results"]
        self.assertEqual(item["link_type"], "product_page")
        self.assertEqual((item["product_url"], item["price"], item["currency"], item["price_basis"]),
                         (clean_listing, 12900, "KRW", "search_snippet"))
        self.assertEqual(item["source_url"], clean_listing)
        self.assertEqual(item["listing_number"], "1234567")
        self.assertEqual(item["verification_status"], "search_result_only")
        self.assertIsNone(item["availability"])
        self.assertIsNone(item["image_url"])
        self.assertEqual(data["attempts"][0]["indexed_detail_pages"], 3)
        self.assertEqual(data["attempts"][0]["exclusions"], {
            "unrecognized_product_page": 1, "invalid_url": 2, "product_mismatch": 1, "duplicate": 1,
        })
        before = list(self.searches)
        cached = (await self.direct("몽키스패너", limit=1)).raise_for_status().json()
        self.assertEqual(len(cached["results"]), 1)
        self.assertTrue(cached["cached"])
        self.assertEqual(self.searches, before)
        self.assertIn("몽키스패너 site:item.gmarket.co.kr", self.searches)

    async def test_spec_filter_and_the_only_external_input(self):
        self.custom = [
            hit("https://store.hanssem.com/goods/12345", "싱크대 경첩 26mm"),
            hit("https://store.hanssem.com/goods/12346", "싱크대 경첩 35mm"),
            hit("https://store.hanssem.com/goods/12347", "가구 경첩 제품"),
            hit("https://store.hanssem.com/goods/12348", "싱크대 경첩 타공지그 35mm"),
        ]
        products = (await self.direct("김철수 고객 싱크대 경첩 35mm")).raise_for_status().json()["results"]
        self.assertEqual(self.searches[0], "싱크대 경첩 35mm 구매")
        self.assertTrue(all(query.startswith("싱크대 경첩 35mm ") for query in self.searches))
        before = list(self.searches)
        self.assertEqual([p["specification_match"] for p in products], ["matched_in_search_metadata", "unconfirmed"])
        blocked = await self.direct("서울 테헤란로 152 싱크대 경첩")
        self.assertEqual(blocked.status_code, 400)
        self.assertEqual(self.searches, before)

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
        self.assertEqual(self.searches.count("드라이버 구매"), 1)
        self.assertIn("몽키스패너 site:item.gmarket.co.kr", self.searches)
        self.assertLessEqual(len(self.searches), 8)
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
        self.assertEqual(results[3]["product_queries"], ["샤워기 호스 1.5m site:smartstore.naver.com"])
        self.assertEqual([item["price"] for item in results[4]["products"]], [5000, 7000])
        self.assertIn("배송비와 옵션", results[4]["answer"])
        self.assertFalse(self.models)

    async def test_requested_merchant_search_page_is_separate_when_no_details_were_found(self):
        self.custom = []
        data = (await self.chat("쿠팡에서 샤워기 호스 1.5m 온라인 구매처 알려줘")).json()
        self.assertEqual(data["product_search_status"], "no_results")
        self.assertFalse(data["products"] or data["product_search_used"])
        self.assertEqual(data["product_queries"], [
            "샤워호스 1.5m site:www.coupang.com/vp/products", "샤워기 호스 1.5m site:www.coupang.com/vp/products",
        ])
        link, = data["merchant_search_links"]
        self.assertEqual(link["link_type"], "search_page")
        self.assertTrue(link["url"].startswith("https://www.coupang.com/np/search?"))
        self.assertIn("공식 상품 검색 페이지", data["display_answer"])
        count = len(self.searches)
        data = (await self.chat("쿠팡에서 찾아줘")).json()
        self.assertEqual(data["done_reason"], "context_required")
        self.assertEqual(len(self.searches), count)

    async def test_retry_preserves_store_spec_image_and_option_evidence_across_recall(self):
        listing = "https://www.coupang.com/vp/products/123450?itemId=42&vendorItemId=777"
        asset = "https://thumbnail.coupangcdn.com/item.jpg"

        def indexed(query):
            hits = [hit("https://smartstore.naver.com/shop/products/312345", "샤워기 호스 2m"),
                    hit("https://www.coupang.com/vp/products/123440", "샤워기 호스 3m")]
            if query.startswith("샤워기 호스 2m site:www.coupang.com/"):
                hits.extend([
                    hit(listing, "샤워기 호스 2m", "판매가 8,900원"),
                    hit(listing.replace("itemId=42", "itemId=43"), "샤워기 호스 2m",
                        thumbnail="https://thumbnail.coupangcdn.com/other.jpg"),
                    hit(listing + "&utm_source=test", "샤워기 호스 2m", thumbnail=asset),
                ])
            return hits

        self.custom = indexed
        previous, results = [], []
        for prompt in ("쿠팡에서 샤워기 호스 2m 찾아줘", "이전에 찾았던 호스 길이는?", "이전에 구매하려던 곳은?",
                       "다시 찾아줘", "네이버에서 찾아줘"):
            previous.append({"role": "user", "content": prompt})
            reply = await self.chat(prompt, messages=previous, stream=True)
            done = json.loads(reply.text.splitlines()[-1])
            self.assertEqual((done["type"], done["completion_status"]), ("done", "complete"))
            results.append(done)
            previous.append({"role": "assistant", "content": done["answer"]})
        first, length, store, repeat, changed = results
        self.assertIn("naver", first["product_attempts"][1]["engines"])
        for response in (first, repeat):
            item, = response["products"]
            self.assertEqual((item["product_url"], item["image_url"], item["price"]), (listing, asset, 8900))
            self.assertEqual(item["image_evidence"]["source_url"], listing)
            self.assertTrue(item["fallback_search_url"].startswith("https://www.coupang.com/np/search?"))
        for response, fact in ((length, "2m"), (store, "쿠팡")):
            self.assertIn(fact, response["answer"])
            self.assertFalse(response["product_queries"] or response["products"])
        self.assertEqual(changed["product_queries"], ["샤워기 호스 2m site:smartstore.naver.com"])
        self.assertEqual([item["merchant_id"] for item in changed["products"]], ["naver"])
        self.assertFalse(self.models)

    async def test_implicit_product_lookup_resolves_merchant_price_and_dimension_across_turns(self):
        self.custom = [
            hit("https://www.coupang.com/vp/products/12001?itemId=44", "PVC 샤워호스 200cm", "판매가 14,000원"),
            hit("https://www.coupang.com/vp/products/12002", "메탈 샤워기 호스 2m", "판매가 8,000원",
                thumbnail="https://thumbnail.coupangcdn.com/fixture.jpg"),
            hit("https://www.coupang.com/vp/products/12003", "샤워기 호스 3m", "판매가 9,000원"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=12004", "샤워기 호스 2m", "판매가 4,000원"),
        ]
        history = []
        rows = []
        prompts = ("샤워기 호스 2m 찾아줘", "쿠팡에서 찾아줘", "더 싼 거 찾아줘", "3m짜리로 찾아줘",
                   "1만원 이하로 찾아줘", "2m짜리로 찾아줘")
        with patch.object(app.state.settings, "web_search_enabled", True):
            for text in prompts:
                history.append({"role": "user", "content": text})
                reply = await self.chat(text, messages=history, stream=True)
                *deltas, done = [json.loads(line) for line in reply.text.splitlines()]
                self.assertEqual((done["type"], done["done_reason"], done["search_status"]), ("done", "product_search", "skipped"))
                self.assertEqual(done["answer"], "".join(delta["content"] for delta in deltas))
                rows.append(done)
                history.append({"role": "assistant", "content": done["answer"]})
        self.assertIn("샤워기 호스 2m 구매", rows[0]["product_queries"])
        self.assertEqual(rows[1]["product_queries"], ["샤워호스 2m site:www.coupang.com/vp/products"])
        self.assertEqual([item["price"] for item in rows[2]["products"]], [8000, 14000])
        self.assertEqual(rows[3]["product_queries"], ["샤워호스 3m site:www.coupang.com/vp/products"])
        self.assertEqual([item["price"] for item in rows[4]["products"]], [9000])
        only, = rows[5]["products"]
        self.assertEqual((only["merchant_id"], only["price"], only["link_status"]), ("coupang", 8000, "search_result_only"))
        self.assertTrue(only["image_url"] and only["fallback_search_url"])
        self.assertTrue(rows[5]["product_price_order"])
        self.assertFalse(self.models)

    async def test_product_recommendations_use_named_subject_and_square_size_without_a_purchase_keyword(self):
        self.custom = [
            hit("https://item.gmarket.co.kr/Item?goodsCode=123450", "포세린 타일 60x60cm"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123451", "포세린 타일 30x30cm"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123452", "35mm 싱크대 경첩"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123453", "원목 상판 DIY 테이블 자재", "판매가 22,000원"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123454", "테이블 다리 받침대"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123455", "상판접이식 테이블 완제품"),
            hit("https://www.coupang.com/vp/products/123456", "접이식 박스 원목 상판 캠핑 테이블 - 캠핑 테이블 | 쿠팡"),
        ]
        for query, listing, terms in (
            ("600각 포세린 타일 찾아줘", "123450", "타일 600x600mm 포세린 구매"),
            ("싱크대 경첩 추천해줘", "123452", "싱크대 경첩 구매"),
            ("저렴한 테이블 상판 자재 추천해줘", "123453", "테이블 상판 구매"),
        ):
            with self.subTest(query=query):
                done = (await self.chat(query)).json()
                self.assertEqual(done["done_reason"], "product_search")
                self.assertEqual([item["listing_number"] for item in done["products"]], [listing])
                self.assertEqual(done["product_queries"][0], terms)
        self.assertFalse(self.models)

    async def test_needed_parts_followup_uses_reviewed_repair_and_only_part_cards(self):
        app.state.analysis.guides = ReviewedGuides.load(None)
        initial = (await self.chat("샤워기 호스 교체 방법 알려줘")).json()
        before = len(self.searches)
        followup = (await self.chat("필요한 부품도 찾아줘", messages=[
            {"role": "user", "content": "샤워기 호스 교체 방법 알려줘"},
            {"role": "assistant", "content": initial["answer"]},
            {"role": "user", "content": "필요한 부품도 찾아줘"},
        ])).json()
        self.assertEqual((initial["done_reason"], followup["done_reason"]), ("reviewed_guide", "reviewed_guide"))
        self.assertEqual(followup["tools"]["followup"]["action"], "purchase")
        self.assertEqual({group["type"] for group in followup["product_groups"]}, {"part"})
        self.assertTrue(any("site:" in query for query in self.searches[before:]))
        self.assertFalse(followup["repair_result"]["repair_steps"] or followup["repair_result"]["tools"] or self.models)

    async def test_suspended_search_engines_return_official_links_without_more_store_probes(self):
        self.custom = []
        self.failures = [["naver", "Suspended: CAPTCHA"], ["yahoo", "Suspended: too many requests"]]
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
        self.custom = [
            hit("https://www.gmarket.co.kr/n/search?keyword=hinge", "싱크대 경첩 검색결과"),
            hit("https://prod.danawa.com/info/?pcode=274532", "싱크대 경첩 가격비교"),
        ]
        result = (await self.direct("싱크대 경첩")).raise_for_status().json()
        self.assertEqual(result["status"], "partial")
        self.assertEqual([p["link_type"] for p in result["results"]], ["comparison_page", "search_page"])
        self.assertTrue(all(p["price"] is None and p["product_url"] is None for p in result["results"]))

    async def test_all_marketplace_links_keep_listing_and_option_identifiers(self):
        urls = {
            "coupang": ("https://www.coupang.com/vp/products/112345?itemId=98&vendorItemId=76&searchId=99&clickEventId=trace",
                        "https://www.coupang.com/vp/products/112345?itemId=98&vendorItemId=76", "112345"),
            "gmarket": ("https://item.gmarket.co.kr/Item?goodsCode=223456&jaehuid=321&optionId=AB-7",
                        "https://item.gmarket.co.kr/Item?goodsCode=223456&optionId=AB-7", "223456"),
            "auction": ("https://itempage3.auction.co.kr/DetailView.aspx?ItemNo=A334567&frm3=V2",
                        "https://itempage3.auction.co.kr/DetailView.aspx?ItemNo=A334567", "A334567"),
            "11st": ("https://www.11st.co.kr/products/445678?checkCtlgPrd=true&trTypeCd=24",
                     "https://www.11st.co.kr/products/445678?checkCtlgPrd=true", "445678"),
            "naver": ("https://smartstore.naver.com/shop/products/556789?NaPm=trace&selectedOptionId=AB%2D9",
                      "https://smartstore.naver.com/shop/products/556789?selectedOptionId=AB%2D9", "556789"),
            "daiso": ("https://prdm.daisomall.co.kr/pd/pdl/SCR_PDL_0001?pdNo=667890&recmYn=N&srsltid=abc",
                      "https://prdm.daisomall.co.kr/pd/pdl/SCR_PDL_0001?pdNo=667890&recmYn=N", "667890"),
        }
        self.custom = [
            hit(raw, "메탈 오토락 줄자 3m | 다이소 | 측정/측량도구 | 1,000원 -..." if key == "daiso" else "메탈 오토락 줄자 3m")
            for key, (raw, _, _) in urls.items()
        ] + [
            hit("https://link.coupang.com/a/Example", "메탈 오토락 줄자 3m"),
            hit("https://cr3.shopping.naver.com/v2/bridge/searchGate?nv_mid=556789", "메탈 오토락 줄자 3m"),
            hit("https://item.gmarket.co.kr/Item?optionId=823456", "메탈 오토락 줄자 3m"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=223456&goodscode=445566", "메탈 오토락 줄자 3m"),
        ]
        data = (await self.direct("줄자", limit=10)).raise_for_status().json()
        self.assertEqual({item["merchant_id"] for item in data["results"]}, set(urls))
        self.assertEqual(data["attempts"][0]["exclusions"]["redirect_link"], 2)
        self.assertEqual(data["attempts"][0]["exclusions"]["invalid_url"], 1)
        for item in data["results"]:
            _, clean, number = urls[item["merchant_id"]]
            self.assertEqual((item["product_url"], item["listing_number"], item["link_status"]),
                             (clean, number, "search_result_only"))
        self.assertEqual({link["product_title"] for link in data["merchant_search_links"]}, {"메탈 오토락 줄자 3m"})
        self.assertEqual(len(data["merchant_search_links"]), 6)

    async def test_price_requires_a_consistent_amount_on_the_listing(self):
        self.custom = [
            hit("https://www.daisomall.co.kr/pd/pdr/SCR_PDR_0001?pdNo=11111", "오토락 줄자 3m | 다이소 | 측정도구 | 1,000원 - 다이소..."),
            hit("https://item.gmarket.co.kr/Item?goodsCode=22222", "오토락 줄자 3m", "판매가 3,000원, 5m 옵션 상품 가격 5,000원"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=33333", "오토락 줄자 3m",
                "3,000원판매가최대 5% 추가 적립 · 150원 · 시작하기최대 7% 추가 적립 · 210원 · 혜택받기"),
            hit("https://www.daisomall.co.kr/pd/pdr/SCR_PDR_0001?pdNo=44444", "오토락 줄자 3m | 다이소 | 측정도구 | 3,..."),
        ]
        data = (await self.direct("줄자 3m")).raise_for_status().json()
        self.assertEqual({p["listing_number"]: p["price"] for p in data["results"]},
                         {"11111": 1000, "22222": None, "33333": 3000, "44444": None})
        self.assertTrue(all(p["price_basis"] == "search_snippet" for p in data["results"] if p["price"]))

    async def test_stream_keeps_the_card_and_official_search_after_an_access_denial_page(self):
        listing = "https://www.coupang.com/vp/products/1234567?itemId=19&utm_source=fixture"
        asset = "https://thumbnail.coupangcdn.com/image/fixture.jpg"
        self.custom = [hit(listing, "PVC 샤워기 호스 1.5m", "판매가 5,000원", thumbnail=asset)]
        pages = PublicProductPages()
        with (patch.object(app.state.settings, "product_search_timeout", 1.0),
              patch.object(app.state.products._provider, "_pages", pages),
              patch.object(pages, "_get", side_effect=[
                  (200, "User-agent: *\nDisallow:\n"),
                  (200, "<title>쿠팡</title><p>요청하신 페이지의 사용권한이 없습니다.</p>"),
              ])):
            response = await self.chat("쿠팡에서 샤워기 호스 온라인 구매처 알려줘", stream=True)
        done = json.loads(response.text.splitlines()[-1])
        item, = done["products"]
        fallback, = done["merchant_search_links"]
        self.assertEqual((done["type"], done["done_reason"]), ("done", "product_search"))
        self.assertEqual((item["image_url"], item["price_basis"]), (asset, "search_snippet"))
        self.assertIsNone(item["product_url"])
        self.assertEqual(item["link_status"], "access_restricted")
        self.assertEqual(fallback["product_title"], "PVC 샤워기 호스 1.5m")
        self.assertEqual(item["fallback_search_url"], fallback["url"])
        self.assertEqual(item["preferred_url"], fallback["url"])
        self.assertIn("공식 검색 링크도 열리지 않으면", done["display_answer"])
        self.assertIn("`샤워기 호스`", done["display_answer"])
        self.assertFalse(self.models)

    async def test_restricted_links_offer_one_copyable_search_with_the_users_specification(self):
        self.custom = [hit(f"https://www.coupang.com/vp/products/{number}", title)
                       for number, title in ((123450, "스텐 샤워호스 200cm"), (123451, "PVC 샤워기 호스 2m"))]
        pages = PublicProductPages()
        with (patch.object(app.state.settings, "product_search_timeout", 1.0),
              patch.object(app.state.products._provider, "_pages", pages),
              patch.object(pages, "_get", return_value=(403, None)) as fetch):
            data = (await self.chat("쿠팡에서 샤워기 호스 2m 찾아줘")).json()
        self.assertEqual(len(data["products"]), 2)
        for field in ("answer", "display_answer"):
            guidance = data[field].split("공식 상품 검색 페이지")[0]
            self.assertEqual(guidance.count("`샤워기 호스 2m`"), 1)
            self.assertNotIn("먼저 이용", guidance)
            self.assertNotIn("200cm", guidance)
        fetch.assert_awaited_once_with("https://www.coupang.com/robots.txt", 65536)

    async def test_robots_restriction_prefers_search_but_preserves_auction_browser_option(self):
        url = "https://itempage3.auction.co.kr/DetailView.aspx?itemno=B1234567&optNo=81"
        self.custom = [hit(url.replace("&", "&amp;") + "&amp;frm3=engine", "스텐 줄자 3m - 옥션")]
        pages = PublicProductPages()
        with (patch.object(app.state.settings, "product_search_timeout", 1.0),
              patch.object(app.state.products._provider, "_pages", pages),
              patch.object(pages, "_get", return_value=(403, None)) as fetch):
            data = (await self.direct("옥션에서 줄자 3m 찾아줘")).raise_for_status().json()
        item, = data["results"]
        self.assertEqual(item["product_url"], url)
        self.assertEqual(item["source_url"], url)
        self.assertEqual(item["preferred_url"], item["fallback_search_url"])
        self.assertTrue(item["preferred_url"].startswith("https://browse.auction.co.kr/search?"))
        self.assertEqual(item["link_evidence"]["reason"], "robots_access_denied")
        fetch.assert_awaited_once_with("https://itempage3.auction.co.kr/robots.txt", 65536)

    async def test_illustrated_listing_uses_its_own_id_and_preserves_price_order(self):
        base = "https://www.coupang.com/vp/products/"
        asset = "https://thumbnail.coupangcdn.com/image/fixture.jpg"
        self.custom = lambda query: [
            hit(base + str(i), "스텐 줄자 3m", f"판매가 {i}원") for i in range(1000, 1005)
        ] + [hit(base + "1005", "다른 스텐 줄자 3m", thumbnail=asset)]
        provider = app.state.products._provider
        with (patch.object(app.state.settings, "product_search_timeout", 6),
              patch.object(provider, "_images") as images):
            async def passthrough(items, *_):
                return items, {}
            images.enrich = AsyncMock(side_effect=passthrough)
            normal = (await self.chat("쿠팡에서 줄자 3m 찾아줘")).json()["products"]
            cheap = (await self.chat("쿠팡에서 저렴한 줄자 3m 찾아줘")).json()["products"]
        pictured, = [p for p in normal if p["image_url"]]
        self.assertEqual((pictured["product_url"], pictured["image_url"]), (base + "1005", asset))
        self.assertEqual([p["price"] for p in cheap], list(range(1000, 1005)))

    async def test_detail_scopes_find_alphanumeric_and_mobile_offers_without_counting_store_links(self):
        def listings(query):
            if "site:itempage3.auction.co.kr" in query:
                return [hit("https://itempage3.auction.co.kr/DetailView.aspx?ItemNo=D123456",
                            "욕실 스텐 샤워호스 1.5M", "2,100원판매가최대 5% 추가 적립"),
                        hit("https://itempage3.auction.co.kr/DetailView.aspx?itemno=d123456",
                            "욕실 스텐 샤워호스 1.5M")]
            if "site:item.gmarket.co.kr" in query:
                image = "https://search.pstatic.net/sunny?src=https%3A%2F%2Fsinbad-img.gmarket.com%2Fsample.jpg"
                return [hit("https://item.gmarket.co.kr/Item?goodsCode=123456", "샤워호스 PVC 1.5m", thumbnail=image),
                        hit("https://m.gmarket.co.kr/vi/product/123456", "샤워호스 PVC 1.5m")]
            if "site:www.coupang.com/vp/products" in query:
                self.assertIn("샤워호스 1.5m", query)
                return [hit("https://www.coupang.com/vp/products/123456", "샤워호스 연결 부품 1.5m 전용"),
                        hit("https://www.coupang.com/vp/products/123457", "샤워호스 2m"),
                        hit("https://www.coupang.com/vp/products/123458", "메탈 샤워호스 150cm")]
            return [hit("https://search.shopping.naver.com/ns/search?query=fixture", "샤워호스 검색결과")]

        self.custom = listings
        result = (await self.direct("샤워기 호스 1.5m")).raise_for_status().json()
        self.assertEqual({item["merchant_id"] for item in result["results"]}, {"coupang", "gmarket", "auction"})
        self.assertTrue(all(item["link_type"] == "product_page" for item in result["results"]))
        self.assertEqual([item["price"] for item in result["results"] if item["price"]], [2100])
        self.assertEqual(sum(bool(item["image_url"]) for item in result["results"]), 1)
        links = result["merchant_search_links"]
        self.assertEqual({link["merchant_id"] for link in links if link["product_id"] is None}, {"naver", "11st"})
        per_product = {link["product_id"]: link for link in links if link["product_id"] is not None}
        self.assertEqual(set(per_product), {item["id"] for item in result["results"]})
        for item in result["results"]:
            self.assertEqual(per_product[item["id"]]["url"], item["fallback_search_url"])
            self.assertEqual(per_product[item["id"]]["link_status"], "official_search")
        attempt = next(attempt for attempt in result["attempts"] if attempt["merchant_id"] == "coupang")
        self.assertEqual(attempt["indexed_detail_pages"], 3)
        self.assertEqual(attempt["detail_pages"], 1)
        self.assertEqual(attempt["exclusions"], {"product_mismatch": 1, "specification_mismatch": 1})

    async def test_building_materials_exclude_accessories_and_match_requested_dimensions_and_finish(self):
        self.custom = [
            hit("https://item.gmarket.co.kr/Item?goodsCode=123456", "포세린 타일 60×60cm"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123457", "포세린 타일 300x300mm"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123458", "타일 스펀지"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123459", "컬러 타일 자석 블럭"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123460", "벽면용 수성페인트 4L"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123461", "실외 유성페인트 4000ml"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123462", "문화 페인트 마카"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123463", "페인트통 4L 빈깡통"),
            hit("https://store.ohou.se/goods/123464", "건축용 스크래퍼 페인트제거 750mm"),
            hit("https://www.coupang.com/vp/products/123465", "KCC 워터씰 발수코팅 4000ml - 수성페인트 | 쿠팡"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123466", "수성 페인트용 건축용 마카펜"),
            hit("https://www.coupang.com/vp/products/123467", "건축용 수성페인트 4L - 유리발수코팅제 | 쿠팡"),
            hit("https://www.coupang.com/vp/products/123468", "노루페인트 폴리에스테르 그린퍼티"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123469", "크랙 보수 페인트도장가능실란트 실리콘"),
            hit("https://item.gmarket.co.kr/Item?goodsCode=123470", "노루페인트 바니쉬"),
        ]
        tile, = (await self.direct("포세린 타일 600mm × 600mm")).raise_for_status().json()["results"]
        paint, = (await self.direct("수성 페인트 4000ml")).raise_for_status().json()["results"]
        self.assertEqual(tile["specification_match"], "matched_in_search_metadata")
        self.assertEqual(tile["material"], "포세린")
        self.assertEqual(paint["specification_match"], "matched_in_search_metadata")
        self.assertIn("수성페인트 4L", paint["title"])

    async def test_general_engine_failures_leave_other_engines_available_to_find_offers(self):
        self.failures = [["google", "Suspended: access denied"], ["brave", "Suspended: too many requests"]]
        self.custom = lambda q: [hit("https://item.gmarket.co.kr/Item?goodsCode=123456", "석고보드 9.5mm")] if (
            "site:item.gmarket.co.kr" in q
        ) else []
        data = (await self.direct("석고보드")).raise_for_status().json()
        self.assertEqual([item["merchant_id"] for item in data["results"]], ["gmarket"])
        self.assertEqual(data["status"], "partial")
        attempt = next(attempt for attempt in data["attempts"] if attempt["merchant_id"] == "coupang")
        self.assertEqual(attempt["engines"], ["yahoo", "bing"])
