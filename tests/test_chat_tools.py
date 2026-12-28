import json
import unittest
from datetime import datetime
from unittest.mock import patch
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx

from app.config import Settings
from app.main import app
from app.news import parse_official_press
from app.news_http import PublicNewsClient
from app.product_catalog import RETAIL_TRADES, retail_trades
from app.repair_followup import issue_clarification, issue_review_state, read_review_state
from app.repair_schema import ChoiceDraft, ClarificationDraft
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
                self.assertIn(expected, [RETAIL_TRADES[key].query for key in retail_trades(item)])
        self.assertEqual(set(retail_trades("샤워기 헤드")), {"bath", "plumbing", "hardware", "daiso", "household", "mart", "home_center"})
        self.assertEqual(set(retail_trades("방문 손잡이")), {"hardware", "door"})


class ChatToolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(PublicNewsClient, "fetch", return_value=None))
        self.transport_log = []
        self.news_queries = []
        self.image_hits = []
        self.image_queries = []
        self.model_calls = []
        self.trade_choice = None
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
            OLLAMA_BASE_URL="http://ollama.test",
            SEARXNG_BASE_URL="http://searx.test",
            PRODUCT_SEARCH_ENABLED=False,
            PRODUCT_PAGE_METADATA_ENABLED=False,
            IMAGE_SEARCH_ENABLED=False,
            KMA_SERVICE_KEY="sample+weather/key=",
            KAKAO_REST_API_KEY="sample-kakao-key",
            SUPABASE_URL=_ORIGIN,
            SUPABASE_PUBLISHABLE_KEY=_PUBLISHABLE,
            SUPABASE_ENABLED=True,
            WM_AI_WEB_TEST_ENABLED=True,
            WM_AI_WEB_ALLOW_ALL_USERS=True,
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
            if params["categories"] == "images":
                self.image_queries.append(params["q"])
                return httpx.Response(200, json={"results": self.image_hits, "unresponsive_engines": []})
            self.news_queries.append(params)
            if self.news_failure:
                return httpx.Response(self.news_failure)
            return httpx.Response(200, json={"results": self.news_hits, "unresponsive_engines": [["bing news", "parsing error"]]})
        self.assertEqual(host, "ollama.test")
        model_payload = json.loads(request.content)
        self.model_calls.append(model_payload)
        model_text = json.dumps(self.trade_choice) if self.trade_choice is not None and model_payload.get("format", {}).get("type") == "array" else "[[1]]\n"
        return httpx.Response(200, json={"model": "test", "done": True, "done_reason": "stop",
                                         "message": {"role": "assistant", "content": model_text}})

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
        self.assertEqual(done["tools"]["nearby"]["queries"],
                         ["욕실용품점", "수도 자재점", "철물점", "다이소", "생활용품점", "대형마트", "홈센터", "위생도기"])
        self.assertEqual(done["tools"]["section_order"], ["repair", "nearby"])
        self.assertEqual({item["name"] for item in done["tools"]["runs"]}, {"repair_procedure", "nearby"})
        self.assertFalse(self.model_calls)

    async def test_hose_purchase_retries_relevant_stores_with_same_saved_radius(self):
        self.saved_radius = "2.5"
        base = {"id": "1", "place_name": "부산철물상회", "x": "129.221", "y": "35.221",
                "address_name": "공개 업체 주소", "category_name": "서비스 > 상사"}
        cafe = {**base, "id": "2", "place_name": "철물 카페", "category_name": "음식점 > 카페"}
        repairer = {**base, "id": "3", "place_name": "수도 출장 수리", "category_name": "주택 > 수리"}
        self.place_responses = {"수도 자재점": [], "욕실용품점": [repairer], "철물점": [base, cafe],
                                "다이소": [], "생활용품점": [], "대형마트": [], "홈센터": [], "위생도기": []}
        data = (await self.chat("우리집 주변 샤워기 호스 구매처 찾아줘", headers=self.auth)).raise_for_status().json()
        result = data["tools"]["nearby"]
        self.assertEqual(result["kind"], "product_store")
        self.assertEqual([place["name"] for place in result["places"]], ["부산철물상회"])
        self.assertEqual({params["radius"] for _, params in self.kakao}, {"2500"})
        self.assertEqual(len(result["queries"]), 8)
        self.assertEqual(result["radius_source"], "account")
        self.assertTrue(result["radius_expansion_suggested"])
        self.assertIn("구매 가능성이 있는 판매점", result["notice"])
        self.assertFalse(self.model_calls or self.news_queries)

    async def test_product_place_ranking_keeps_distinct_trades_even_when_hardware_is_closer(self):
        def store(identifier, name, category, longitude="129.221", group=""):
            return {"id": identifier, "place_name": name, "category_name": category, "x": longitude, "y": "35.221",
                    "road_address_name": f"공개 업체 주소 {identifier}", "category_group_code": group}

        hardware = [store(str(index), f"철물상 {index}", "생활 > 철물") for index in range(9)]
        self.place_responses = {
            "철물점": hardware,
            "욕실용품점": [store("bath", "욕실 매장", "판매 > 욕실용품", "129.227")],
            "수도 자재점": [hardware[0], store("pipe", "수도자재 판매점", "판매 > 수도자재", "129.229")],
            "다이소": [store("daiso", "다이소 시험점", "판매 > 생활잡화", "129.226")],
            "생활용품점": [store("household", "동네 생활용품점", "판매 > 생활용품", "129.232")],
            "대형마트": [store("mart", "공개 마트", "판매 > 쇼핑", "129.235", "MT1")],
            "홈센터": [store("home", "시험 홈센터", "판매 > 홈센터", "129.239")],
        }
        self.saved_radius = 3
        data = (await self.chat("우리집 주변 샤워기 호스 구매할 수 있는 곳 찾아줘", headers=self.auth,
                                product_search="on")).raise_for_status().json()
        nearby = data["tools"]["nearby"]
        expected = {"철물점", "욕실용품점", "수도·배관자재점", "다이소", "생활용품점", "대형마트", "홈센터"}
        self.assertEqual({item["store_type"] for item in nearby["places"][:7]}, expected)
        self.assertEqual(sum(item["name"] == "철물상 0" for item in nearby["places"]), 1)
        self.assertTrue(all(item["product_availability"] == "unverified" for item in nearby["places"]))
        self.assertEqual({query["radius"] for _, query in self.kakao}, {"3000"})
        self.assertEqual(data["product_search_status"], "skipped")
        self.assertFalse(self.news_queries or self.model_calls)
        only = (await self.chat("우리집 주변 다이소 찾아줘", headers=self.auth)).raise_for_status().json()["tools"]["nearby"]
        self.assertEqual(only["queries"], ["다이소"])
        self.assertEqual([item["name"] for item in only["places"]], ["다이소 시험점"])

    async def test_product_trade_classifier_only_supplies_allowed_types_to_kakao(self):
        self.trade_choice = ["tools", "stationery"]
        data = (await self.chat("우리집 주변 공예용 글루건 구매처 찾아줘", headers=self.auth)).raise_for_status().json()
        result = data["tools"]["nearby"]
        self.assertEqual(result["trade_basis"], "model_classified")
        self.assertEqual(result["queries"][:2], ["공구점", "문구점"])
        self.assertEqual(self.model_calls[0]["messages"][-1]["content"], "공예용 글루건")
        self.trade_choice = ["그럴듯한 임의 문구 매장"]
        before = len(self.kakao)
        bad = (await self.chat("우리집 주변 고급 글루건 구매처 찾아줘", headers=self.auth)).raise_for_status().json()
        self.assertEqual(bad["tools"]["nearby"]["errors"], ["retail_trade_unconfirmed"])
        self.assertEqual(len(self.kakao), before)

    async def test_radius_provenance_distinguishes_saved_settings_provider_cap_and_explicit_override(self):
        self.saved_radius = 25
        question = "우리집 주변 철물점 찾아줘"
        clipped = (await self.chat(question, headers=self.auth)).raise_for_status().json()["tools"]["nearby"]
        self.assertEqual((clipped["requested_radius_m"], clipped["radius_m"], clipped["radius_source"]), (25000, 20000, "account"))
        self.assertIn("최대 반경 20km", clipped["notice"])
        reply = (await self.chat(question, headers=self.auth, nearby_radius_m=1500)).raise_for_status().json()
        explicit = reply["tools"]["nearby"]
        self.assertEqual((explicit["requested_radius_m"], explicit["radius_m"], explicit["radius_source"]), (1500, 1500, "request"))
        self.assertEqual([query["radius"] for _, query in self.kakao], ["20000", "1500"])
        region = {"source": "selected_region", "address": "부산 기장읍", "radius_m": 1250}
        data = (await self.chat("부산 기장읍 주변 철물점 찾아줘", headers=self.auth, location=region)).raise_for_status().json()
        self.assertEqual(data["tools"]["nearby"]["radius_source"], "location")
        self.assertEqual(self.kakao[-1][1]["radius"], "1250")

    async def test_compound_guide_survives_forbidden_home_and_follows_requested_order(self):
        prompt = "우리집 주변 샤워기 호스 구매처 찾아주고 교체 방법을 사진과 함께 알려줘"
        self.home_owner = _USER_B
        data = (await self.chat(prompt, headers=self.auth, home_id=str(HOME))).raise_for_status().json()
        self.assertEqual(data["repair_result"]["procedure_status"], "reviewed")
        self.assertEqual(data["tools"]["section_order"], ["nearby", "repair"])
        self.assertEqual(data["tools"]["nearby"]["errors"], ["user_scope_violation"])
        self.assertLess(data["answer"].index("주변 업체"), data["answer"].index("샤워기 호스 교체 방법"))
        self.assertFalse(self.kakao)

    async def test_colloquial_light_failure_uses_existing_lighting_flow(self):
        for text in ("주방에서 사용하는 led 전등이 나간거 같은데 어떻게 해야해?", "방 조명이 나간 것 같아요", "현관 전구가 나가서요"):
            with self.subTest(text=text):
                report = (await self.chat(text)).raise_for_status().json()["repair_result"]
                self.assertEqual(report["recommended_action"], "needs_more_info")
                self.assertIn("single_light_failure", [o["value"] for o in report["clarification"]["options"]])
                self.assertFalse(report["repair_steps"] or report["professional_checks"])
        multiple = (await self.chat("다른 방 전등도 함께 나간 것 같아요")).raise_for_status().json()["repair_result"]
        self.assertFalse(multiple["clarification"] or multiple["repair_steps"])
        self.assertIn("공통 전원", multiple["possible_causes"][0]["name"])
        self.assertFalse(self.model_calls)

    async def test_new_fault_in_same_chat_starts_fresh_and_accepts_new_choices(self):
        messages = []

        async def submit(text, previous=None):
            options = {}
            if previous:
                card = previous["clarification"]
                choice = next(o for o in card["options"] if o["value"] == text)
                options["clarification_answer"] = {"question_id": card["id"], "option_id": choice["id"]}
                text = choice["label"]
            messages.append({"role": "user", "content": text})
            reply = await self.http.post("/api/v1/chat", json={"messages": messages, "stream": False, **options})
            data = reply.raise_for_status().json()
            messages.append({"role": "assistant", "content": data["answer"]})
            return data["repair_result"]

        kitchen = await submit("주방에서 사용하는 led 전등이 나간거 같은데 어떻게 해야해?")
        flicker = await submit("previous_flicker", kitchen)
        fixed = await submit("integrated_led", flicker)
        self.assertIn("일체형", fixed["professional_checks"][0])
        self.assertIn("깜빡", fixed["possible_causes"][0]["reason"])
        for prompt in ("화장실 전등이 안들어와요", "화장실 전등이 안켜지는데"):
            bathroom = await submit(prompt)
            self.assertEqual(bathroom["observations"], [prompt])
            self.assertEqual(bathroom["recommended_action"], "needs_more_info")
            self.assertEqual(bathroom["clarification"]["question"], kitchen["clarification"]["question"])
            self.assertFalse(bathroom["professional_checks"] or bathroom["repair_steps"])
        scope = await submit("single_light_failure", bathroom)
        bulb = await submit("screw_bulb", scope)
        self.assertIn("전원 차단", bulb["clarification"]["question"])
        self.assertFalse(bulb["repair_steps"])
        confirmed = await submit("bulb_conditions_confirmed", bulb)
        self.assertTrue(confirmed["repair_steps"])
        next_report = await submit("서재 전등이 나갔어요")
        self.assertEqual(next_report["recommended_action"], "needs_more_info")
        self.assertFalse(next_report["repair_steps"])
        self.assertFalse(self.model_calls)

    async def test_followup_preserves_warning_but_separate_fault_does_not_inherit_it(self):
        messages = [{"role": "user", "content": "거실 전등이 안 켜지고 탄 냄새가 나요"}]
        for text, risk in (("아까 그 전등은 여전히 안 켜져요", "high"),
                           ("창고 조명이 안 들어와요", "unknown"),
                           ("마당 전등이 안 켜지고 스파크가 보여요", "high")):
            messages.append({"role": "user", "content": text})
            reply = await self.http.post("/api/v1/chat", json={"messages": messages, "stream": False})
            report = reply.raise_for_status().json()["repair_result"]
            self.assertEqual(report["risk_level"], risk)
            self.assertFalse(report["repair_steps"])
            self.assertEqual(bool(report["clarification"]), risk == "unknown")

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
        self.assertTrue(result["clarification"]["photo_requested"])
        self.assertEqual(len(result["clarification"]["options"]), 5)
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

    async def test_signed_light_choices_require_confirmed_conditions_and_preserve_state_in_ndjson(self):
        messages = []

        async def submit(text, card=None, value=None, receipt=False, stream=False):
            options = {}
            if card:
                chosen = next(option for option in card["options"] if option["value"] == value)
                text = text or ("선택했어요." if receipt else chosen["label"])
                options["clarification_answer"] = {"question_id": card["id"], "option_id": chosen["id"]}
            messages.append({"role": "user", "content": text})
            reply = (await self.http.post("/api/v1/chat", json={"messages": messages, "stream": stream, **options})).raise_for_status()
            if stream:
                *deltas, done = [json.loads(line) for line in reply.text.splitlines()]
                self.assertEqual(done["answer"], "".join(event["content"] for event in deltas))
                return done["repair_result"]
            return reply.json()["repair_result"]

        initial = await submit("주방 전등이 안 켜져")
        scope = await submit("", initial["clarification"], "single_light_failure", receipt=True)
        bulb = await submit("", scope["clarification"], "screw_bulb", receipt=True)
        self.assertFalse(bulb["repair_steps"])
        self.assertIn("전원 차단", bulb["clarification"]["question"])
        before_confirmation = len(messages)
        unrelated = await submit("베란다 조명이 안 켜져요", bulb["clarification"], "bulb_conditions_confirmed")
        self.assertEqual(unrelated["recommended_action"], "needs_more_info")
        self.assertFalse(unrelated["repair_steps"])
        del messages[before_confirmation:]
        approved = await submit("", bulb["clarification"], "bulb_conditions_confirmed", receipt=True, stream=True)
        self.assertEqual((approved["risk_level"], approved["difficulty"], approved["cause_certainty"], approved["procedure_status"]),
                         ("low", "easy", "possible", "reviewed"))
        self.assertEqual(len(approved["repair_steps"]), 5)
        self.assertTrue(approved["applicability"] and approved["stop_conditions"])
        self.assertNotIn("E27", str(approved))
        del messages[before_confirmation:]
        uncertain = await submit("설명서를 아직 확인하지 못했어요", bulb["clarification"], "bulb_conditions_confirmed")
        self.assertFalse(uncertain["repair_steps"])
        del messages[before_confirmation:]
        denied = await submit("탄 냄새가 나고 전등에 물이 들어갔어요", bulb["clarification"], "bulb_conditions_confirmed")
        self.assertEqual(denied["risk_level"], "high")
        self.assertFalse(denied["repair_steps"] or denied["clarification"])

    async def test_light_assessment_distinguishes_integrated_supply_and_unsuccessful_replacement(self):
        for question, cause in (
            ("일체형 LED 전등이에요", "컨버터"), ("다른 방 전등도 안 켜져요", "공통 전원"),
            ("전구를 교체했는데도 안 켜져요", "호환"),
        ):
            with self.subTest(question=question):
                data = (await self.chat(question)).raise_for_status().json()["repair_result"]
                self.assertEqual(data["cause_certainty"], "possible")
                self.assertIn(cause, data["possible_causes"][0]["name"])
                self.assertFalse(data["repair_steps"] or data["clarification"])
                self.assertEqual(data["service_search"], ["조명 수리"])
        self.assertFalse(self.model_calls)
        device = (await self.chat("일체형 PC예요", web_search="off")).raise_for_status().json()
        self.assertIsNone(device["repair_result"])

    async def test_model_repair_option_cannot_attest_to_bulb_safety_conditions(self):
        history = ["주방 전등이 안 켜져", "해당 전등만 안 켜져요", "일반 교체형 전구예요"]
        label = "위 조건을 모두 충족해요"
        draft = ClarificationDraft(question="일반 모델에서 생성한 확인 질문입니다.", options=[
            ChoiceDraft(label=label, value="bulb_conditions_confirmed"),
            ChoiceDraft(label="확인하지 못했어요", value="unknown"),
        ])
        unrelated = issue_clarification(draft, history)
        response = (await self.http.post("/api/v1/chat", json={
            "messages": [{"role": "user", "content": turn} for turn in [*history, label]],
            "clarification_answer": {"question_id": unrelated.id, "option_id": unrelated.options[0].id},
        })).raise_for_status().json()["repair_result"]
        self.assertFalse(response["repair_steps"])
        self.assertIn("전원 차단", response["clarification"]["question"])

    async def test_confirmed_repair_includes_step_image_online_matches_and_local_stores(self):
        self.settings.product_search_enabled = True
        # self.settings.product_page_metadata_enabled = False
        self.news_hits = [{"title": "교체형 전구 제품", "content": "전구 판매가 5,000원", "engine": "mock",
                           "url": "https://www.coupang.com/vp/products/1234567"}]
        messages = []
        card = None
        for answer in ("주방에서 사용하는 led 전등이 나간거 같은데 어떻게 해야해?",
                       "single_light_failure", "screw_bulb", "bulb_conditions_confirmed"):
            payload = {}
            if card:
                option = next(o for o in card["options"] if o["value"] == answer)
                payload["clarification_answer"] = {"question_id": card["id"], "option_id": option["id"]}
                answer = option["label"]
            messages.append({"role": "user", "content": answer})
            request = {"messages": messages, **payload}
            response = await self.http.post("/api/v1/web/chat", headers=self.auth, json=request)
            data = response.raise_for_status().json()
            card = data["repair_result"]["clarification"]
            if card:
                self.assertFalse(data["images"] or data["products"] or data["tools"]["nearby"])
                self.assertFalse(self.kakao or self.news_queries)
        self.assertEqual(data["tools"]["nearby"]["status"], "location_required")
        self.assertFalse(self.kakao or self.home_queries)
        self.assertIn("전구", data["tools"]["nearby"]["notice"])
        self.assertTrue(data["images"])
        self.assertEqual(data["images"][0]["origin"], "reviewed_guide")
        self.assertIn(data["images"][0]["id"], data["repair_result"]["repair_steps"][1]["image_ids"])
        self.assertEqual(data["product_groups"][0]["compatibility_status"], "unverified")
        self.assertTrue(data["repair_result"]["parts"][0]["product_ids"])
        location = {"source": "current", "latitude": 35.22, "longitude": 129.22, "consent": True}
        reply = await self.http.post("/api/v1/web/chat", headers=self.auth,
                                     json={**request, "location": location, "stream": True})
        *chunks, done = [json.loads(line) for line in reply.raise_for_status().text.splitlines()]
        self.assertEqual(done["answer"], "".join(chunk["content"] for chunk in chunks))
        self.assertIn("조명 매장", done["tools"]["nearby"]["queries"])
        self.assertTrue(done["tools"]["nearby"]["places"] and done["products"] and done["images"])
        self.assertEqual(done["tools"]["section_order"], ["repair", "nearby"])
        self.assertNotIn("주방", str(self.news_queries))
        self.assertNotIn("129.22", str(self.news_queries))
        self.assertFalse(self.model_calls)

    async def test_auto_repair_respects_search_modes_and_location_consent(self):
        self.settings.product_search_enabled = True
        prompt = "샤워기 호스 교체 방법 알려줘"
        location = {"source": "current", "latitude": 35.22, "longitude": 129.22, "consent": False}
        for text, modes in ((prompt, {"image_search": "off", "product_search": "off"}), ("검색 없이 " + prompt, {})):
            data = (await self.chat(text, location=location, **modes)).raise_for_status().json()
            self.assertTrue(data["repair_result"]["repair_steps"])
            self.assertFalse(data["images"] or data["products"] or data["merchant_search_links"] or data["tools"]["nearby"])
        data = (await self.chat(prompt, location=location)).raise_for_status().json()
        self.assertEqual(data["tools"]["nearby"]["status"], "location_required")
        self.assertFalse(self.kakao or self.home_queries or data["products"])
        self.assertTrue(data["images"] and data["merchant_search_links"])
        self.assertTrue(all(link["link_type"] == "search_page" for link in data["merchant_search_links"]))

    async def test_repair_without_product_provider_keeps_only_store_search_links(self):
        prompt = "샤워기 호스 교체 방법 알려줘"
        with patch.object(app.state.searxng, "_http", None):
            disabled = (await self.chat(prompt)).raise_for_status().json()
            self.assertFalse(disabled["products"] or disabled["merchant_search_links"])
            self.settings.product_search_enabled = True
            data = (await self.chat(prompt)).raise_for_status().json()
        self.assertEqual(data["product_search_status"], "unavailable")
        self.assertFalse(data["products"] or data["product_search_used"] or self.news_queries)
        self.assertTrue(data["merchant_search_links"])
        self.assertEqual({link["product_title"] for link in data["merchant_search_links"]}, {"샤워기 호스"})

    async def test_repair_service_label_can_be_used_for_explicit_nearby_lookup(self):
        report = (await self.chat("일체형 LED 전등이 안 켜져요")).raise_for_status().json()["repair_result"]
        trade = report["service_search"][0]
        location = {"source": "current", "latitude": 35.22, "longitude": 129.22, "consent": True}
        data = (await self.chat(f"주변 {trade}업체 찾아줘", location=location)).raise_for_status().json()
        self.assertEqual(data["tools"]["nearby"]["kind"], "repair_service")
        self.assertEqual(data["tools"]["nearby"]["queries"], [trade])
        self.assertFalse(data["products"] or self.model_calls)
        danger = (await self.chat(f"전등에서 탄 냄새가 나요. 주변 {trade}업체 찾아줘", location=location)).raise_for_status().json()
        self.assertEqual(danger["repair_result"]["risk_level"], "high")
        self.assertFalse(danger["products"] or danger["repair_result"]["repair_steps"])

    async def test_reviewed_light_photo_followup_filters_metadata_and_revokes_on_new_warning(self):
        self.settings.image_search_enabled = True
        self.image_hits = [
            {"title": "전기차 라이트 장착 교체형 전구 소켓", "url": "https://www.ikea.com/car",
             "img_src": "https://cdn.example.com/car.jpg", "content": "차량 라이트 전구 장착"},
            {"title": "교체형 전구 장착 매뉴얼", "url": "https://blog.example.net/manual",
             "img_src": "https://cdn.example.com/blog.jpg", "content": "교체형 전구 장착"},
            {"title": "교체형 전구 장착", "url": "https://www.ikea.com/lighting/guide",
             "img_src": "https://cdn.example.com/bulb.jpg", "content": "외부 교체형 전구 장착"},
        ]
        room = str(uuid4())
        turns = []

        async def turn(question, **opts):
            return (await self.http.post("/api/v1/chat", json={
                "messages": [*turns, {"role": "user", "content": question}], "web_search": "off",
                "conversation_id": room, **opts,
            })).raise_for_status()

        card = None
        for choice in ("", "single_light_failure", "screw_bulb", "bulb_conditions_confirmed"):
            payload = {}
            question = "주방 전등이 안 켜져"
            if choice:
                option = next(option for option in card["options"] if option["value"] == choice)
                question = option["label"]
                payload["clarification_answer"] = {"question_id": card["id"], "option_id": option["id"]}
            result = (await turn(question, **payload)).json()
            turns.extend([{"role": "user", "content": question}, {"role": "assistant", "content": result["answer"]}])
            card = result["repair_result"]["clarification"]
        token = result["repair_context_token"]
        self.assertTrue(token)
        without_state = (await turn("사진도 보여줘", conversation_id=str(uuid4()), repair_context_token=token)).json()
        self.assertFalse(without_state["images"] or without_state["repair_result"]["repair_steps"])
        self.assertTrue(without_state["repair_result"]["clarification"])
        legacy_messages = [*turns, {"role": "user", "content": "사진도 보여줘"}]

        async def confirm_without_room(card):
            choice = next(option for option in card["options"] if option["value"] == "bulb_conditions_confirmed")
            return await self.http.post("/api/v1/chat", json={
                "messages": [*legacy_messages, {"role": "user", "content": choice["label"]}],
                "clarification_answer": {"question_id": card["id"], "option_id": choice["id"]},
                "web_search": "off",
            })

        replay = await confirm_without_room(without_state["repair_result"]["clarification"])
        self.assertEqual(replay.status_code, 422)
        legacy = (await self.http.post("/api/v1/chat", json={"messages": legacy_messages})).raise_for_status().json()
        legacy_reply = (await confirm_without_room(legacy["repair_result"]["clarification"])).raise_for_status().json()
        self.assertEqual(legacy_reply["repair_result"]["procedure_status"], "reviewed")
        self.assertTrue(legacy_reply["images"])
        *deltas, done = [json.loads(line) for line in (await turn("이것도 사진이랑 같이 알려줘",
                                          repair_context_token=token, stream=True)).text.splitlines()]
        self.assertEqual(done["answer"], "".join(event["content"] for event in deltas))
        self.assertEqual([step["step_id"] for step in done["repair_result"]["repair_steps"]],
                         [step["step_id"] for step in result["repair_result"]["repair_steps"]])
        self.assertEqual(done["image_queries"], ["교체형 전구 장착"])
        self.assertEqual({item["content_verification"] for item in done["images"]}, {"reviewed", "not_checked"})
        self.assertNotIn("car.jpg", str(done["images"]))
        self.assertNotIn("blog.jpg", str(done["images"]))
        compatibility, = [step for step in done["repair_result"]["repair_steps"] if step["phase"] == "compatibility"]
        self.assertTrue(compatibility["image_ids"])
        turns.extend([{"role": "user", "content": "이것도 사진이랑 같이 알려줘"},
                      {"role": "assistant", "content": done["answer"]}])
        renewed = done["repair_context_token"]
        danger = (await turn("이것도 사진이랑 같이 알려줘. 탄 냄새가 나요", repair_context_token=renewed)).json()
        self.assertEqual(danger["done_reason"], "observed_safety")
        self.assertIsNone(danger["repair_context_token"])
        after = (await turn("사진도 보여줘", repair_context_token=renewed)).json()
        self.assertFalse(after["images"] or after["repair_result"]["repair_steps"])
        self.assertFalse(self.model_calls)

    async def test_followups_reuse_reviewed_tools_public_weather_geography_and_material_operands(self):
        async def follow(previous, question):
            return (await self.http.post("/api/v1/chat", json={"messages": [
                {"role": "user", "content": previous}, {"role": "user", "content": question},
            ], "web_search": "off"})).raise_for_status().json()

        tools = await follow("방문 손잡이 교체 방법 알려줘", "필요한 공구는?")
        self.assertEqual([item["name"] for item in tools["repair_result"]["tools"]], ["십자 드라이버"])
        self.assertFalse(tools["repair_result"]["repair_steps"])
        weather = await follow("오늘 부산 날씨 알려줘", "그럼 내일은?")
        self.assertEqual(weather["tools"]["weather"]["requested_start_date"], "2026-12-11")
        self.assertEqual(weather["tools"]["followup"]["subject"], "부산")
        material = await follow("10평에 600각 타일 여유분 5%, 몇 장 필요해?", "여유분 15%로 다시 계산해줘")
        self.assertEqual(material["tools"]["calculations"][0]["values"]["quantity"], 106)
        self.assertFalse(self.model_calls)
        different = await follow("방문 손잡이 교체 방법 알려줘", "일체형 PC의 종류를 알려줘")
        self.assertIsNone(different["repair_result"])
        self.assertIsNone(different["tools"]["followup"])

    async def test_review_state_is_bound_to_account_room_history_and_expiration(self):
        room, owner = uuid4(), uuid4()
        turns = ["교체형 전구", "확인했습니다"]
        with patch("app.repair_followup.time", return_value=10000) as clock:
            token = issue_review_state(room, owner, turns, guide_id="user_replaceable_bulb",
                                       fixture="screw_bulb", scope="single_light_failure", flicker=False)
            self.assertIsNotNone(read_review_state(token, room, owner, turns))
            self.assertIsNone(read_review_state(token, room, uuid4(), turns))
            self.assertIsNone(read_review_state(token, uuid4(), owner, turns))
            self.assertIsNone(read_review_state(token, room, owner, turns + ["다른 질문"]))
            self.assertIsNone(read_review_state(token[:-2] + "xx", room, owner, turns))
            clock.return_value = 11800
            self.assertIsNone(read_review_state(token, room, owner, turns))
