"""Market report boundary tests. No Ollama, DB, shop or image network calls."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from app.api import search_images
from app.as_analysis.analysis_job import AnalysisJobs
from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.clarification import focused_card_ok
from app.as_analysis.market import MarketJobRequest
from app.as_analysis.procedures import request_procedure, reviewed_step_image
from app.as_analysis.reviewed_guides import ReviewedGuides
from app.errors import ApiError
from app.system_context import SystemContext
from repair_fixtures import review_verdict
from test_as_shared_flow import choices, model, pending, HOSE
from test_market_analysis_pipeline import DESCRIPTION, diagnosis, self_manual


def intent(name, action="교체"):
    return dict(method=True, operation="replace", target=name, action=action, standalone=True)


def job(description, **fields):
    return MarketJobRequest(analysis_id=uuid4(), user_id=uuid4(), lease_id=uuid4(),
                            categories=["간편 A/S"], description=description, **fields)


class MarketReports(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guides = ReviewedGuides.load(None)

    async def result(self, client, request):
        worker = AnalysisJobs(AnalysisPipeline(client, self.guides), None, None, None, 1)
        result = await worker._result(request)
        self.assertEqual(result["status"], "completed", result)
        return result

    async def test_market_and_chat_use_same_published_steps(self):
        for name, action in (("방문 손잡이", "교체"), ("샤워기 호스", "바꾸는")):
            client = model(intent(name, action))
            result = await self.result(client, job(f"{name} {action} 방법 사진이랑 같이 알려줘"))
            report = result["raw_result"]
            self.assertEqual(result["presentation"], dict(
                difficulty="easy", information="sufficient", manual_status="reviewed_guide"))
            self.assertEqual(report["recommended_action"], "self_repair")
            self.assertFalse(report["possible_causes"] or report["hazards"] or report["clarification"])
            self.assertNotIn("추가 확인이 필요", report["reason"])
            self.assertTrue(report["parts"] and report["tools"] and report["stop_conditions"])
            self.assertTrue(report["service_search"] and report["purchase_search"])
            for item in report["purchase_search"]:
                self.assertIn(item["item"], report["parts"] + report["tools"])
            self.assertTrue(report["repair_steps"][0].startswith("작업 가능 조건 확인:"))
            for row in report["repair_steps"][1:]:
                self.assertIn("주의 ·", row)
                self.assertIn("완료 확인 ·", row)
                self.assertLessEqual(len(row), 600)
            # A complete catalogue command takes the same path as chat, with no model call.
            self.assertEqual(client.structured.await_count, 0 if action == "교체" else 1)

    async def test_step_photos_are_exact_and_fallback_is_preserved(self):
        client = model(intent("샤워기 호스"))
        result = await self.result(client, job("샤워기 호스 교체 방법"))
        report = result["raw_result"]
        search = SimpleNamespace(image_enabled=True, search_images=AsyncMock(return_value=None))
        pipeline = AnalysisPipeline(client, self.guides)
        found = []
        for n, row in enumerate(report["repair_steps"][1:], 1):
            heading = row.split(":")[0]
            name = report["issue_area"]
            query = heading if name in heading else f"{name} {heading}"
            response = await search_images(query, search, pipeline, 4)
            if response:
                found.append(n)
                self.assertEqual(response.results[0].origin, "reviewed_guide")
                self.assertEqual(response.results[0].title, query)
                self.assertTrue(response.results[0].source_url.startswith("https://"))
        self.assertEqual(found, [4, 5, 6])
        self.assertEqual(search.search_images.await_count, 4)

    async def test_image_policy_and_ambiguous_heading(self):
        query = "샤워기 호스 양쪽 너트의 패킹 확인"
        self.assertIsNotNone(reviewed_step_image(query, self.guides))
        self.assertIsNone(reviewed_step_image(query, ReviewedGuides(guides=self.guides.guides * 2)))
        search = SimpleNamespace(image_enabled=True, search_images=AsyncMock(return_value=None))
        pipeline = AnalysisPipeline(model(), self.guides)
        with self.assertRaises(ApiError):
            await search_images("010-1234-5678 " + query, search, pipeline)
        search.search_images.assert_not_awaited()
        search.image_enabled = False
        await search_images(query, search, pipeline)
        search.search_images.assert_awaited_once_with(query, None)

    async def test_generic_method_is_not_permission(self):
        for text, reply in (
            ("방화문 방문 손잡이 교체 방법", intent("방문 손잡이")),
            ("샤워기 호스가 새요. 교체 방법", dict(intent("샤워기 호스"), standalone=False)),
            ("샤워기 호스 교체 방법", intent("방문 손잡이")),
            ("샤워기 호스 교체 방법", intent("샤워기 호스", "설치")),
            ("샤워기 호스 교체 방법", dict(intent("샤워기 호스"), standalone="true")),
            ("교체형 전구 교체 방법", intent("교체형 전구")),
            ("방문 손잡이가 떨어졌어요 교체 방법", intent("방문 손잡이")),
        ):
            result = await request_procedure(text, text, self.guides, model(reply), SystemContext.capture("Asia/Seoul"))
            self.assertIsNone(result, text)

    async def test_no_general_guide_for_symptoms_photos_or_followups(self):
        text = "샤워기 호스 교체 방법"
        answer = dict(question=HOSE["question"], **HOSE["options"][0])
        with patch("app.as_analysis.analysis_pipeline.request_procedure", new_callable=AsyncMock) as shortcut:
            for kw in ({"images": ("photo",)}, {"clarification_answer": answer}, {"video_frame_counts": [1]}):
                pipeline = AnalysisPipeline(model(pending("replace"), HOSE), self.guides)
                await pipeline.for_market(text, **kw)
            shortcut.assert_not_awaited()
        client = model(pending("replace", issue_area="샤워기 호스"), HOSE)
        result = await self.result(client, job(text, symptoms=["연결부 누수"]))
        self.assertFalse(result["raw_result"]["repair_steps"])
        self.assertNotIn("standalone", client.structured.await_args_list[0].kwargs["output_format"]["properties"])

    async def test_answered_symptom_uses_validated_manual_and_search_terms(self):
        raw = diagnosis(purpose="diagnose", information="sufficient", risk_level="low", difficulty="easy")
        manual = self_manual(purchase_search=[dict(item="십자드라이버", store_types=["욕실용품점"])])
        request = job(DESCRIPTION, clarification_answer=dict(
            question="어디가 흔들리나요?", value="handle", label="서랍 손잡이예요"))
        result = await self.result(model(raw, manual, review_verdict()), request)
        report = result["raw_result"]
        self.assertEqual(result["presentation"]["manual_status"], "validated")
        self.assertTrue(report["possible_causes"] and report["tools"] and report["repair_steps"])
        self.assertFalse(report["parts"])
        self.assertIn("공구점", report["purchase_search"][0]["store_types"])
        self.assertNotIn("욕실용품점", report["purchase_search"][0]["store_types"])

    def test_do_not_reconfirm_a_selected_location(self):
        previous = ("문제가 있는 위치는 어디인가요?",)
        answers = ("문과 문틀 사이",)
        bad = choices("문과 문틀 사이에 문제가 있나요?", "문제가 있어요", "문제가 없어요")
        good = choices("문이 닿는 범위는 어디인가요?", "한쪽 모서리만 닿아요", "밑면 전체가 닿아요")
        self.assertFalse(focused_card_ok(bad["question"], bad["options"], previous, answers))
        self.assertTrue(focused_card_ok(good["question"], good["options"], previous, answers))

    async def test_only_consistency_rejection_can_regenerate_and_must_be_rechecked(self):
        raw = diagnosis(purpose="diagnose", information="sufficient", risk_level="low", difficulty="easy")
        first = review_verdict(decision="reject", consistent=False)
        for accepted in (True, False):
            final = review_verdict() if accepted else first
            client = model(raw, self_manual(), first, self_manual(), final)
            result = await self.result(client, job(DESCRIPTION))
            self.assertEqual(client.structured.await_count, 5)
            self.assertEqual(bool(result["raw_result"]["repair_steps"]), accepted)
            self.assertEqual(bool(result["raw_result"]["purchase_search"]), accepted)
        for veto in ("safe", "target_matches", "operation_allowed", "sufficient", "feasible"):
            client = model(raw, self_manual(), {**first, veto: False})
            result = await self.result(client, job(DESCRIPTION))
            self.assertEqual(client.structured.await_count, 3)
            self.assertFalse(result["raw_result"]["repair_steps"])
