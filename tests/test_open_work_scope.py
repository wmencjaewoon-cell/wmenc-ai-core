"""Model fixtures exercise both entry points and the mandatory server vetoes."""
import unittest

from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.decision import Decision
from app.as_analysis.diagnostics import AnalysisTrace
from app.as_analysis.text import complete_repair
from app.as_analysis.work_scope import assess_work, instruction_risk, surface_violation
from app.chat_intent import analyze_question, reports_symptom
from app.repair_safety import guide_validation_error
from app.repair_schema import GuideDraft
from app.schemas import ImageSearchMetadata, SearchMetadata
from repair_fixtures import repair_draft, review_verdict
from test_as_portable import context
from test_as_shared_flow import message, model
from test_market_analysis_pipeline import diagnosis, self_manual
from test_report_resources import decision


def fixture(noun="방충망"):
    text = f"{noun}에 작은 구멍이 났는데 직접 보수하는 방법 알려줘."
    limits = dict(decision(noun), access="conditional", access_quote="")
    stop = ["손이 닿지 않거나 손상이 넓으면 작업을 중단하세요."]
    rows = [
        ("prepare", "표면 준비", "바닥에 서서 손이 닿는지 확인하고 마른 천으로 주변 먼지를 닦아 냅니다.",
         "손이 닿지 않으면 시작하지 마세요.", "붙일 면이 깨끗하고 건조합니다."),
        ("repair", "구멍 덮기", f"{noun}의 작은 구멍을 덮도록 보수 패치를 안쪽에서 평평하게 붙입니다.",
         "주변이 더 찢어지지 않게 잡아당기지 마세요.", "손상된 범위가 모두 가려져 있습니다."),
        ("verify", "마감 상태 확인", "패치 가장자리가 들뜨지 않고 구멍이 남지 않았는지 눈으로 확인합니다.",
         "확인할 때 세게 누르지 마세요.", "틈이 없고 가장자리가 모두 밀착됐습니다."),
    ]
    tools, parts = ["마른 천"], ["보수 패치"]
    raw = repair_draft(issue_area=noun, risk_level="low", purpose="diagnose", information="sufficient",
        difficulty="easy", decision=limits, recommended_action="self_repair", stop_conditions=stop,
        guide=dict(target=noun, operation="restore", tools=tools, parts=parts, steps=[
            dict(phase=p, title=t, description=d, precautions=w, completion_check=c) for p,t,d,w,c in rows]))
    first = diagnosis(issue_area=noun, problem_summary=text, purpose="diagnose", information="sufficient",
        risk_level="low", difficulty="easy", guide_key=None, observations=[], limitations=[],
        possible_causes=["작은 구멍은 표면이 물체에 걸려 찢어진 흔적일 수 있습니다."],
        safety_basis="손이 닿는 겉면에서만 가능한 간단한 작업입니다.",
        allowed_scope=[dict(target=noun, operation="restore")],
        preconditions=["손상이 작고 주변이 온전한지 확인해야 합니다."],
        reason="작은 손상은 겉면을 덮어서 보수할 수 있습니다.", decision=limits)
    manual = self_manual(tools=tools, parts=parts, service_search=[], purchase_search=[], stop_conditions=stop,
        repair_steps=[dict(phase=p, target=noun if p == "repair" else None, title=t, detail=d) for p,t,d,w,c in rows])
    return text, raw, first, manual


