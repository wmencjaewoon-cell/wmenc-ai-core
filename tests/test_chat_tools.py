import json
import unittest
from datetime import datetime
from unittest.mock import patch
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx

from app.config import Settings
from app.main import app
from app.news import parse_official_press
from app.news_http import PublicNewsClient
from app.product_catalog import retail_groups
from app.schemas import SearchSource
from test_supabase_context import _ORIGIN, _PUBLISHABLE, _USER_A, _USER_B, bearer, token_for

HOME = UUID("8e0af108-e142-43fb-964a-802fa1e881a1")
CLOCK = datetime(2026, 12, 10, 14, 38, tzinfo=ZoneInfo("Asia/Seoul"))


class NewsSourceTests(unittest.TestCase):
    def test_policy_list_reads_only_labeled_ministry_publication_dates_and_real_article_ids(self):
        row = (
            '<a href="/briefing/pressReleaseView.do?newsId=123&amp;startDate=2025-12-10">'
            '<span class="text"><strong>건축 포럼 개최일 2026-12-11</strong><span class="lead">요약</span>'
            '<span class="source"><span>2026-12-09</span><span>국토교통부</span></span></span></a>'
        )
        entries = parse_official_press(row + row.replace("국토교통부", "다른 발행처"))
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].published_date, "2026-12-09")
        self.assertEqual(entries[0].url, "https://www.korea.kr/briefing/pressReleaseView.do?newsId=123")


class NearbyStoreTests(unittest.TestCase):
    def test_materials_tools_and_supplies_use_product_specific_store_groups(self):
        for item, expected in (("수전", "수도 자재점"), ("패킹", "욕실용품점"), ("문손잡이", "철물점"),
                               ("가구 경첩", "가구 부속 전문점"), ("타일", "타일 매장"),
                               ("전구", "조명 매장"), ("몽키스패너", "공구점"), ("건축자재", "건축자재")):
            with self.subTest(item=item):
                self.assertIn(expected, [query for group in retail_groups(item) for query in group.primary])


class ChatToolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(PublicNewsClient, "fetch", return_value=None))
        self.transport_log = []
        self.news_queries = []
        self.model_calls = []
        self.home_owner = _USER_A
        self.home_exists = True
        self.saved_location = False
        self.saved_radius = None
        self.kma_code = "00"
        self.kma = []
        self.kakao = []
        self.place_responses = {}
        self.news_hits = []
        self.news_failure = None
        self.home_queries = []
        self.settings = Settings(
            OLLAMA_BASE_URL="http://ollama.test", SEARXNG_BASE_URL="http://searx.test", PRODUCT_SEARCH_ENABLED=False,
            IMAGE_SEARCH_ENABLED=False, KMA_SERVICE_KEY="sample+weather/key=", KAKAO_REST_API_KEY="sample-kakao-key",
            SUPABASE_URL=_ORIGIN, SUPABASE_PUBLISHABLE_KEY=_PUBLISHABLE, SUPABASE_ENABLED=True,
            WM_AI_WEB_TEST_ENABLED=True, WM_AI_WEB_ALLOW_ALL_USERS=True,
        )
        actual_client = httpx.AsyncClient

        def factory(**kwargs):
            return actual_client(transport=httpx.MockTransport(self.external), **kwargs)

        self.enterContext(patch("app.main.load_settings", return_value=self.settings))
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=factory))
        self.enterContext(patch("app.system_context.datetime")).now.return_value = CLOCK
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.http = await self.enterAsyncContext(actual_client(base_url="http://127.0.0.1", transport=httpx.ASGITransport(app=app)))
        self.auth = bearer(token_for(_USER_A))

    def external(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        params = dict(request.url.params)
        self.transport_log.append((host, path))
        if host == "apis.data.go.kr":
            return self.weather_stub(path, params)
        if host == "dapi.kakao.com":
            self.assertEqual(request.headers["Authorization"], "KakaoAK sample-kakao-key")
            return self.places_stub(path, params)
        if host == httpx.URL(_ORIGIN).host:
            self.assertEqual(request.headers["Authorization"], self.auth["Authorization"])
            if path == "/auth/v1/user":
                return httpx.Response(200, json={"id": _USER_A, "role": "authenticated"})
            if path == "/rest/v1/profiles" and self.saved_location:
                return httpx.Response(200, json=[{"id": _USER_A, "status": "active"}])
            if path == "/rest/v1/user_region_settings":
                self.assertEqual(params["user_id"], f"eq.{_USER_A}")
                rows = [{"user_id": _USER_A, "active_region_id": None, "radius_km": self.saved_radius}] if self.saved_radius is not None else []
                return httpx.Response(200, json=rows)
            if path == "/rest/v1/user_regions" and self.saved_location:
                return httpx.Response(200, json=[{"id": 42, "user_id": _USER_A,
                                                  "region_name": "부산 기장읍", "verified": True}])
            self.assertEqual((path, request.method), ("/rest/v1/user_homes", "GET"))
            self.home_queries.append(params)
            if not self.home_exists:
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=[{"id": str(HOME), "user_id": self.home_owner, "is_default": True,
                                             "latitude": 35.22, "longitude": 129.22}])
        if host == "searx.test":
            self.news_queries.append(params)
            if self.news_failure:
                return httpx.Response(self.news_failure)
            return httpx.Response(200, json={"results": self.news_hits, "unresponsive_engines": [["bing news", "parsing error"]]})
        self.assertEqual(host, "ollama.test")
        self.model_calls.append(json.loads(request.content))
        return httpx.Response(200, json={"model": "test", "done": True, "done_reason": "stop",
                                         "message": {"role": "assistant", "content": "[[1]]\n"}})

    def weather_stub(self, path, params):
        self.assertEqual(params.pop("serviceKey"), "sample+weather/key=")
        self.kma.append((path.rsplit("/", 1)[-1], params))
        body = {"header": {"resultCode": self.kma_code}}
        if self.kma_code == "00":
            common = {"baseDate": params["base_date"], "baseTime": params["base_time"], "nx": int(params["nx"]), "ny": int(params["ny"])}
            if path.endswith("getUltraSrtNcst"):
                items = [{**common, "category": key, "obsrValue": val}
                         for key, val in {"T1H":"11.2", "REH":"68", "PTY":"1", "WSD":"0.7", "RN1":"0"}.items()]
            else:
                values = {"TMP": "12", "POP": "80", "PTY": "1", "SKY": "4", "TMX": "13"}
                if params["base_time"] == "0200":
                    values["TMN"] = "4"
                items = [{**common, "fcstDate": "20261210", "fcstTime": "1500", "category": key, "fcstValue": val}
                         for key, val in values.items()]
            body["body"] = {"items": {"item": items}}
        return httpx.Response(200, json={"response": body})

    def places_stub(self, path, params):
        self.kakao.append((path, params))
        if path.endswith("address.json"):
            return httpx.Response(200, json={"documents": [{"x": "129.22", "y": "35.22"}]})
        place = {"id": "local-1", "place_name": "시험 철물상", "x": "129.221", "y": "35.221",
                 "road_address_name": "공개 업체 주소", "phone": "051-555-0100", "place_url": "http://place.map.kakao.com/123",
                 "category_name": "가정,생활 > 철물"}
        noise = {**place, "id": "noise-2", "place_name": "철물 카페", "category_name": "음식점 > 카페"}
        outside = {**place, "id": "noise-3", "x": "129.6"}
        if params["query"] in self.place_responses:
            response = self.place_responses[params["query"]]
            return httpx.Response(response) if isinstance(response, int) else httpx.Response(200, json={"documents": response})
        return httpx.Response(200, json={"documents": [place, noise, outside]})

    async def chat(self, question, *, headers=None, **options):
        endpoint = "/api/v1/web/chat" if headers else "/api/v1/chat"
        return await self.http.post(endpoint, headers=headers, json={"messages": [{"role": "user", "content": question}], **options})

    @staticmethod
    def article(title, day, summary, slug):
        return {"title": title, "content": summary, "publishedDate": day, "url": f"https://news.example.com/{slug}"}

    async def test_news_with_enough_verified_articles_keeps_engine_errors_in_test_diagnostics(self):
        facts = (("공공 체육관 개관", "주민 체육을 위한 시설이 오늘 문을 열었습니다."),
                 ("국립극장 공연 시즌 공개", "국립극장이 다음 공연 목록과 일정을 발표했습니다."),
                 ("재생 에너지 연구 결과 발표", "대학 연구팀이 새 실험 결과를 공개했습니다."),
                 ("지방 버스 노선 신설", "시청은 통학 구간의 버스 노선을 증설한다고 밝혔습니다."),
                 ("박물관 고문헌 기획전 준비", "박물관이 고문헌을 소개할 특별 전시 계획을 발표했습니다."))
        self.news_hits = [self.article(title, "2026-12-10", summary, slug) for slug, (title, summary) in enumerate(facts)]
        data = (await self.chat("오늘 뉴스 알려줘.", headers=self.auth)).raise_for_status().json()
        self.assertEqual(data["search_status"], "success")
        self.assertEqual(len(data["tools"]["news"]["articles"]), 5)
        self.assertEqual(data["tools"]["news"]["failed_engines"], [])
        self.assertFalse(data["tools"]["news"]["results_limited"])
        self.assertIsNone(data["diagnostics"])
        self.settings.web_test_user_ids = frozenset({UUID(_USER_A)})
        data = (await self.chat("오늘 뉴스 알려줘.", headers=self.auth)).raise_for_status().json()
        self.assertEqual(data["diagnostics"]["engine_failures"][0]["reason"], "parsing_error")

    async def test_specialist_news_expands_only_the_default_period_and_filters_unrelated_articles(self):
        self.news_hits = [self.article("실내건축 자재 업계 전시 소식", "2026-11-24", "업체들이 실내 공간용 마감재를 공개했습니다.", "interior"),
                          self.article("공간디자인 전시 개막", None, "공간 디자인 업계가 전시 참가 작품을 공개했습니다.", "undated"),
                          self.article("홈퍼니싱 시장 동향", "2026-11-09", "수납 가구 시장 동향을 발표했습니다.", "old"),
                          self.article("아파트 분양가와 리모델링 기대", "2026-12-09", "부동산 분양가와 청약 경쟁률이 올랐습니다.", "property")]
        data = (await self.chat("최근 인테리어 관련 뉴스 알려줘.")).raise_for_status().json()
        news = data["tools"]["news"]
        self.assertEqual((news["requested_start_date"], news["searched_start_date"]), ("2026-12-04", "2026-11-11"))
        self.assertEqual([source["url"].rsplit("/", 1)[-1] for source in news["articles"]], ["interior"])
        self.assertTrue(news["period_expanded"] and news["results_limited"])
        self.assertIn("2026-11-11부터 2026-12-10", data["display_answer"])
        self.assertEqual(len(self.news_queries), 3)
        data = (await self.chat("최근 2주 인테리어 뉴스 알려줘.")).raise_for_status().json()
        news = data["tools"]["news"]
        self.assertEqual(news["searched_start_date"], "2026-11-27")
        self.assertFalse(news["articles"] or news["period_expanded"])

    async def test_news_full_search_failure_differs_from_missing_date_verified_results(self):
        empty = (await self.chat("오늘 뉴스 알려줘.")).raise_for_status().json()
        self.assertEqual(empty["search_status"], "partial")
        self.assertFalse(empty["tools"]["news"]["articles"])
        self.news_failure = 503
        data = (await self.chat("오늘 뉴스 알려줘.")).raise_for_status().json()
        self.assertIn(data["search_status"], {"unavailable", "error"})
        self.assertFalse(data["search_used"])
        self.assertIn("뉴스 검색 서비스", data["answer"])

    async def test_busan_observation_and_forecast_take_precedence_over_passed_position(self):
        reply = await self.chat("부산 날씨 알려줘.", location={"source": "current", "consent": True, "latitude": 37.3, "longitude": 127.2})
        data = reply.raise_for_status().json()
        result = data["tools"]["weather"]
        self.assertEqual(result["status"], "success")
        self.assertEqual((result["minimum_c"], result["maximum_c"]), (4, 13))
        self.assertEqual(result["observation"]["observed_at"], "2026-12-10T14:00:00+09:00")
        self.assertEqual(result["observation"]["temperature_c"], 11.2)
        self.assertEqual(result["forecasts"][0]["precipitation_probability_percent"], 80)
        self.assertEqual({params["nx"] for _, params in self.kma}, {"98"})
        self.assertEqual({params["ny"] for _, params in self.kma}, {"76"})
        self.assertEqual(len(self.kma), 3)
        self.assertIn("강수 확률 80%", data["answer"])
        self.assertFalse(self.news_queries or self.model_calls or self.kakao)
        self.assertNotIn("sample", reply.text)

    async def test_weather_credentials_failure_cannot_invent_a_forecast(self):
        self.kma_code = "30"
        data = (await self.chat("부산 날씨 알려줘.", web_search="off")).raise_for_status().json()
        self.assertEqual(data["tools"]["weather"]["errors"], ["kma_credentials", "kma_credentials"])
        self.assertEqual(data["done_reason"], "freshness_unverified")
        self.assertNotIn("°C", data["answer"])
        self.assertFalse(self.model_calls or self.news_queries)

    async def test_weather_work_precautions_do_not_predict_conditions_when_provider_denies_access(self):
        self.kma_code = "20"
        data = (await self.chat("내일 부산 날씨와 공사할 때 주의점 알려줘.")).raise_for_status().json()
        self.assertEqual(data["tools"]["weather"]["status"], "unavailable")
        self.assertIn("예보를 확보하지 못해", data["display_answer"])
        self.assertIn("제조사 지침", data["answer"])
        self.assertNotIn("°C", data["answer"])
        self.assertFalse(self.model_calls or self.news_queries)

    async def test_weather_from_home_uses_ownership_without_returning_origin_coordinates(self):
        self.settings.web_test_user_ids = frozenset({UUID(_USER_A)})
        data = (await self.chat("우리 집 날씨 알려줘.", headers=self.auth, home_id=str(HOME))).raise_for_status().json()
        weather = data["tools"]["weather"]
        self.assertEqual(weather["location_source"], "home")
        self.assertEqual(weather["area"], "등록한 집")
        self.assertEqual(weather["observation"]["wind_speed_mps"], 0.7)
        self.assertEqual(weather["observation"]["precipitation_mm_1h"], 0)
        self.assertEqual(weather["daily_forecasts"][0]["weekday"], "목요일")
        self.assertNotIn("35.22", json.dumps(data, ensure_ascii=False))
        self.assertNotIn("129.22", json.dumps(data, ensure_ascii=False))
        self.assertEqual(data["diagnostics"]["model_calls"], 0)
        self.assertEqual(data["display_answer"], "")
        second = (await self.chat("우리 집 날씨 알려줘.", headers=self.auth, home_id=str(HOME))).raise_for_status().json()
        self.assertGreater(second["diagnostics"]["weather_cache"]["hits"], 0)
        self.home_owner = _USER_B
        forbidden = await self.chat("우리 집 날씨 알려줘.", headers=self.auth, home_id=str(HOME))
        self.assertEqual(forbidden.status_code, 403)

    async def test_weather_explicit_representative_region_and_current_consent_are_distinct(self):
        self.saved_location = True
        no_consent = (await self.chat("현재 위치 날씨 알려줘.", headers=self.auth,
                                     location={"source":"current","latitude":35.22,"longitude":129.22})).raise_for_status().json()
        self.assertEqual(no_consent["tools"]["weather"]["status"], "location_required")
        self.assertEqual(no_consent["tools"]["weather"]["location_source"], "current")
        self.assertFalse(self.kma)
        result = (await self.chat("내 대표동네 날씨 알려줘.", headers=self.auth)).raise_for_status().json()
        self.assertEqual(result["tools"]["weather"]["location_source"], "representative_region")
        self.assertEqual(result["tools"]["weather"]["area"], "부산 기장읍")
        self.assertIsNone(result["diagnostics"])

    async def test_weather_and_construction_news_preserve_separate_search_intent_and_cards(self):
        self.news_hits = [{"title":"민간 건설 현장 개선 계획", "content":"국토부는 건설 현장 점검 계획을 발표했습니다.",
                           "url":"https://www.test-news.com/article/37","publishedDate":"2026-12-10"}]
        with patch("app.news._official_feed", return_value=[]), patch("app.news._official_press", return_value=[]):
            response = (await self.chat("오늘 부산 날씨와 건축 뉴스 알려줘.", stream=True)).raise_for_status()
        *items, data = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(data["answer"], "".join(item["content"] for item in items))
        self.assertEqual(data["tools"]["weather"]["area"], "부산")
        self.assertEqual(data["tools"]["news"]["category"], "construction")
        self.assertEqual(len(data["tools"]["news"]["articles"]), 1)
        self.assertNotIn("부산", self.news_queries[0]["q"])
        self.assertNotIn("습도", data["display_answer"])
        self.assertNotIn("국토부는 건설", data["display_answer"])

    async def test_compound_home_purchase_without_session_keeps_public_repair(self):
        data = (await self.chat("샤워기 호스 교체 방법을 사진과 함께 알려주고 우리 집 주변 구매처도 찾아줘.")).raise_for_status().json()
        self.assertEqual(data["repair_result"]["procedure_status"], "reviewed")
        self.assertEqual(data["tools"]["nearby"]["errors"], ["auth_required"])
        self.assertIn("로그인", data["answer"])
        self.assertFalse(self.model_calls)

    async def test_construction_news_fallback_separates_publication_and_event_and_deduplicates(self):
        self.news_hits = [{"title": "건축 포럼 2026년 12월 10일 개최", "content": "발행 여부를 확인할 날짜가 없습니다.",
                           "url": "https://news.example.com/event-only"}]
        one = SearchSource(id=1, title="녹색 건축 포럼", content="개최일 2026년 12월 10일, 사례를 발표합니다.",
                           url="https://www.molit.go.kr/news/1", published_date="Wed, 09 Dec 2026 09:00:00 GMT")
        duplicate = one.model_copy(update={"url": "https://www.molit.go.kr/news/2"})
        with (patch("app.news._official_feed", return_value=[one, duplicate]), patch("app.news._official_press", return_value=[])):
            data = (await self.chat("오늘 건축 뉴스 알려줘.")).raise_for_status().json()
        news = data["tools"]["news"]
        self.assertEqual(news["status"], "latest_available")
        self.assertEqual(news["requested_date"], "2026-12-10")
        self.assertEqual(news["failed_engines"], ["bing news"])
        self.assertEqual(len(news["articles"]), 1)
        self.assertEqual(news["articles"][0]["publication_date"], "2026-12-09")
        self.assertEqual(news["articles"][0]["event_date"], "2026-12-10")
        self.assertEqual(news["articles"][0]["publisher"], "국토교통부")
        self.assertIn("2026-12-09", data["answer"])
        self.assertEqual([q["categories"] for q in self.news_queries], ["news", "news,general"])
        self.assertFalse(self.model_calls)

    async def test_reviewed_hose_photos_link_to_distinct_steps_without_a_model_call(self):
        reply = (await self.chat("샤워기 호스 교체 방법을 사진과 함께 알려줘.", stream=True)).raise_for_status()
        *deltas, done = [json.loads(line) for line in reply.text.splitlines()]
        self.assertEqual(done["answer"], "".join(delta["content"] for delta in deltas))
        report = done["repair_result"]
        self.assertEqual(report["procedure_status"], "reviewed")
        self.assertTrue(report["applicability"] and report["stop_conditions"] and report["sources"])
        self.assertEqual(len(report["repair_steps"]), 7)
        self.assertEqual(len({image["image_url"] for image in done["images"]}), 3)
        self.assertEqual({image["content_verification"] for image in done["images"]}, {"reviewed"})
        self.assertEqual({image_id for step in report["repair_steps"] for image_id in step["image_ids"]}, {1, 2, 3})
        self.assertFalse(self.model_calls or self.news_queries)

    async def test_reviewed_door_replacement_remains_conditional(self):
        data = (await self.chat("방문 손잡이 교체 방법 알려줘.")).raise_for_status().json()
        self.assertEqual(data["done_reason"], "reviewed_guide")
        self.assertIn("문을 연 채 작동 시험", data["answer"])
        self.assertIn("방화문", data["answer"])
        self.assertFalse(self.model_calls or self.news_queries)

    async def test_default_home_lookup_enforces_owner_and_uses_only_provider_keywords(self):
        data = (await self.chat("우리 집 주변 철물점 찾아줘.", headers=self.auth)).raise_for_status().json()
        nearby = data["tools"]["nearby"]
        self.assertEqual(nearby["location_source"], "home")
        self.assertEqual(nearby["status"], "success")
        self.assertEqual(self.home_queries[0]["is_default"], "eq.true")
        self.assertEqual(self.home_queries[0]["user_id"], f"eq.{_USER_A}")
        self.assertNotIn("address", self.home_queries[0]["select"])
        self.assertEqual([place["name"] for place in nearby["places"]], ["시험 철물상"])
        self.assertEqual(nearby["places"][0]["place_url"], "https://place.map.kakao.com/123")
        self.assertEqual([params["query"] for _, params in self.kakao], ["철물점"])
        self.assertNotIn("35.22", data["answer"])
        self.assertFalse(self.model_calls or self.news_queries)

    async def test_selected_home_belongs_to_authenticated_user_and_never_calls_legacy_edge(self):
        self.home_owner = _USER_B
        reply = await self.http.post("/api/v1/web/search/nearby", headers=self.auth,
                                     json={"query": "철물점", "scope": "home", "home_id": str(HOME)})
        self.assertEqual(reply.status_code, 403)
        self.assertEqual(self.home_queries[0]["id"], f"eq.{HOME}")
        self.assertFalse(self.kakao)
        self.assertNotIn("nearby-as-places", str(self.transport_log))

    async def test_current_position_needs_consent_and_typed_region_has_precedence(self):
        location = {"source": "current", "consent": False, "latitude": 37.3, "longitude": 127.2}
        data = (await self.chat("내 주변 철물점 찾아줘.", headers=self.auth, location=location)).raise_for_status().json()
        self.assertEqual(data["tools"]["nearby"]["status"], "location_required")
        self.assertFalse(self.kakao or self.home_queries)
        data = (await self.chat("부산 기장읍 철물점 찾아줘.", headers=self.auth, location={**location, "consent": True})).raise_for_status().json()
        self.assertEqual(data["tools"]["nearby"]["area"], "부산 기장읍")
        self.assertEqual(self.kakao[0][1]["query"], "부산 기장읍")
        self.assertEqual(self.kakao[1][1]["x"], "129.22")
        self.assertFalse(self.home_queries)

    async def test_compound_guide_and_nearby_run_without_sending_private_values_to_model(self):
        reply = (await self.chat("샤워기 호스 교체 방법을 사진과 함께 알려줘. 그리고 샤워기 호스를 살 수 있는 주변 가게 찾아줘.",
                                 headers=self.auth, home_id=str(HOME), stream=True)).raise_for_status()
        *deltas, done = [json.loads(line) for line in reply.text.splitlines()]
        self.assertEqual(done["done_reason"], "reviewed_guide")
        self.assertEqual(done["answer"], "".join(item["content"] for item in deltas))
        self.assertIn("시험 철물상", done["answer"])
        self.assertEqual(done["tools"]["nearby"]["queries"], ["수도 자재점", "욕실용품점", "철물점", "배관자재"])
        self.assertEqual(done["tools"]["section_order"], ["repair", "nearby"])
        self.assertEqual({item["name"] for item in done["tools"]["runs"]}, {"repair_procedure", "nearby"})
        self.assertFalse(self.model_calls)

    async def test_hose_purchase_retries_relevant_stores_with_same_saved_radius(self):
        self.saved_radius = "2.5"
        base = {"id": "1", "place_name": "부산철물상회", "x": "129.221", "y": "35.221",
                "address_name": "공개 업체 주소", "category_name": "서비스 > 상사"}
        cafe = {**base, "id": "2", "place_name": "철물 카페", "category_name": "음식점 > 카페"}
        repairer = {**base, "id": "3", "place_name": "수도 출장 수리", "category_name": "주택 > 수리"}
        self.place_responses = {"수도 자재점": [], "욕실용품점": [repairer], "철물점": [base, cafe], "배관자재": [base]}
        data = (await self.chat("우리집 주변 샤워기 호스 구매처 찾아줘", headers=self.auth)).raise_for_status().json()
        result = data["tools"]["nearby"]
        self.assertEqual(result["kind"], "product_store")
        self.assertEqual([place["name"] for place in result["places"]], ["부산철물상회"])
        self.assertEqual({params["radius"] for _, params in self.kakao}, {"2500"})
        self.assertEqual(len(result["queries"]), 4)
        self.assertTrue(result["radius_expansion_suggested"])
        self.assertIn("취급할 가능성", result["notice"])
        self.assertFalse(self.model_calls or self.news_queries)

    async def test_compound_guide_survives_forbidden_home_and_follows_requested_order(self):
        prompt = "우리집 주변 샤워기 호스 구매처 찾아주고 교체 방법을 사진과 함께 알려줘"
        self.home_owner = _USER_B
        data = (await self.chat(prompt, headers=self.auth, home_id=str(HOME))).raise_for_status().json()
        self.assertEqual(data["repair_result"]["procedure_status"], "reviewed")
        self.assertEqual(data["tools"]["section_order"], ["nearby", "repair"])
        self.assertEqual(data["tools"]["nearby"]["errors"], ["user_scope_violation"])
        self.assertLess(data["answer"].index("주변 업체"), data["answer"].index("샤워기 호스 교체 방법"))
        self.assertFalse(self.kakao)

    async def test_light_failure_asks_about_passive_observations_and_uses_signed_selection(self):
        question = "주방 전등이 안 켜져. 탄 냄새나 스파크는 없어요."
        initial = (await self.chat(question)).raise_for_status().json()
        repair = initial["repair_result"]
        self.assertEqual((repair["risk_level"], repair["difficulty"], repair["recommended_action"]), ("unknown", "unknown", "needs_more_info"))
        card = repair["clarification"]
        self.assertEqual(len({option["value"] for option in card["options"]}), 6)
        choice = next(option for option in card["options"] if option["value"] == "single_light_failure")
        reply = await self.http.post("/api/v1/chat", json={"messages": [{"role":"user", "content":question},
                                                                        {"role":"user", "content":choice["label"]}],
            "clarification_answer": {"question_id":card["id"], "option_id":choice["id"]}})
        result = reply.raise_for_status().json()["repair_result"]
        self.assertIsNone(result["clarification"])
        self.assertEqual(result["possible_causes"][0]["status"], "possible")
        self.assertFalse(result["repair_steps"] or self.model_calls)

    async def test_light_overheating_alone_triggers_safety_without_a_repair_or_question(self):
        data = (await self.chat("주방 등기구가 과열돼요")).raise_for_status().json()
        repair = data["repair_result"]
        self.assertEqual(repair["hazards"], ["electrical"])
        self.assertEqual((repair["risk_level"], repair["difficulty"]), ("high", "unknown"))
        self.assertFalse(repair["repair_steps"] or repair["clarification"])
        self.assertEqual(data["display_answer"], "")
        self.assertIn("사용을 중단", data["answer"])
