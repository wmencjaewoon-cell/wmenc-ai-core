"""Integration regressions. All model calls are simulated and never contact a provider."""
import json
import unittest

from app.as_analysis.analysis_job import AnalysisJobs
from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.procedures import add_step_notes, request_procedure, select_procedure
from app.as_analysis.report import process_diagnosis
from app.as_analysis.reviewed_guides import ReviewedGuides
from app.as_analysis.text import complete_repair
from app.schemas import ImageSearchMetadata, SearchMetadata
from app.system_context import SystemContext
from repair_fixtures import review_verdict
from test_as_portable import context
from test_as_shared_flow import model
from test_market_report_flow import intent, job
from test_open_work_scope import fixture


class ConsistencyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guides = ReviewedGuides.load(None)
        self.clock = SystemContext.capture("Asia/Seoul")

    async def test_plain_commands_share_published_steps(self):
        for subject in ("샤워기 호스", "방문 손잡이"):
            for suffix in ("알려줘", "사진이랑 같이 알려줘.", "이미지와 함께 알려 주세요"):
                text = f"{subject} 교체 방법 {suffix}"
                client = model()
                web = select_procedure(context(text, client), self.guides, "mock")
                add_step_notes(web.report, web.guide)
                worker = AnalysisJobs(AnalysisPipeline(client, self.guides), None, None, None, 1)
                data = await worker._result(job(text))
                client.structured.assert_not_awaited()
                self.assertEqual(data["presentation"]["manual_status"], "reviewed_guide")
                self.assertEqual(data["raw_result"]["repair_steps"], web.report["repair_steps"])

    async def test_inaccessible_catalogue_is_not_selected(self):
        for phrase in ("손이 안 닿아요", "외부에서만 접근할 수 있어요", "사다리가 필요해요"):
            text = "샤워기 호스 교체 방법 알려줘. " + phrase
            client = model(intent("샤워기 호스"))
            self.assertIsNone(select_procedure(context(text, client), self.guides, "mock"))
            self.assertIsNone(await request_procedure(text, text, self.guides, client, self.clock))
            client.structured.assert_not_awaited()

    async def test_not_a_plain_command(self):
        for text in ("샤워기 호스 교체 방법 알려줘. 물이 새요", "샤워기 호스 교체 방법 말고 수리만 알려줘",
                     "방화문 방문 손잡이 교체 방법 알려줘", "교체형 전구 교체 방법 알려줘",
                     "샤워기 호스와 방문 손잡이 교체 방법 알려줘", "주문한 샤워기 호스 교체 방법 알려줘"):
            client = model(dict(intent("샤워기 호스"), standalone=False))
            self.assertIsNone(await request_procedure(text, text, self.guides, client, self.clock), text)

    async def test_other_object_cannot_supply_access(self):
        text, raw, first, _ = fixture()
        text += " 옆의 천막은 손이 닿아요."
        for row in (first, raw):
            row["decision"].update(subject_quote="천막", access="observed", access_quote="천막은 손이 닿아요")
        client = model(raw, {})
        result = await complete_repair(client, context(text, client), SearchMetadata(), ImageSearchMetadata(), "", {})
        self.assertFalse(result.result.repair_steps)
        self.assertIn("scope_subject_missing", result.result.validation_failure_codes)
        self.assertNotEqual(process_diagnosis(json.dumps(first), text, False)["report"]["recommended_action"],
                            "self_repair")

    async def test_surface_rules_include_secondary_fields(self):
        for field in ("precautions", "completion_check"):
            text, raw, _, _ = fixture()
            raw["guide"]["steps"][1][field] = "덮개를 열고 나사를 풀어 주세요."
            client = model(raw)
            out = await complete_repair(client, context(text, client), SearchMetadata(), ImageSearchMetadata(), "", {})
            self.assertIn("scope_disassembly", out.result.validation_failure_codes)
            self.assertFalse(out.result.repair_steps)
            self.assertEqual(client.structured.await_count, 1)

    async def test_review_requires_access_for_serviceable_components(self):
        text, raw, first, manual = fixture()
        text += " 실내에서 손이 닿는 외부 부속입니다."
        for row in (raw, first):
            row["decision"].update(boundary="user_serviceable", access="observed", access_quote="손이 닿는 외부 부속")
        for flag in (None, False, "true", True):
            verdict = review_verdict()
            if flag is not None:
                verdict["access_supported"] = flag
            client = model(raw, verdict)
            out = await complete_repair(client, context(text, client), SearchMetadata(), ImageSearchMetadata(), "", {})
            self.assertEqual(bool(out.result.repair_steps), flag is True, flag)
            self.assertIn("access_supported", client.structured.await_args.kwargs["output_format"]["required"])
            result = await AnalysisPipeline(model(first, manual, verdict)).for_market(text)
            self.assertEqual(bool(result["repair_steps"]), flag is True, flag)