class OpenScopeTests(unittest.IsolatedAsyncioTestCase):
    async def chat(self, text, *replies):
        client = model(*replies)
        response = await complete_repair(client, context(text, client), SearchMetadata(), ImageSearchMetadata(), "", {})
        return response.result

    async def test_novel_surfaces_in_chat(self):
        for noun in ("방충망", "모기장", "텐트 망사"):
            with self.subTest(subject=noun):
                text, raw, _, _ = fixture(noun)
                self.assertEqual(analyze_question([message(text)]).intent, "repair")
                self.assertTrue(reports_symptom(text))
                result = await self.chat(text, raw, review_verdict())
                self.assertEqual(result.procedure_status, "validated", result.validation_failure_codes)
                self.assertIn("실내 바닥", result.applicability[0])
                self.assertIn("시작하지", result.stop_conditions[0])
                self.assertEqual(result.parts[0].name, "보수 패치")

    async def test_same_work_in_specialist(self):
        text, _, raw, manual = fixture()
        trace = AnalysisTrace(model="mock")
        result = await AnalysisPipeline(model(raw, manual, review_verdict())).for_market(text, trace=trace)
        self.assertEqual(trace.manual_status, "validated", trace.validation_failure_codes)
        self.assertIn("실내 바닥", result["repair_steps"][0])
        self.assertEqual(result["parts"], ["보수 패치"])

    async def test_reviewer_veto(self):
        text, raw, _, _ = fixture()
        result = await self.chat(text, raw, review_verdict(safe=False, decision="reject"))
        self.assertFalse(result.repair_steps)
        self.assertIn("semantic_unsafe", result.validation_failure_codes)

    def test_vetoes_are_independent_of_model(self):
        text, raw, first, _ = fixture()
        def check(facts, **changes):
            return assess_work(facts, first["allowed_scope"], risk="low", information="sufficient",
                               hazards=False, decision=Decision(**{**raw["decision"], **changes})).route
        self.assertEqual(check(text), "candidate")
        for phrase in ("사다리에 올라야 해요", "창문 밖으로 몸을 내밀어야 해요", "가스 배관 옆", "전기 배선",
                       "내력벽", "천장 내부", "고압 상태", "석면", "커터칼로 절단", "손이 닿지 않아요"):
            self.assertEqual(check(text + " " + phrase), "professional", phrase)
        self.assertEqual(check(text, access="unsafe"), "professional")
        self.assertEqual(check(text, boundary="professional"), "professional")
        self.assertEqual(check(text, boundary="user_serviceable"), "clarify")
        self.assertEqual(check(text, access="observed", access_quote="실내에서 손이 닿아요"), "clarify")
        self.assertEqual(check(text.replace("방충망", "게시판")), "clarify")

    def test_no_disassembly_or_unused_supplies(self):
        text, raw, _, _ = fixture()
        guide = GuideDraft(**raw["guide"])
        self.assertEqual(guide_validation_error(guide.model_copy(update={"tools":["집게"]}),
                                               text, raw["stop_conditions"]), "procedure_unused_supply")
        guide.steps[1].description += " 덮개를 열고 나사를 풀어 주세요."
        self.assertTrue(surface_violation(Decision(**raw["decision"]), guide.steps))
        self.assertTrue(instruction_risk("사다리에 올라가서 확인한 뒤 작업을 중단하세요."))
        self.assertTrue(instruction_risk("전선을 연결하고 이상이 있으면 중단하세요."))
        self.assertFalse(instruction_risk("사다리가 필요하면 작업을 중단하세요."))

    async def test_unlisted_purchase_links_are_manual_only(self):
        from types import SimpleNamespace
        from app.as_analysis.resources import supply, supply_keys
        from app.product_search import ProductSearchService

        text, raw, _, _ = fixture()
        raw["guide"]["purchase_search"] = [
            {"item": "보수 패치", "store_types": ["철물점", "무관한 상호"]},
            {"item": "다른 부품", "store_types": ["다이소"]}]
        result = await self.chat(text, raw, review_verdict())
        self.assertEqual([(x.item, x.store_types) for x in result.purchase_search], [("보수 패치", ["철물점"])])
        row = supply("보수 패치", "part-1", "part", "방충망", None, ["철물점"], True, in_step=True)
        self.assertTrue(supply_keys([row]) and row.online)
        for name in ("우리집 주소", "010-0000-0000", "전기 배선", "https://example.com", "고객 이름"):
            self.assertFalse(supply(name, "p", "part", "", None, [], True, in_step=True).online)
        service = ProductSearchService(SimpleNamespace(product_search_enabled=True), SimpleNamespace(enabled=True))
        reply = await service.for_chat("auto", text, history=[text], report=result)
        self.assertEqual([x.product_title for x in reply.merchant_search_links], ["보수 패치"] * 2)
        self.assertFalse(reply.products or reply.product_attempts)
        disabled = await service.for_chat("off", text, history=[text], report=result)
        self.assertFalse(disabled.merchant_search_links)

    async def test_height_is_blocked_before_either_model_call(self):
        text = "사다리를 타고 창문 밖으로 몸을 내밀어야 합니다. " + fixture()[0]
        client = model()
        chat = await complete_repair(client, context(text, client), SearchMetadata(), ImageSearchMetadata(), "", {})
        market = await AnalysisPipeline(client).for_market(text)
        self.assertFalse(chat.result.repair_steps or market["repair_steps"])
        self.assertEqual((chat.result.risk_level, market["risk_level"]), ("high", "high"))
        client.structured.assert_not_awaited()

    def test_actual_action_needed_on_named_target(self):
        text, raw, _, _ = fixture()
        guide = GuideDraft(**raw["guide"])
        guide.steps[1].description = "방충망의 구멍에 보수 패치를 대고 크기가 같은지 확인합니다."
        self.assertEqual(guide_validation_error(guide, text, raw["stop_conditions"]),
                         "procedure_action_or_check_missing")
