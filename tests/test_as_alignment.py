"""Panel symptoms, prior choices and catalog-only repair search. No network."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.clarification import Observations, repeated_question
from app.as_analysis.rules import diagnosis_service_terms
from app.as_analysis.text import complete_repair, repair_context
from app.chat_intent import analyze_question
from app.image_search import _image_queries
from app.main import app
from app.nearby import NearbySearch, NearbySearchRequest
from app.repair_followup import SelectedOption
from app.schemas import ChatRequest, ImageSearchMetadata, SearchMetadata
from app.system_context import SystemContext
from app.tool_schema import NearbyPlace
from test_as_shared_flow import choices, message, model, pending, reply
import test_chat_tools as fixtures

REPORT = "싱크대 수납장 문이 한쪽으로 기울어졌어요."
FIRST = "문은 어느 쪽으로 기울었나요?"
LEFT = "왼쪽으로 기울었어요"
REPEAT = "싱크대 수납장 문이 왼쪽으로 기울어졌나요?"
LEADING = "문과 프레임 사이의 틈새를 관찰할 때, 힌지가 달린 쪽 (왼쪽) 과 손잡이가 있는 쪽 (오른쪽) 의 상단/하단 간격이 어떻게 다른가요?"
BAD = choices(REPEAT, "왼쪽으로 기울어졌습니다.", "오른쪽으로 기울어졌습니다.")


class AlignmentTests(unittest.IsolatedAsyncioTestCase):
    def test_direction_is_not_the_side_of_a_component(self):
        facts = Observations(REPORT + "\n" + LEFT, (FIRST,))
        self.assertTrue(repeated_question(FIRST, REPEAT))
        for q in [FIRST, REPEAT, LEADING, "왼쪽 경첩이 손상됐나요?", "문이 좌측으로 처졌나요?"]:
            self.assertFalse(facts.accepts_question(q), q)
        self.assertFalse(facts.accepts_option("하단은 좁고 상단이 벌어짐 (문짝이 아래로 처진 경우)"))
        self.assertFalse(facts.accepts_option("오른쪽이에요"))
        self.assertTrue(facts.accepts_question("문과 틀 사이의 간격은 위와 아래 중 어디가 더 좁았나요?"))
        known = Observations("왼쪽 경첩이 보이고 문짝이 기울었어요")
        self.assertTrue(known.accepts_question("왼쪽 경첩이 손상됐나요?"))
        self.assertFalse(known.accepts_question("오른쪽 손잡이가 흔들렸나요?"))

    def test_passive_fallback_only_once(self):
        for text in (REPORT, "붙박이장 문짝이 한쪽으로 처졌어요", "서랍이 삐뚤어졌어요"):
            card = Observations(text).next_card()
            self.assertIn("고정", card["question"])
            for option in card["options"]:
                facts = Observations(text + "\n" + option["label"], (card["question"],))
                self.assertFalse(facts.accepts_question(card["question"]))
                self.assertNotEqual(facts.next_card(), card)

    def test_component_photos_are_optional_during_diagnosis(self):
        q = analyze_question([message(REPORT)])
        self.assertEqual(len(_image_queries(q, force=False)), 1)
        self.assertEqual(len(_image_queries(q, force=True)), 2)

    def test_asset_and_hazard_priority(self):
        for text, trade in [(REPORT, "싱크대 문짝 수리"), ("하부장 문 경첩이 헐거워요", "싱크대 문짝 수리"),
                            ("붙박이장 문짝이 처져요", "가구 수리"), ("옷장 문이 기울어요", "가구 수리"),
                            ("화장실 문이 바닥에 끌려요", "방문 수리"), ("싱크대 옆 방문이 안 닫혀요", "방문 수리"),
                            ("싱크대 배수구가 막혔어요", "배수구 막힘 수리")]:
            self.assertEqual(diagnosis_service_terms(text, None, []), [trade], text)
        self.assertEqual(diagnosis_service_terms(REPORT, None, ["electrical"]), ["전기 안전 점검"])

    async def test_chat_drops_reconfirm_and_keeps_original_object(self):
        raw = dict(issue_area="싱크대 수납장 문", purpose="diagnose", risk_level="low", difficulty="easy",
                   information="missing", recommended_action="needs_more_info", clarification=BAD, possible_causes=[])
        for final in [False, True]:
            prior = (FIRST, LEFT, REPEAT, "왼쪽으로 기울어졌습니다.") if final else ()
            selection = SelectedOption(LEADING if final else FIRST, "first",
                                       "상단은 좁고 하단이 벌어짐" if final else LEFT, prior, "repair")
            body = ChatRequest(messages=[message(t) for t in (REPORT, *prior[1::2], selection.label)])
            if final:
                raw.update(information="sufficient", recommended_action="complex", clarification=None)
            client = model(raw, BAD)
            ctx = repair_context(body, analyze_question(body.messages), selection,
                                 SystemContext.capture(client.settings.system_timezone))
            result = (await complete_repair(client, ctx, SearchMetadata(), ImageSearchMetadata(), "", {})).result
            if final:
                self.assertEqual(result.service_search, ["싱크대 문짝 수리"])
                self.assertEqual(result.difficulty, "unknown")
                self.assertTrue(result.safe_checks and result.professional_checks)
                self.assertFalse(result.repair_steps or result.clarification)
            else:
                self.assertIn("고정", result.clarification.question)
                self.assertTrue(result.clarification.id)

    async def test_market_drops_reconfirm(self):
        raw = pending(issue_area="싱크대 수납장 문", clarification=BAD)
        out = await AnalysisPipeline(model(raw, BAD, {})).for_market(
            REPORT, clarification_answer={"question": FIRST, "label": LEFT, "value": "first"})
        self.assertIn("고정", out["clarification"]["question"])
        self.assertFalse(out["repair_steps"])

    async def test_same_home_fallback_filters_and_radius(self):
        def place(name, category):
            return name, NearbyPlace(name=name, category=category, distance_m=100, address="테스트",
                                     latitude=35.22, longitude=129.22)
        bad = [place("가구 판매점", "가구"), place("휴대폰 수리", "수리업체"), place("싱크대 배수구 수리", "설비")]
        good = [place("시험 가구 수리", "가정,생활 > 가구")]
        for first, second in [(bad, good), (good, []), ([], [])]:
            kakao = SimpleNamespace(enabled=True, search=AsyncMock(side_effect=[first, second]))
            service = NearbySearch(kakao, 1000)
            query = "싱크대 문짝 수리"
            with patch("app.nearby.UserContextService") as ctx:
                ctx.return_value.home_coordinates = AsyncMock(return_value=(35.22, 129.22))
                ctx.return_value.saved_search_radius = AsyncMock(return_value=30000)
                out = await service.search(NearbySearchRequest(query=query, scope="home"), object())
            expected = [query] if first == good else [query, "가구 수리"]
            self.assertEqual([c.args for c in kakao.search.await_args_list],
                             [(q, (35.22, 129.22), 20000) for q in expected])
            self.assertEqual(out.location_source, "home")
            self.assertEqual([p.name for p in out.places], ["시험 가구 수리"] if first or second else [])
            self.assertEqual(out.status, "success" if first or second else "no_results")


class AlignmentApiTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.ChatToolTests.asyncSetUp
    external = fixtures.ChatToolTests.external
    chat = fixtures.ChatToolTests.chat
    places_stub = fixtures.ChatToolTests.places_stub

    async def test_web_diagnosis_to_repair_service(self):
        self.place_responses["싱크대 문짝 수리"] = []
        self.place_responses["가구 수리"] = [
            {"id": "fix", "place_name": "시험 가구 수리", "x": "129.221", "y": "35.221",
             "category_name": "가정,생활 > 가구", "road_address_name": "공개 주소",
             "place_url": "https://place.map.kakao.com/12"}]
        loc = {"source": "current", "latitude": 35.22, "longitude": 129.22, "consent": True}
        raw = dict(issue_area="방문", purpose="diagnose", information="sufficient", risk_level="low",
                   difficulty="easy", recommended_action="complex", possible_causes=[], clarification=None)
        with patch.object(app.state.ollama, "structured", return_value=reply(raw)):
            response = await self.chat(REPORT, headers=self.auth, location=loc, web_search="off", image_search="off")
        self.assertEqual(response.status_code, 200, response.text[:400])
        data = response.raise_for_status().json()
        self.assertEqual(data["repair_result"]["service_search"], ["싱크대 문짝 수리"])
        self.assertEqual([query["query"] for _, query in self.kakao], ["싱크대 문짝 수리", "가구 수리"])
        self.assertEqual(data["tools"]["nearby"]["places"][0]["name"], "시험 가구 수리")
