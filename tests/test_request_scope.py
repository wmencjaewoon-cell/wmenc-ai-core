"""Repeated model drift must not change a repair request or grant a safety clearance."""
import json
import unittest

from app.as_analysis.analysis_job import AnalysisJobs
from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.report import process_diagnosis
from app.as_analysis.request_scope import question_issue, requested_goal
from app.as_analysis.text import complete_repair
from app.schemas import ImageSearchMetadata, SearchMetadata
from repair_fixtures import review_verdict
from test_as_portable import context
from test_as_shared_flow import choices, model
from test_market_report_flow import job
from test_observation_recovery import rejected, uncertain
from test_open_work_scope import fixture


def refocus(question, first, second):
    return dict(choices(question, first, second), question_check={"status":"new", "paths":["check_scope", "stop"]})


def replacement():
    return refocus("사용자가 직접 교체할 수 있다는 표시가 있나요?",
                   "사용자가 직접 교체할 수 있다고 표시돼 있어요", "전문가만 교체하도록 표시돼 있어요")


def possession():
    return refocus("덮개를 열 작은 드라이버가 있나요?", "드라이버를 가지고 있어요", "공구가 없어요")


class RequestedWork(unittest.IsolatedAsyncioTestCase):
    def test_requested_goal_and_observations_are_distinct(self):
        self.assertEqual(requested_goal("사용자 설명: 작은 구멍을 보수하고 싶어요.\n이전 선택: 직접 교체할 수 있어요"),
                         "local_repair")
        self.assertEqual(requested_goal("무엇을 교체해야 하나요?"), "replacement")
        self.assertEqual(requested_goal("보수할까요, 교체할까요?"), "open")
        self.assertIsNone(question_issue("구멍 보수", "안전한 곳에서 보셨을 때 추락 위험이 있었나요?"))

    async def test_service_fallback_follows_original_goal(self):
        for subject in ("방충망", "모기장", "텐트 망사"):
            with self.subTest(subject=subject):
                text, _, first, manual = fixture(subject)
                client = model(uncertain(subject, "replace"), rejected(), first, manual, review_verdict())
                worker = AnalysisJobs(AnalysisPipeline(client), None, None, None, 1)
                result = await worker._result(job(text))
                card = result["raw_result"]["clarification"]
                self.assertIn("손이 닿", card["question"])
                self.assertNotIn("교체", card["question"])
                selected = dict(question=card["question"], **card["options"][0])
                final = await worker._result(job(text, clarification_answer=selected))
                self.assertEqual(final["presentation"]["manual_status"], "validated")
                self.assertTrue(final["raw_result"]["repair_steps"])

    async def test_irrelevant_focus_is_replaced_not_approved(self):
        text, _, _, _ = fixture()
        for card in (replacement(), possession(), refocus("어떤 재질인가요?", "금속이에요", "섬유예요")):
            with self.subTest(question=card["question"]):
                with self.assertLogs("app.as_analysis", level="INFO") as logs:
                    out = await AnalysisPipeline(model(uncertain("방충망","replace"), card)).for_market(text)
                self.assertEqual(out["recommended_action"], "needs_more_info")
                self.assertIn("손이 닿", out["clarification"]["question"])
                self.assertFalse(out["repair_steps"] or out["purchase_search"])
                self.assertIn("safety_review", str(logs.output))
                self.assertNotIn(text, str(logs.output))

    async def test_third_turn_after_material_and_mount_does_not_ask_about_replacement(self):
        text, _, _, _ = fixture()
        client = model(uncertain("방충망","replace"), rejected())
        worker = AnalysisJobs(AnalysisPipeline(client), None, None, None, 1)
        history = [dict(question="어떤 재질인가요?", value="metal", label="알루미늄 메시")]
        answer = dict(question="주변은 어떤 상태였나요?", value="fixed", label="창문 프레임에 단단히 고정되어 있습니다.")
        out = await worker._result(job(text, clarification_history=history, clarification_answer=answer))
        self.assertIn("손이 닿", out["raw_result"]["clarification"]["question"])
        self.assertIn("국소 보수", client.structured.await_args_list[0].args[0].messages[0].content)

    async def test_original_card_and_followup_do_not_ask_for_tool_ownership(self):
        text = "화장실 변기 커버 교체하는 방법 알려줘."
        raw = uncertain("변기 커버", "replace")
        raw["clarification"] = choices("작은 드라이버가 있나요?", "드라이버가 있어요", "없어요")
        out = await AnalysisPipeline(model(raw, possession())).for_market(text)
        self.assertIn("교체", out["clarification"]["question"])
        self.assertNotIn("드라이버", out["clarification"]["question"])
        self.assertFalse(out["repair_steps"])

    async def test_chat_ignores_replacement_question(self):
        text, raw, _, _ = fixture()
        raw.update(purpose="replace", recommended_action="needs_more_info", information="missing",
                   risk_level="unknown", guide=None, decision=uncertain("방충망")["decision"])
        client = model(raw, replacement())
        out = await complete_repair(client, context(text,client), SearchMetadata(), ImageSearchMetadata(), "", {})
        self.assertIn("손이 닿", out.result.clarification.question)
        self.assertFalse(out.result.repair_steps)

    async def test_model_safety_veto_is_final(self):
        text, _, _, _ = fixture()
        raw = uncertain("방충망", "replace")
        answer = dict(question="작업할 곳에 손이 닿나요?", label="실내 바닥에 서서 손이 닿아요", value="yes")
        report = process_diagnosis(json.dumps(raw), text, False, final_answer=True, clarification_answer=answer)["report"]
        self.assertEqual(report["recommended_action"], "expert_required")
        self.assertFalse(report["repair_steps"])

    async def test_height_and_danger_still_block(self):
        client = model()
        request = fixture()[0] + " 사다리가 필요해요."
        out = await AnalysisPipeline(client).for_market(request)
        self.assertFalse(out["repair_steps"] or out["clarification"])
        self.assertEqual(out["risk_level"], "high")
        client.structured.assert_not_awaited()

    def test_tool_possession_is_not_evidence_of_access(self):
        from app.as_analysis.decision import Decision
        from app.as_analysis.work_scope import assess_work
        text = "화장실 변기 커버 교체하는 방법 알려줘."
        answer = "나사 덮개 열기용 작은 드라이버나 핀이 있습니다."
        d = Decision(**dict(uncertain("변기 커버")["decision"], access="observed", access_quote=answer,
                            boundary="user_serviceable"))
        check = assess_work(text+"\n"+answer, [dict(target="변기 커버", operation="replace")],
                            risk="low", information="sufficient", hazards=False, decision=d, request=text)
        self.assertEqual(check.code, "scope_evidence_missing")

    def test_original_repair_does_not_authorize_new_replacement(self):
        from app.as_analysis.decision import Decision
        from app.as_analysis.work_scope import assess_work
        text, _, _, _ = fixture()
        answer = "사용자가 직접 교체할 수 있다고 표시돼 있어요"
        d = Decision(**dict(uncertain("방충망")["decision"], access="observed", access_quote=answer,
                            boundary="user_serviceable"))
        check = assess_work(text+"\n"+answer, [dict(target="방충망",operation="replace")], risk="low",
                            information="sufficient", hazards=False, decision=d, request=text)
        self.assertNotEqual(check.route, "candidate")
