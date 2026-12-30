"""Regression tests for shared A/S flows. No live model, credentials or network."""
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.clarification import Observations, focus_context, focused_card_ok, _TIMING_CARD
from app.as_analysis.procedures import select_procedure
from app.as_analysis.reviewed_guides import ReviewedGuides
from app.as_analysis.text import classify_method, complete_repair, repair_context
from app.as_analysis.visuals import link_chat_steps
from app.chat_intent import analyze_question
from app.main import app
from app.nearby import _queries
from app.repair_schema import RepairResult, RepairStep
from app.schemas import ChatRequest, ImageResult, ImageSearchMetadata, SearchMetadata
from app.system_context import SystemContext
from repair_fixtures import shower_guide
from test_as_shared_flow import HOSE, message, model, pending, reply
import test_chat_tools as fixtures


def context(text, client):
    body = ChatRequest(messages=[message(text)])
    q = replace(analyze_question(body.messages), intent="repair")
    return repair_context(body, q, None, SystemContext.capture(client.settings.system_timezone))


def route(target, action="바꾸는", operation="replace"):
    return {"method": True, "operation": operation, "target": target, "action": action}


class SharedFlow(unittest.IsolatedAsyncioTestCase):
    async def test_paraphrased_requests_use_existing_guides(self):
        for name in ("샤워기 호스", "방문 손잡이"):
            text = f"{name} 바꾸는 방법 사진이랑 같이 알려줘"
            client = model(route(name))
            method = await classify_method(client, analyze_question([message(text)]), None)
            chosen = select_procedure(context(text, client), ReviewedGuides.load(None), "mock", method=method)
            self.assertIsNotNone(chosen)
            self.assertEqual(chosen.guide.operation, "replace")
            self.assertEqual(client.structured.await_count, 1)

    async def test_route_is_not_permission(self):
        for text, data in (
            ("샤워기 호스 바꾸는 방법", route("방문 손잡이")),
            ("샤워기 호스 바꾸는 방법", route("샤워기 호스", "끼우기")),
            ("샤워기 호스 바꾸는 방법", route("샤워기 호스", operation="other")),
            ("샤워기 호스 바꾸는 방법 말고 청소만", route("샤워기 호스")),
            ("방화문 방문 손잡이 바꾸는 방법", route("방문 손잡이")),
            ("샤워기 호스와 방문 손잡이 바꾸는 방법", route("샤워기 호스")),
            ("방문이 안 닫혀요. 수리 방법 알려줘", route("방문 손잡이")),
            ("교체형 전구 바꾸는 방법", route("교체형 전구")),
        ):
            client = model(data)
            method = await classify_method(client, analyze_question([message(text)]), None)
            self.assertIsNone(select_procedure(context(text, client), ReviewedGuides.load(None),
                                               "mock", method=method), text)

    async def test_incomplete_classifier_is_not_a_guide(self):
        client = model()
        response = reply(route("샤워기 호스"))
        response.done_reason = "length"
        client.structured = AsyncMock(return_value=response)
        text = "샤워기 호스 바꾸는 방법"
        self.assertFalse((await classify_method(client, analyze_question([message(text)]), None)).method)

    def test_questions_are_separate_from_evidence(self):
        history = (HOSE["question"], "나사 형태예요")
        data = focus_context("호스", "replace", [], history)
        self.assertEqual(data["avoid_questions"], [history[0]])
        self.assertEqual(data["previous_answers"], [history[1]])
        self.assertFalse(focused_card_ok("이미 알고 계신 양쪽 연결 방식은 무엇인가요 ?", HOSE["options"], history[::2]))
        self.assertFalse(focused_card_ok(HOSE["question"], HOSE["options"][:2], ()))

    def test_drain_blockage_does_not_imply_a_leak_or_strainer(self):
        facts = Observations("세면대에 물이 안내려가요")
        self.assertTrue(facts.drainage)
        self.assertFalse(facts.accepts_option("물만 내려가고 있을 뿐 바닥에 고이지 않음"))
        self.assertFalse(facts.accepts_question("거름망을 제거하면 바로 내려가나요?"))

    async def test_chat_focus_failure_never_strands_user(self):
        raw = shower_guide()
        raw.update(purpose="replace", information="missing", guide=None, recommended_action="needs_more_info",
                   clarification=_TIMING_CARD)
        client = model(raw, {})
        out = await complete_repair(client, context("샤워기 호스 교체 방법 알려줘", client),
                                    SearchMetadata(), ImageSearchMetadata(), "", {})
        self.assertEqual(out.result.recommended_action, "complex")
        self.assertEqual(out.result.analysis_status, "limited")
        self.assertFalse(out.result.clarification or out.result.repair_steps or out.result.purchase_search)
        self.assertTrue(out.result.professional_checks)

    async def test_market_keeps_already_checked_specific_question(self):
        client = model(pending("replace", issue_area="샤워기 호스", clarification=HOSE), {})
        out = await AnalysisPipeline(client).for_market("샤워기 호스 바꾸는 방법 알려줘")
        self.assertEqual(out["clarification"], HOSE)
        self.assertFalse(out["repair_steps"])

    async def test_chat_retains_valid_card_if_focus_times_out(self):
        raw = shower_guide()
        raw.update(purpose="replace", information="missing", guide=None, recommended_action="needs_more_info",
                   clarification=HOSE)
        client = model()
        client.structured = AsyncMock(side_effect=[reply(raw), TimeoutError()])
        out = await complete_repair(client, context("샤워기 호스 교체 방법 알려줘", client),
                                    SearchMetadata(), ImageSearchMetadata(), "", {})
        self.assertEqual(out.result.clarification.question, HOSE["question"])
        self.assertFalse(out.result.repair_steps)

    def test_service_and_retail_are_separate(self):
        self.assertEqual(_queries("샤워기 호스").kind, "product_store")
        for term in ("방문 수리", "조명 수리", "세면대 설비 수리"):
            plan = _queries(f"{term} 수리업체")
            self.assertEqual(plan.kind, "repair_service")
            self.assertIn((term, ""), plan.primary)

    async def test_multiple_validated_steps_one_query_and_no_private_terms(self):
        steps = [RepairStep(phase="repair", title=title, description="개인 주소 등 비공개 설명",
                            precautions="작업 중 주의", completion_check="완료 후 확인", step_id=str(i))
                 for i, title in enumerate(("고정판 조정", "연결부 조정"))]
        report = RepairResult(issue_area="서랍 손잡이", problem_summary="고정",
                              risk_level="low", difficulty="easy", recommended_action="self_repair",
                              procedure_status="validated", repair_steps=steps)
        settings = SimpleNamespace(image_search_max_queries=3, image_search_max_total=3,
                                   as_image_trusted_domains={"example.org"})
        results = [ImageResult(id=i, title="서랍 손잡이 " + title, image_url=f"https://example.org/{i}.jpg",
                               source_url=f"https://{domain}/guide")
                   for i, (title, domain) in enumerate([("고정판 조정", "untrusted.net"),
                      ("고정판 조정", "example.org"), ("연결부 조정", "example.org")], 1)]
        search = SimpleNamespace(settings=settings, image_enabled=True,
            search_images=AsyncMock(return_value=SimpleNamespace(results=results, status="success")))
        images = ImageSearchMetadata()
        await link_chat_steps(report, ("cabinet_handle", "adjust"), images, search)
        search.search_images.assert_awaited_once_with("서랍 손잡이 조정")
        self.assertEqual([step.image_ids for step in steps], [[1], [2]])
        self.assertEqual([i.source_domain for i in images.images], ["example.org", "example.org"])
        self.assertTrue(all(i.content_verification == "not_checked" for i in images.images))
        self.assertEqual(images.image_search_checks[0]["linked_count"], 2)
        report.risk_level = "high"
        for step in steps:
            step.image_ids.clear()
        await link_chat_steps(report, ("cabinet_handle", "adjust"), ImageSearchMetadata(), search)
        self.assertEqual(search.search_images.await_count, 1)


