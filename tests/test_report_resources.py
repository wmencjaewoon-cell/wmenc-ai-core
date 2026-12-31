"""No live services. Novel objects exist only in test inputs."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.analysis_schema import DiagnosisOutput
from app.as_analysis.decision import Decision, checked_focus, service_choices
from app.as_analysis.diagnostics import AnalysisTrace
from app.as_analysis.resources import report_resources, supply, supply_keys
from app.as_analysis.reviewed_guides import ReviewedGuides
from app.as_analysis.targets import target_identity
from app.as_analysis.text import complete_repair
from app.as_analysis.visuals import build_visuals, RepairVisuals
from app.main import app
from app.repair_schema import RepairDraft
from app.schemas import ImageResult, ImageSearchMetadata, SearchMetadata
from app.tool_schema import NearbyResult
from repair_fixtures import review_verdict
from test_as_shared_flow import choices, model, pending
from test_as_portable import context
from test_market_analysis_pipeline import diagnosis, self_manual, ollama_response
import test_web_api as web


def decision(subject, status="none", paths=None, trades=None):
    return {"subject_quote": subject, "boundary": "surface", "access": "observed", "access_quote": "손이 닿는" if status=="none" else subject,
            "question_check": {"status": status, "paths": paths or []},
            "trades": trades or []}


def clean_fixture(noun):
    text = f"{noun} 표면에 먼지가 묻었어요. 손이 닿는 외부를 마른 천으로 청소하고 싶어요."
    assessment = diagnosis(issue_area=noun, problem_summary=text, purpose="clean", information="sufficient",
                           risk_level="low", difficulty="easy", guide_key=None, observations=[text],
                           possible_causes=["겉면에 쌓인 먼지가 얼룩처럼 보일 수 있습니다."],
                           safety_basis="손에 닿는 겉면을 마른 천으로 닦는 작업입니다.",
                           allowed_scope=[{"target": noun, "operation": "clean"}],
                           preconditions=["바닥에 서서 손이 닿는 겉면이고 깨진 곳이 없어야 합니다."],
                           reason="겉면의 먼지를 부드럽게 닦을 수 있습니다.", limitations=[],
                           decision=decision(noun))
    manual = self_manual(tools=["마른 천"], service_search=[], purchase_search=[],
                         stop_conditions=["표면이 벗겨지거나 흔들리면 작업을 중단하세요."],
                         repair_steps=[
                             {"phase": "prepare", "target": None, "title": "표면과 천 확인",
                              "detail": "마른 천에 단단한 알갱이가 없는지 확인하고 깨끗한 면을 펼쳐 주세요."},
                             {"phase": "repair", "target": noun, "title": "표면 먼지 청소",
                              "detail": f"{noun} 표면에 마른 천을 가볍게 대고 한 방향으로 천천히 먼지를 닦아 냅니다."},
                             {"phase": "verify", "target": None, "title": "마감 상태 확인",
                              "detail": "먼지가 남지 않고 긁힌 곳이나 표면 손상이 없는지 눈으로 확인하세요."}])
    return text, assessment, manual


class ReportTests(unittest.IsolatedAsyncioTestCase):
    def test_common_model_contract_and_negative_decisions(self):
        for schema in (RepairDraft, DiagnosisOutput):
            props = schema.generation_schema()
            self.assertIn("decision", props["required"])
            self.assertIn("trades", props["$defs"]["Decision"]["properties"])
        q = choices("이미 관찰한 변화는 무엇인가요?", "빠져 있었어요", "금이 갔어요")
        for status in ("answered", "assumption", "same_action", "none", "new"):
            self.assertIsNone(checked_focus({**q, "question_check": {"status": status,
                                                                   "paths": ["clean", "clean"]}}))
        self.assertEqual(checked_focus({**q, "question_check": {"status": "new",
                                                               "paths": ["stop", "check_fit"]}}), q)

    def test_trades_require_grounding_and_catalog(self):
        result = Decision(**decision("책상", trades=["가구 수리", "https://private.test", ]))
        self.assertEqual(service_choices(result, "책상이 흔들려요", []), ["가구 수리"])
        self.assertFalse(service_choices(result, "다른 건입니다", []))
        self.assertEqual(service_choices(result, "책상", ["조명 수리"]), ["조명 수리"])

    async def test_focus_veto_is_final_for_both_entry_points(self):
        q = choices("이미 보신 자국은 어디에 있었나요?", "테두리에 있었어요", "중앙에 있었어요")
        veto = {**q, "question_check": {"status": "answered", "paths": []}}
        text = "선반 테두리에 자국이 있어요"
        raw = dict(issue_area="선반", purpose="diagnose", information="missing", risk_level="low",
                   difficulty="unknown", recommended_action="needs_more_info", clarification=q)
        client = model(raw, veto)
        out = await complete_repair(client, context(text, client), SearchMetadata(), ImageSearchMetadata(), "", {})
        self.assertFalse(out.result.clarification or out.result.repair_steps)
        self.assertEqual(out.result.recommended_action, "complex")
        specialist = await AnalysisPipeline(model(pending(issue_area="선반", clarification=q), veto)).for_market(text)
        self.assertFalse(specialist["clarification"] or specialist["repair_steps"])
        self.assertNotEqual(specialist["recommended_action"], "needs_more_info")

    async def test_local_targets_without_prebuilt_guides(self):
        for noun in ("책상 정리함", "화분 받침대", "낮은 선반", "타일"):
            with self.subTest(subject=noun):
                text, raw, manual = clean_fixture(noun)
                self.assertTrue(target_identity(noun).id.startswith("local_"))
                client = model(raw, manual, review_verdict())
                trace = AnalysisTrace(model="mock")
                result = await AnalysisPipeline(client).for_market(text, trace=trace)
                self.assertEqual(trace.manual_status, "validated", trace.validation_failure_codes)
                self.assertEqual(result["recommended_action"], "self_repair")
                self.assertIn("마른 천", result["tools"])
                self.assertFalse(result["parts"])
                self.assertFalse(result.get("decision"))
                self.assertTrue(result["stop_conditions"])
                self.assertEqual([s.phase for s in trace.steps][-2:], ["repair", "verify"])
                if noun == "타일":
                    provider = SimpleNamespace(image_enabled=True,
                        settings=SimpleNamespace(as_image_trusted_domains={"maker.example"}, image_search_max_queries=3,
                                                 image_search_max_total=5))
                    images = [ImageResult(id=i, title="타일 표면 먼지 청소", image_url=f"https://{host}/a.jpg",
                                          source_url=f"https://{host}/source") for i, host in
                              enumerate(("wrong.example", "maker.example"), 1)]
                    provider.search_images = AsyncMock(return_value=SimpleNamespace(results=images, status="success"))
                    bundle = await build_visuals(uuid4(), result, trace, ReviewedGuides(), provider, include_images=True)
                    self.assertEqual([img.source_url for img in bundle.images], ["https://maker.example/source"])
                    self.assertEqual(provider.search_images.await_args.args, ("타일 청소",))
                    self.assertTrue(bundle.steps[-2].image_ids)

    def test_condition_and_private_text_are_not_search_terms(self):
        row = supply("십자드라이버", "tool-1", "tool", "", "이미 있으면 구매하지 마세요.", [], True)
        self.assertFalse(supply_keys([row]))
        self.assertTrue(row.online)
        self.assertTrue(all(link.kind == "search" and link.url.startswith("https://") for link in row.online))
        private = supply("비공개 주소 010-2345-6789", "part-1", "part", "", None, [], True)
        self.assertFalse(private.online or supply_keys([private]))

    async def test_hazards_cannot_offer_purchase_or_request_location(self):
        for change in ({"hazards": ["gas"]}, {"safety_uncertain": True}, {"risk_level": "high"},
                       {"clarification": {"question": "?"}}, {"recommended_action": "emergency"}):
            report = {"recommended_action": "self_repair", "risk_level": "low", **change}
            out = await report_resources(report, RepairVisuals(), validated=True, include_images=True,
                                         online=True, location=None, home_id=uuid4(), nearby=None, session=None)
            self.assertFalse(out.items or out.shops or out.professionals or out.repair_inquiry)


class ReportWebTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = web.WebAPITests.asyncSetUp
    post_analysis = web.WebAPITests.post_analysis
    searx = web.WebAPITests.searx
    ollama = web.WebAPITests.ollama
    supabase = web.WebAPITests.supabase

    async def test_supplies_locations_and_providers_are_separate(self):
        self.responses = [ollama_response(diagnosis()), ollama_response(self_manual())]
        def find(payload, session, *, supply_trades):
            self.assertIsNotNone(session.user_id)
            self.assertEqual(payload.location.source, "current")
            return NearbyResult(status="no_results", kind="product_store" if supply_trades else "repair_service")

        location = {"source": "current", "latitude": 35.2, "longitude": 129.22, "consent": True}
        with patch.object(app.state.tools.nearby, "search", side_effect=find) as lookup:
            data = (await self.post_analysis(location=location)).raise_for_status().json()
        self.assertEqual(lookup.await_count, 2)
        resources = data["resources"]
        row = resources["items"][0]
        self.assertEqual(row["item_id"], data["tools"][0]["id"])
        self.assertTrue(row["store_types"] and row["online"] and row["step_ids"])
        self.assertEqual(row["kind"], "tool")
        self.assertTrue(resources["repair_inquiry"])
        self.assertEqual(resources["shops"]["kind"], "product_store")
        self.assertEqual(resources["professionals"]["kind"], "repair_service")
        self.assertTrue(all("129.22" not in json.dumps(r) for r in self.model_requests))
        self.assertNotIn("decision", data["report"])

    async def test_no_implicit_location_or_links_when_disabled(self):
        self.responses = [ollama_response(diagnosis()), ollama_response(self_manual())]
        with patch.object(app.state.tools.nearby, "search") as lookup:
            data = (await self.post_analysis(include_purchase_links=False, include_images=False)).raise_for_status().json()
        lookup.assert_not_awaited()
        self.assertEqual(data["resources"]["shops"]["status"], "location_required")
        self.assertEqual(data["resources"]["photo_status"], "off")
        self.assertFalse(data["resources"]["items"][0]["online"] or self.search_queries)
