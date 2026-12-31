"""Both real validation pipelines. Replace only model/network responses."""
import copy
import unittest
from dataclasses import replace

from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.analysis_job import AnalysisJobs
from app.as_analysis.clarification import Observations
from app.as_analysis.decision import Decision
from app.as_analysis.recovery import observation_card
from app.as_analysis.text import complete_repair, repair_context
from app.chat_intent import analyze_question
from app.repair_followup import read_selection
from app.repair_schema import ClarificationSelection
from app.schemas import ChatRequest, ImageSearchMetadata, SearchMetadata
from app.system_context import SystemContext
from repair_fixtures import review_verdict
from test_as_portable import context
from test_as_shared_flow import choices, model, message, pending
from test_market_analysis_pipeline import diagnosis, self_manual
from test_market_report_flow import job
from test_open_work_scope import fixture
from test_report_resources import decision


def rejected():
    return dict(choices("문제는 어느 쪽에 있나요?", "한쪽이에요", "양쪽이에요"),
                question_check={"status": "same_action", "paths": []})


def uncertain(noun, purpose="diagnose"):
    return diagnosis(issue_area=noun, assessment="safety_uncertain", risk_level="unknown",
                     information="missing", purpose=purpose, guide_key=None, allowed_scope=[],
                     preconditions=[], observations=[], decision=dict(decision(noun), access="unknown",
                                                                  boundary="unknown", access_quote=""))


async def chat(client, ctx):
    return (await complete_repair(client, ctx, SearchMetadata(), ImageSearchMetadata(), "", {})).result


class ObservationRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_market_safety_question_then_checked_final_report(self):
        for noun in ("방충망", "텐트 망사", "모기장"):
            with self.subTest(noun=noun):
                text, _, first, manual = fixture(noun)
                client = model(uncertain(noun), rejected(), first, manual, review_verdict())
                worker = AnalysisJobs(AnalysisPipeline(client), None, None, None, 1)
                request = job(text)
                out = (await worker._result(request))["raw_result"]
                self.assertEqual(out["recommended_action"], "needs_more_info")
                self.assertTrue(out["safety_uncertain"])
                self.assertFalse(out["repair_steps"] or out["purchase_search"])
                question = out["clarification"]
                self.assertIn("닿", question["question"])
                answer = dict(question=question["question"], **question["options"][0])
                final = await worker._result(job(text, clarification_answer=answer))
                self.assertEqual(final["presentation"]["manual_status"], "validated")
                report = final["raw_result"]
                self.assertEqual(report["recommended_action"], "self_repair")
                self.assertTrue(report["tools"] and report["parts"] and report["stop_conditions"])
                self.assertTrue(report["repair_steps"])
                self.assertIn(answer["label"], client.structured.await_args_list[2].args[0].messages[0].content)

    async def test_low_risk_veto_does_not_silently_drop_session(self):
        for noun, text in [("벽지 이음새", "벽지 이음새가 벌어졌어요."),
                           ("서랍 손잡이", "서랍 손잡이가 흔들리고 안쪽 나사가 풀려 있어요.")]:
            raw = pending(issue_area=noun, clarification=choices("관찰한 위치가 어디인가요?", "한쪽이에요", "양쪽이에요"),
                          decision=decision(noun, status="new", paths=["observe", "stop"]))
            with self.assertLogs("app.as_analysis", level="INFO") as logs:
                out = await AnalysisPipeline(model(raw, rejected())).for_market(text)
            self.assertEqual(out["recommended_action"], "needs_more_info", out)
            self.assertNotEqual(out["clarification"]["question"], raw["clarification"]["question"])
            self.assertFalse(out["repair_steps"])
            self.assertIn("status=same_action", str(logs.output))
            self.assertNotIn(text, str(logs.output))

    async def test_serviceability_not_assumed_from_method_request(self):
        raw = uncertain("변기 커버", "replace")
        out = await AnalysisPipeline(model(raw, rejected())).for_market("화장실 변기 커버 교체하는 방법 알려줘.")
        self.assertEqual(out["recommended_action"], "needs_more_info")
        self.assertIn("교체", out["clarification"]["question"])
        self.assertFalse(out["repair_steps"])

    async def test_subject_drift_requires_fresh_guide_and_review(self):
        for noun in ("방충망", "텐트 망사"):
            text, raw, first, manual = fixture(noun)
            drift = copy.deepcopy(raw)
            drift["guide"]["target"] = noun + " 손상 부위"
            initial = copy.deepcopy(first)
            initial["allowed_scope"][0]["target"] = noun + " 손상 부위"
            for ok in (True, False):
                verdict = review_verdict(safe=ok, decision="accept" if ok else "reject")
                client = model(drift, raw, verdict)
                out = await chat(client, context(text, client))
                self.assertEqual(bool(out.repair_steps), ok, out.validation_failure_codes)
                self.assertEqual(client.structured.await_count, 3)
                client = model(initial, first, manual, verdict)
                out = await AnalysisPipeline(client).for_market(text)
                self.assertEqual(bool(out["repair_steps"]), ok, out)
                self.assertEqual(client.structured.await_count, 4)
                self.assertFalse(out["purchase_search"] and not ok)

    async def test_web_new_observation_and_signed_reply(self):
        text, raw, _, _ = fixture()
        draft = dict(raw, recommended_action="needs_more_info", information="missing", guide=None,
                     clarification=None, decision=uncertain("방충망")["decision"])
        client = model(draft, rejected(), raw, review_verdict())
        ctx = context(text, client)
        card = (await chat(client, ctx)).clarification
        self.assertIsNotNone(card)
        for idx in (1, 0):
            selected = read_selection(ClarificationSelection(question_id=card.id, option_id=card.options[idx].id),
                                      ctx.conversation_turns)
            body = ChatRequest(messages=[message(text), message(selected.label)])
            q = replace(analyze_question(body.messages), intent="repair")
            next_ctx = repair_context(body, q, selected, SystemContext.capture("Asia/Seoul"))
            result = await chat(client, next_ctx)
            self.assertEqual(bool(result.repair_steps), idx == 0, result.validation_failure_codes)

    def test_no_repeated_or_risky_observation(self):
        d = Decision(**uncertain("천막")["decision"])
        facts = Observations("천막이 찢어졌어요.")
        q = observation_card(d, "diagnose", facts, (), safety=True)
        self.assertIsNotNone(q)
        for suffix in (" 사다리를 써요", " 손이 안 닿아요", " 고압 배관이 있어요", " 실내에서 손이 닿아요"):
            self.assertIsNone(observation_card(d, "diagnose", Observations(facts.text + suffix), (), safety=True))
        self.assertIsNone(observation_card(d, "diagnose", facts, (q["question"], q["options"][0]["label"]), safety=True))

    async def test_later_reviewer_does_not_inherit_earlier_no_question(self):
        text, raw, first, manual = fixture()
        question = choices("이미 보셨을 때 구멍 주변도 찢어졌나요?", "주변도 찢어졌어요", "주변은 멀쩡했어요")
        ask = review_verdict(sufficient=False, decision="ask", clarification=question)
        pipeline = AnalysisPipeline(model(first, manual, ask))
        report = await pipeline.for_market(text)
        self.assertEqual(report["clarification"], question)
        self.assertFalse(report["repair_steps"] or report["purchase_search"])
        client = model(raw, ask)
        result = await chat(client, context(text, client))
        self.assertEqual(result.clarification.question, question["question"])
        self.assertFalse(result.repair_steps or result.purchase_search)

    async def test_repair_after_fastener_observation(self):
        text = "서랍 손잡이가 흔들리고 안쪽 나사가 풀려 있어요."
        answer = {"question": "이미 본 앞판 상태는 어땠나요?", "label": "앞판 손상 없이 나사가 보여요", "value": "visible"}
        raw = diagnosis(risk_level="low", purpose="diagnose", information="sufficient", difficulty="easy",
                        decision=dict(decision("서랍 손잡이"), boundary="user_serviceable",
                                      access_quote="안쪽 나사가 풀려 있어요"))
        for ok in (False, True):
            client = model(raw, self_manual(), dict(review_verdict(), access_supported=ok))
            report = await AnalysisPipeline(client).for_market(text, clarification_answer=answer)
            self.assertEqual(bool(report["repair_steps"]), ok)
            if ok:
                self.assertTrue(report["tools"] and report["stop_conditions"] and report["purchase_search"])

    async def test_redraft_cannot_expand_operation(self):
        text, raw, first, manual = fixture()
        drift = copy.deepcopy(raw)
        drift["guide"]["target"] += " 손상 부위"
        raw["guide"]["operation"] = "adjust"
        client = model(drift, raw, rejected())
        out = await chat(client, context(text, client))
        self.assertFalse(out.repair_steps or out.purchase_search)
        self.assertIn("scope_subject_missing", out.validation_failure_codes)

    async def test_worker_negative_answer_never_publishes_diy(self):
        from app.as_analysis.report import process_diagnosis
        import json
        text, _, first, _ = fixture()
        d = Decision(**uncertain("방충망")["decision"])
        card = observation_card(d, "diagnose", Observations(text), (), safety=True)
        for index in (1, 2):
            answer = dict(question=card["question"], **card["options"][index])
            report = process_diagnosis(json.dumps(first), text, False, clarification_answer=answer)["report"]
            self.assertNotEqual(report["recommended_action"], "self_repair")
            self.assertFalse(report["repair_steps"])

    async def test_offline_cli_runs_turns_and_reaches_checked_report(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from scripts.check_as_recovery import run_case
        from app.as_analysis.reviewed_guides import ReviewedGuides
        text, _, first, manual = fixture()
        client = model(uncertain("방충망"), rejected(), first, manual, review_verdict())
        with redirect_stdout(StringIO()):
            result = await run_case(client, ReviewedGuides(), text, choose=lambda _: "1")
        self.assertEqual(result, "self_repair")