class ApiFlow(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.ChatToolTests.asyncSetUp
    external = fixtures.ChatToolTests.external
    chat = fixtures.ChatToolTests.chat
    places_stub = fixtures.ChatToolTests.places_stub

    async def test_web_chat_routes_the_paraphrase(self):
        with patch.object(app.state.ollama, "structured", return_value=reply(route("샤워기 호스"))) as generate:
            response = await self.chat("샤워기 호스 바꾸는 방법 사진이랑 같이 알려줘", headers=self.auth,
                                       web_search="off", product_search="off", image_search="off")
        self.assertEqual(response.status_code, 200, response.text[:120])
        self.assertEqual(response.json()["repair_result"]["procedure_status"], "reviewed")
        self.assertEqual(generate.await_count, 1)

    async def test_expert_lookup_uses_consent_and_only_matching_business(self):
        text = "일체형 LED 전등이 안 켜져요"
        self.place_responses["조명 수리"] = [
            {"id": "fix", "place_name": "시험 조명 수리", "x": "129.221", "y": "35.221",
             "category_name": "가정,생활 > 조명수리", "road_address_name": "공개 주소",
             "place_url": "https://place.map.kakao.com/12"},
        ]
        loc = {"source": "current", "latitude": 35.22, "longitude": 129.22, "consent": False}
        first = (await self.chat(text, headers=self.auth, location=loc)).raise_for_status().json()
        self.assertFalse(self.kakao)
        self.assertEqual(first["tools"]["nearby"]["status"], "location_required")
        loc["consent"] = True
        result = (await self.chat(text, headers=self.auth, location=loc)).raise_for_status().json()
        self.assertEqual(result["tools"]["nearby"]["kind"], "repair_service")
        self.assertEqual(result["tools"]["nearby"]["places"][0]["name"], "시험 조명 수리")
        self.assertFalse(result["products"] or result["repair_result"]["repair_steps"])

    async def test_opt_out_keeps_instructions_and_does_not_fetch_images(self):
        self.settings.image_search_enabled = True
        data = (await self.chat("사진 없이 샤워기 호스 교체 방법 알려줘", headers=self.auth,
                                product_search="off")).raise_for_status().json()
        self.assertEqual(data["repair_result"]["procedure_status"], "reviewed")
        self.assertFalse(data["images"] or self.image_queries)

    async def test_catalog_trade_is_never_a_location(self):
        from app.nearby import NearbySearch, NearbySearchRequest
        from app.as_analysis.rules import SERVICE_TRADES
        kakao = SimpleNamespace(enabled=True, search=AsyncMock())
        service = NearbySearch(kakao, 1000)
        for trade in SERVICE_TRADES:
            out = await service.search(NearbySearchRequest(query=trade), None)
            self.assertEqual(out.status, "location_required", trade)
            self.assertEqual(out.kind, "repair_service", trade)
        kakao.search.assert_not_awaited()
