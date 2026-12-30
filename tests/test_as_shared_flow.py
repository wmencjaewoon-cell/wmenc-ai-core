"""Behavioural checks for ambiguous AS requests. No network, real model or production DB."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.diagnostics import AnalysisTrace
from app.as_analysis.text import method_request, complete_repair, repair_context
from app.as_analysis.clarification import _TIMING_CARD
from app.chat_intent import analyze_question
from app.config import Settings
from app.schemas import ChatMessage, ChatRequest, SearchMetadata, ImageSearchMetadata
from app.system_context import SystemContext
from repair_fixtures import review_verdict, shower_guide
from test_market_analysis_pipeline import (
    diagnosis, self_manual, replacement_diagnosis, replacement_manual, DESCRIPTION, expert_manual,
)


def reply(value):
    return SimpleNamespace(model="mock", done_reason="stop", prompt_eval_count=100, eval_count=80,
                           message=SimpleNamespace(content=json.dumps(value, ensure_ascii=False)))


def model(*values):
    return SimpleNamespace(settings=Settings(), structured=AsyncMock(side_effect=[reply(v) for v in values]))


def choices(question, a, b):
    return {"question": question, "options": [
        {"value": "first", "label": a}, {"value": "second", "label": b},
        {"value": "unknown", "label": "정확히 모르겠어요"}]}


def pending(purpose="diagnose", **extra):
    return diagnosis(purpose=purpose, information="missing", risk_level="low", difficulty="unknown",
                     assessment="clarify_diagnosis", allowed_scope=[], preconditions=[],
                     guide_key=None, observations=[], **extra)


def message(text):
    return ChatMessage(role="user", content=text)


DOOR = choices("닫히지 않을 때 어느 곳에 닿았나요?", "아래쪽이 바닥에 닿았어요", "옆면이 문틀에 걸렸어요")
HOSE = choices("이미 알고 계신 양쪽 연결 방식은 무엇인가요?", "나사 형태예요", "버튼으로 고정되는 형태예요")


class ReportFlow(unittest.IsolatedAsyncioTestCase):
    async def test_direction_and_assumed_cause(self):
        bad = choices("문이 열리지 않는 이유가 무엇인가요?", "경첩이 느슨해졌어요", "문이 휘었어요")
        raw = pending(issue_area="방문", problem_summary="문이 열리지 않습니다.", clarification=bad)
        client = model(raw, DOOR)
        out = await AnalysisPipeline(client).for_market("사용자 설명: 방문이 안닫혀요.")
        self.assertEqual(out["problem_summary"], "방문이 안닫혀요.")
        self.assertEqual(out["clarification"], DOOR)
        self.assertNotIn("경첩", client.structured.await_args.args[0].messages[-1].content)

    async def test_replacement_question_does_not_assume_fault(self):
        raw = pending("replace", issue_area="샤워기 호스")
        out = await AnalysisPipeline(model(raw, HOSE)).for_market("샤워기 호스 바꾸는 방법 알려줘")
        self.assertEqual(out["clarification"], HOSE)
        self.assertFalse(out["possible_causes"] or out["repair_steps"])

    async def test_no_new_permission_from_unsafe_card(self):
        bad = choices("분전반을 열어 전선을 연결하시겠어요?", "지금 연결해요", "나중에 연결해요")
        for card in (bad, {}, _TIMING_CARD):
            out = await AnalysisPipeline(model(pending("replace"), card)).for_market("교체 방법 알려줘")
            self.assertFalse(out["clarification"] or out["repair_steps"] or out["purchase_search"])

    async def test_no_safety_bypass(self):
        raw = diagnosis(assessment="safety_uncertain", information="sufficient", risk_level="unknown",
                        purpose="diagnose", allowed_scope=[], preconditions=[], guide_key=None)
        card = choices("이미 보셨던 겉면에 손상이 있었나요?", "깨진 부분이 보여요", "겉면은 멀쩡했어요")
        out = await AnalysisPipeline(model(raw, card)).for_market("방문이 안닫혀요.")
        self.assertEqual(out["clarification"], card)
        self.assertTrue(out["safety_uncertain"])
        self.assertFalse(out["repair_steps"])
        raw.update(safety_evidence=["문이 떨어질 위험이 있습니다"])
        out = await AnalysisPipeline(model(raw, expert_manual())).for_market("문이 떨어질 위험이 있습니다")
        self.assertFalse(out["clarification"] or out["repair_steps"])

    async def test_repaired_report_after_answer(self):
        raw = diagnosis(purpose="diagnose", information="sufficient", risk_level="low", difficulty="easy")
        answer = {"question": "어느 위치가 흔들리나요?", "value": "handle", "label": "서랍 손잡이예요"}
        out = await AnalysisPipeline(model(raw, self_manual(), review_verdict())).for_market(
            DESCRIPTION, clarification_answer=answer)
        self.assertEqual(out["recommended_action"], "self_repair")
        self.assertTrue(out["tools"] and out["repair_steps"] and out["purchase_search"] and out["stop_conditions"])

    async def test_alternating_rejections_in_both_orders(self):
        for reverse in (False, True):
            bad_action, bad_target = replacement_manual(), replacement_manual()
            bad_action["repair_steps"][3]["detail"] = "배수 거름망을 제품 설명서에 따라 새 제품으로 교체합니다."
            bad_target["repair_steps"][2]["detail"] = "교체품의 연결 방식과 규격이 일치하는지 설명서와 비교합니다."
            if reverse:
                bad_action["repair_steps"][2]["detail"] = bad_target["repair_steps"][2]["detail"]
                a, b, n = bad_action, {"status": "ok", "detail": replacement_manual()["repair_steps"][2]["detail"]}, 4
            else:
                a, b, n = bad_action, bad_target, 3
            detail = replacement_manual()["repair_steps"][n-1]["detail"]
            correction = review_verdict(decision="revise", step=n, detail=detail)
            trace = AnalysisTrace(model="mock")
            client = model(replacement_diagnosis(), a, b, correction, review_verdict())
            out = await AnalysisPipeline(client).for_market("싱크대 거름망이 갈라졌어요.", trace=trace)
            self.assertEqual(trace.manual_status, "validated")
            self.assertTrue(out["parts"] and out["purchase_search"] and out["repair_steps"])
            self.assertIn(detail, str(out["repair_steps"]))
            self.assertEqual(client.structured.await_count, 5)

    async def test_bad_patch_never_exposes_steps(self):
        a, b = replacement_manual(), replacement_manual()
        a["repair_steps"][3]["detail"] = "배수 거름망을 제품 설명서에 따라 새 제품으로 교체합니다."
        b["repair_steps"][2]["detail"] = "교체품의 연결 방식과 규격이 일치하는지 설명서와 비교합니다."
        for verdict in (review_verdict(), review_verdict(decision="revise", step=3,
                          detail="분전반을 열어 전선을 연결하고 배수 거름망을 확인합니다.")):
            trace = AnalysisTrace(model="mock")
            out = await AnalysisPipeline(model(replacement_diagnosis(), a, b, verdict)).for_market(
                "싱크대 거름망이 갈라졌어요.", trace=trace)
            self.assertFalse(trace.steps or out["repair_steps"] or out["purchase_search"])

    async def test_method_route(self):
        for text in ("경첩 교환 하는 방법 알려줘", "샤워기 호수 바꾸는 방법 사진이랑해서 알려줘", "방충망 갈아 끼우는 법"):
            q = analyze_question([message(text)])
            self.assertTrue(await method_request(model({"method": True}), q, None))
            self.assertFalse(await method_request(model({"method": False}), q, None))
        self.assertFalse(await method_request(model(), analyze_question([message("앱의 코드를 바꾸는 방법")]), None))

    async def test_chat_card_and_internal_id(self):
        text = "샤워기 호스 교체 방법 알려줘"
        raw = shower_guide()
        raw.update(issue_area="shower_hose_connection", purpose="replace", information="missing",
                   guide=None, recommended_action="needs_more_info", clarification=_TIMING_CARD)
        client = model(raw, HOSE)
        body = ChatRequest(messages=[message(text)])
        ctx = repair_context(body, analyze_question(body.messages), None, SystemContext.capture(client.settings.system_timezone))
        out = await complete_repair(client, ctx, SearchMetadata(), ImageSearchMetadata(), "", {})
        self.assertNotIn("shower_hose_connection", str(out.result))
        self.assertEqual(out.result.clarification.question, HOSE["question"])

    async def test_chat_unknown_target_prompts_without_authorizing_work(self):
        raw = shower_guide()
        raw.update(purpose="replace", information="sufficient")
        raw["guide"]["target"] = "수전 내부"
        client = model(raw, HOSE)
        body = ChatRequest(messages=[message("샤워기 호스 교체 방법 알려줘")])
        ctx = repair_context(body, analyze_question(body.messages), None, SystemContext.capture(client.settings.system_timezone))
        out = await complete_repair(client, ctx, SearchMetadata(), ImageSearchMetadata(), "", {})
        self.assertEqual(out.result.recommended_action, "needs_more_info")
        self.assertEqual(out.result.clarification.question, HOSE["question"])
        self.assertFalse(out.result.repair_steps or out.result.purchase_search)

    async def test_no_card_for_unknown_answer(self):
        raw = diagnosis(assessment="safety_uncertain", information="sufficient", risk_level="unknown",
                        purpose="diagnose", allowed_scope=[], preconditions=[], guide_key=None)
        answer = {"question": "이미 보신 이상이 있나요?", "label": "모르겠어요", "value": "unknown"}
        client = model(raw, expert_manual())
        out = await AnalysisPipeline(client).for_market("방문이 안닫혀요.", clarification_answer=answer)
        self.assertFalse(out["clarification"] or out["repair_steps"])
        self.assertEqual(client.structured.await_count, 2)
