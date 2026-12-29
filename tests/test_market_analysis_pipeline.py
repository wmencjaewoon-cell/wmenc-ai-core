"""Regression scenarios from wmenc-as-ai 79f91d9 using the Core Ollama client."""

import json
import unittest
from unittest.mock import Mock, patch

import httpx

from repair_fixtures import review_fixture, review_verdict

from app.as_analysis.analysis_pipeline import AnalysisGenerationError, AnalysisPipeline
from app.as_analysis.diagnostics import AnalysisTrace
from app.as_analysis.market import MarketAnalysisRequest
from app.as_analysis.prompts import build_diagnosis_prompt
from app.as_analysis.repair_validation import contains_unsafe_work
from app.as_analysis.report import process_diagnosis
from app.as_analysis.rules import observed_safety
from app.config import Settings
from app.ollama import OllamaClient
from app.repair_safety import valid_supply_sequence


REPORT_FIELDS = {
    "issue_area", "problem_summary", "observations", "possible_causes", "hazards", "safety_uncertain",
    "risk_level", "recommended_action", "repairability", "reason", "follow_up_questions", "clarification",
    "limitations", "tools", "parts", "repair_steps", "stop_conditions", "safe_checks",
    "professional_checks", "likely_parts", "professional_tools", "repair_overview",
    "purchase_search", "service_search", "guide_key",
}
DESCRIPTION = "서랍 앞 손잡이를 당기면 흔들리고 안쪽 나사가 풀려 있어요."
QUESTION = {
    "question": "서랍을 열어 보았을 때 안쪽에 손잡이 고정 나사가 보이나요?",
    "options": [{"value": "visible", "label": "네"}, {"value": "not_visible", "label": "아니오"}],
}
ANSWER = {"question": QUESTION["question"], **QUESTION["options"][0]}
LIGHT_DESCRIPTION = "선택한 수리 분야: 간단 AS\n사용자 설명: 주방 전등이 안 켜져요."
LIGHT_SCOPE_QUESTION = {
    "question": "이미 확인한 범위에서 어디까지 작동하지 않나요?",
    "options": [
        {"value": "single_light_failure", "label": "해당 전등만 안 켜져요."},
        {"value": "multiple_power_failure", "label": "다른 전등이나 콘센트에 꽂아 쓰던 기기도 함께 작동하지 않아요."},
        {"value": "unknown", "label": "다른 곳은 잘 모르겠어요."},
    ],
}


def diagnosis(**fields):
    return {
        "issue_area": "서랍 손잡이",
        "problem_summary": "서랍 손잡이가 당길 때 흔들립니다.",
        "observations": ["서랍 안쪽의 나사 머리가 보입니다."],
        "possible_causes": ["고정 나사가 풀리면 손잡이가 서랍 앞판에서 흔들릴 수 있습니다."],
        "hazards": [],
        "assessment": "self_repair",
        "safety_basis": "가벼운 서랍의 노출된 고정 나사를 직접 볼 수 있습니다.",
        "safety_evidence": [],
        "allowed_scope": [{"target": "서랍 손잡이", "operation": "adjust"}],
        "preconditions": ["서랍 안쪽에 손잡이 고정 나사가 보이고 앞판이 갈라지지 않았는지 확인하세요."],
        "reason": "고정 나사가 느슨하다면 가벼운 서랍의 손잡이를 다시 조일 수 있습니다.",
        "clarification": None,
        "limitations": ["고정 나사의 손상 여부는 현장에서 확인해야 합니다."],
        "guide_key": "cabinet_knob",
        **fields,
    }


def self_manual(**fields):
    return {
        "status": "ok",
        "service_search": ["가구 손잡이 수리"],
        "limitations": [],
        "tools": ["십자드라이버"],
        "parts": [],
        "repair_steps": [
            {"phase": "prepare", "target": None, "title": "서랍 비우기",
             "detail": "서랍을 비운 뒤 안정적으로 열어 손잡이 안쪽 나사 머리가 잘 보이게 합니다."},
            {"phase": "repair", "target": "서랍 손잡이", "title": "고정 나사 조이기",
             "detail": "서랍 손잡이를 바깥쪽에서 한 손으로 잡고 서랍 안쪽 나사 홈에 맞는 십자드라이버를 수직으로 대어 가볍게 조입니다."},
            {"phase": "verify", "target": None, "title": "흔들림 확인",
             "detail": "손잡이를 가볍게 잡아당겨 유격이 없는지 확인한 뒤 서랍을 천천히 닫았다 열어 봅니다."},
        ],
        "stop_conditions": ["나사가 헛돌거나 앞판이 갈라지면 조임을 중단하고 가구 수리 업체에 문의하세요."],
        "purchase_search": [{"item": "십자드라이버", "store_types": ["철물점", "다이소"]}],
        **fields,
    }


def complex_manual(**fields):
    return {
        "status": "ok",
        "service_search": ["서랍 레일 수리"],
        "limitations": ["레일 길이와 고정 구멍 위치는 제품에서 확인해야 합니다."],
        "safe_checks": ["서랍이 어느 쪽에서 기울어 보이는지 외부에서 살펴보고 위치를 기록합니다."],
        "professional_checks": [
            "수평계로 양쪽 레일의 높이 차와 평행 여부를 확인합니다.",
            "서랍과 가구 고정부의 균열이나 나사 구멍 손상 여부를 확인합니다.",
        ],
        "likely_parts": ["서랍 레일"],
        "professional_tools": ["수평계"],
        "repair_overview": [
            "전문가가 간섭이 생기는 위치와 레일의 고정 상태를 점검합니다.",
            "고정부가 건전하면 위치를 조정하고 레일이 휘었으면 호환 레일로 교체합니다.",
            "서랍을 원상 복구하고 여닫을 때 간섭이나 기울어짐이 없는지 확인합니다.",
        ],
        "purchase_search": [{"item": "서랍 레일", "store_types": ["가구 부속 전문점"]}],
        **fields,
    }


def expert_manual(**fields):
    return {
        "status": "ok",
        "service_search": ["전기 안전 점검"],
        "limitations": [],
        "professional_checks": ["전문가가 전원 연결부와 절연 상태 및 과열 흔적을 확인합니다."],
        "likely_parts": [],
        **fields,
    }


def light_repair_diagnosis():
    return diagnosis(
        issue_area="주방 조명",
        problem_summary="주방 전등 한 곳에 불이 들어오지 않습니다.",
        observations=[],
        possible_causes=["사용자 교체형 전구의 체결이 느슨하면 점등이 되지 않을 수 있습니다."],
        safety_basis="사용자 교체형 전구의 외부 장착 상태만 확인하는 범위입니다.",
        allowed_scope=[{"target": "전구", "operation": "restore"}],
        preconditions=["조명이 꺼져 있고 전구가 충분히 식은 상태이며, 손이 안전하게 닿는지 확인하세요."],
        reason="전구가 느슨하다면 기존 전구를 다시 장착하면 접촉 상태가 개선될 수 있습니다.",
        limitations=["전구의 실제 손상이나 등기구 내부 상태는 확인하지 못했습니다."],
        guide_key=None,
    )


def light_repair_manual(detail):
    return self_manual(
        service_search=["인테리어 업체", "조명 수리", "철물점"],
        tools=[],
        purchase_search=[],
        repair_steps=[
            {"phase": "prepare", "target": None, "title": "작업 준비",
             "detail": "조명 스위치를 끄고 전구가 충분히 식은 뒤 안전한 높이에서 외부 상태를 확인합니다."},
            {"phase": "repair", "target": "전구", "title": "전구 재장착", "detail": detail},
            {"phase": "verify", "target": None, "title": "점등 확인",
             "detail": "작업을 마친 뒤 스위치로 불을 켜서 안정적으로 점등하는지 확인합니다."},
        ],
        stop_conditions=["전구가 깨졌거나 소켓이 흔들리면 작업을 중단하고 전문가에게 점검을 요청하세요."],
    )


def replacement_diagnosis():
    return diagnosis(
        issue_area="싱크대 배수 거름망",
        problem_summary="싱크대 배수 거름망이 갈라져 이물질을 거르지 못합니다.",
        possible_causes=["거름망 바닥의 균열 사이로 이물질이 빠져나가는 것으로 보입니다."],
        assessment="self_replace",
        safety_basis="배수관과 분리된 상부의 손잡이 달린 거름망만 교체할 수 있습니다.",
        allowed_scope=[{"target": "배수 거름망", "operation": "replace"}],
        preconditions=["배수 거름망을 손잡이로 들어올릴 수 있고 배수구 본체에 고정되지 않았는지 확인하세요."],
        reason="손으로 빼는 거름망이 확인되면 같은 형태의 제품으로 교체할 수 있습니다.",
        limitations=["현재 거름망의 크기와 걸림턱 규격은 확인하지 못했습니다."],
        guide_key=None,
    )


def replacement_manual(**fields):
    return self_manual(
        **{
            "service_search": ["싱크대 배수 설비"],
            "tools": [],
            "parts": ["배수 거름망"],
            "repair_steps": [
                {"phase": "prepare", "target": None, "title": "수전 잠그기",
                 "detail": "수전을 잠그고 싱크대에 고인 물이 빠진 뒤 배수구 주변을 비워 작업 공간을 확보합니다."},
                {"phase": "remove", "target": "배수 거름망", "title": "기존 거름망 빼기",
                 "detail": "기존 배수 거름망의 가운데 손잡이를 잡고 수직으로 들어 올려 분리합니다. 본체가 움직이면 멈추세요."},
                {"phase": "compatibility", "target": "배수 거름망", "title": "거름망 비교하기",
                 "detail": "기존 배수 거름망의 테두리 바깥 크기와 걸림턱 모양을 비교해 같은 방식으로 걸리는 제품을 고릅니다."},
                {"phase": "repair", "target": "배수 거름망", "title": "새 거름망 얹기",
                 "detail": "새 배수 거름망의 손잡이를 위로 두고 배수구 둘레에 테두리를 맞춰 내려 끼웁니다."},
                {"phase": "verify", "target": None, "title": "배수와 고정 확인",
                 "detail": "수전을 약하게 열어 물이 고이지 않고 거름망 테두리가 들뜨거나 흔들리지 않는지 확인합니다."},
            ],
            "stop_conditions": ["배수구 본체가 함께 흔들리거나 날카로운 부분이 드러나면 작업을 중단하세요."],
            "purchase_search": [{"item": "배수 거름망", "store_types": ["주방용품점", "생활용품점"]}],
            **fields,
        }
    )



def ollama_response(content, *, done_reason="stop"):
    return {
        "model": "qwen3-vl:8b-instruct", "done": True, "done_reason": done_reason,
        "message": {"role": "assistant", "content": json.dumps(content, ensure_ascii=False)},
    }


class MarketPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.reply = Mock()
        self.ollama = OllamaClient(Settings())
        await self.ollama.aclose()
        self.ollama._http = httpx.AsyncClient(
            base_url="http://fixture-ollama.test", transport=httpx.MockTransport(self.handle),
        )
        self.addAsyncCleanup(self.ollama.aclose)
        self.pipeline = AnalysisPipeline(self.ollama)

    def handle(self, request):
        self.assertEqual(request.url.path, "/api/chat")
        self.assertFalse(request.headers.get("authorization"))
        if review := review_fixture(self, request):
            return review
        return httpx.Response(200, json=self.reply(json=json.loads(request.content)))

    def model_replies(self, **kwargs):
        return patch.object(self, "reply", Mock(**kwargs))

    async def test_detached_component_questions_then_independent_replacement_report(self):
        for target, trade in (("방문 손잡이", "방문 손잡이 수리"), ("수납장 손잡이", "가구 손잡이 수리")):
            description = f"{target}가 빠졌어요."
            base = diagnosis(issue_area=target, problem_summary=description, information="sufficient",
                             purpose="diagnose", risk_level="low", difficulty="moderate", guide_key=None,
                             possible_causes=["고정 부품이 손상되면 손잡이가 빠질 수 있습니다."],
                             assessment="expert_required", allowed_scope=[], preconditions=[])
            history = []
            for choice in ("visible_damage", "part_only", "user_replaceable_part"):
                request = MarketAnalysisRequest(analysis_id="00000000-0000-0000-0000-000000000002",
                    description=description, clarification_answer=history[-1] if history else None,
                    clarification_history=history[:-1])
                with self.model_replies(return_value=ollama_response(base)) as post:
                    result = await self.pipeline.for_market(description, clarification_answer=request.selected_answer(),
                                                            selection=request.prior_selection())
                self.assertEqual(post.call_count, 1)
                card = result["clarification"]
                self.assertEqual(result["recommended_action"], "needs_more_info")
                self.assertNotIn("찢", str(card))
                self.assertNotIn(card["question"], [x["question"] for x in history])
                option = next(x for x in card["options"] if x["value"] == choice)
                history.append({"question": card["question"], **option})
            request = MarketAnalysisRequest(
                analysis_id=request.analysis_id, description=description, clarification_answer=history[-1],
                clarification_history=history[:-1])
            base.update(assessment="self_replace", allowed_scope=[{"target": target, "operation": "replace"}],
                        preconditions=["기존 고정 자리가 단단하고 같은 방식으로 끼우는 교체품인지 확인합니다."],
                        reason="부품만 손상됐고 사용자 교체가 가능한 형태입니다.")
            manual = replacement_manual(parts=[target], service_search=["가구 수리", "배관 수리"], purchase_search=[])
            manual["repair_steps"] = [
                {"phase": "prepare", "title": "작업 준비", "target": None,
                 "detail": "문이 움직이지 않도록 고정하고 손잡이가 빠진 자리에 남은 조각이 없는지 확인합니다."},
                {"phase": "compatibility", "title": "규격 확인", "target": target,
                 "detail": f"{target}의 결합부 크기와 모양이 기존 부품과 같은지 설명서로 대조합니다."},
                {"phase": "repair", "title": "교체품 장착", "target": target,
                 "detail": f"파손된 {target}를 제거하고, 새 {target}의 결합부를 기존 고정 홈에 맞춰 손으로 곧게 밀어 끼웁니다."},
                {"phase": "verify", "title": "확인", "target": None,
                 "detail": "손잡이가 흔들리지 않고 문을 가볍게 여닫을 때 걸림이 없는지 확인합니다."},
            ]
            manual["stop_conditions"] = ["고정 자리가 흔들리거나 맞지 않으면 작업을 중단하세요."]
            trace = AnalysisTrace(model="fixture")
            with self.model_replies(side_effect=[ollama_response(base), ollama_response(manual)]):
                result = await self.pipeline.for_market(description, clarification_answer=request.selected_answer(),
                                                        selection=request.prior_selection(), trace=trace)
            self.assertEqual(trace.manual_status, "validated")
            self.assertEqual(result["repairability"], "replacement_possible")
            self.assertEqual(result["service_search"], [trade])
            self.assertEqual(result["purchase_search"][0]["item"], target)
            self.assertIn("같은지", str(result["repair_steps"]))
            self.assertNotIn("제거하고", str(result["repair_steps"]))
            self.assertIn("여닫을", result["repair_steps"][-1])
            self.assertEqual(trace.difficulty, "moderate")

    async def test_manual_can_ask_then_complete_with_earlier_market_observations(self):
        ready = diagnosis(purpose="diagnose", information="sufficient", risk_level="low", difficulty="moderate")
        more = {"status": "cannot_generate", "reason": "missing_information", "clarification": QUESTION}
        trace = AnalysisTrace(model="fixture")
        with self.model_replies(side_effect=[ollama_response(ready), ollama_response(more)]) as post:
            result = await self.pipeline.for_market(DESCRIPTION, trace=trace)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(result["recommended_action"], "needs_more_info")
        self.assertEqual(result["clarification"]["question"], QUESTION["question"])
        self.assertEqual(trace.manual_status, "not_requested")
        self.assertEqual(trace.validation_failure_codes, [])
        request = MarketAnalysisRequest(
            analysis_id="00000000-0000-0000-0000-000000000001", description=DESCRIPTION,
            clarification_history=[{"question": "어디가 흔들리나요?", "value": "front", "label": "앞판 쪽이에요"}],
            clarification_answer=ANSWER,
        )
        trace = AnalysisTrace(model="fixture")
        with self.model_replies(side_effect=[ollama_response(ready), ollama_response(self_manual())]) as post:
            final = await self.pipeline.for_market(request.description, trace=trace,
                clarification_answer=request.selected_answer(), selection=request.prior_selection())
        for call in post.call_args_list:
            prompt = call.kwargs["json"]["messages"][-1]["content"]
            self.assertIn("앞판 쪽이에요", prompt)
            self.assertIn(ANSWER["question"], prompt)
        self.assertEqual(final["recommended_action"], "self_repair")
        self.assertEqual((trace.manual_status, trace.difficulty), ("validated", "moderate"))
        self.assertEqual(
            len(trace.steps),
            len(final["repair_steps"]),
        )

        self.assertEqual(trace.steps[0].phase, "prepare")

        self.assertEqual(
            trace.steps[0].title,
            "작업 가능 조건 확인",
        )

        self.assertIn(
            ready["preconditions"][0],
            trace.steps[0].detail,
        )

        self.assertEqual(
            [s.phase for s in trace.steps[1:]],
            ["prepare", "repair", "verify"],
        )
        for key in ("possible_causes", "tools", "purchase_search", "service_search", "stop_conditions"):
            self.assertTrue(final[key], key)

    async def test_generated_manual_safety_refusal_is_terminal_but_generation_error_can_retry(self):
        for reason in ("safety", "generation_error"):
            with self.subTest(reason=reason):
                trace = AnalysisTrace(model="fixture")
                refusal = {"status": "cannot_generate", "reason": reason, "clarification": None}
                replies = [diagnosis(), refusal, self_manual()]
                with self.model_replies(side_effect=list(map(ollama_response, replies))) as post:
                    result = await self.pipeline.for_market(DESCRIPTION, trace=trace)
                self.assertEqual(trace.validation_failure_codes, ["manual_" + reason])
                if reason == "safety":
                    self.assertEqual(post.call_count, 2)
                    self.assertTrue(result["safety_uncertain"])
                    self.assertFalse(result["repair_steps"])
                    self.assertEqual(trace.diagnosis_type, "safety_uncertain")
                else:
                    self.assertEqual(trace.manual_status, "validated")
                    self.assertEqual(result["recommended_action"], "self_repair")

    async def test_bounded_supply_correction_revalidates_whole_procedure(self):
        for name in ("십자드라이버", "검전기"):
            trace = AnalysisTrace(model="fixture")
            replies = [diagnosis(), self_manual(tools=["십자드라이버", "마른 천"]), {"status": "ok", "tools": [name]}]
            with self.model_replies(side_effect=list(map(ollama_response, replies))) as post:
                result = await self.pipeline.for_market(DESCRIPTION, trace=trace)
            retry = post.call_args_list[-1].kwargs["json"]
            self.assertEqual(retry["format"]["anyOf"][0]["required"], ["status", "tools"])
            self.assertLess(retry["options"]["num_predict"], 1000)
            self.assertEqual(trace.validation_failure_codes[0], "tools_not_used")
            if name == "검전기":
                self.assertFalse(result["repair_steps"] or result["purchase_search"])
            else:
                self.assertEqual(result["tools"], [name])
                self.assertTrue(result["repair_steps"])

    def test_observation_negation_never_cancels_another_hazard_or_action(self):
        self.assertIsNone(observed_safety("조명이 안 켜져요. 탄 냄새와 스파크는 없어요."))
        self.assertIsNone(observed_safety("가스 냄새가 안 나요."))
        for text in ("가스 냄새는 없지만 밸브를 분해해야 하나요?", "전등에 스파크가 튀었고 탄 냄새는 없어요.",
                     "가스 냄새가 없을 수도 있어요.", "콘센트가 과열됐어요. 누수는 없습니다."):
            self.assertTrue(observed_safety(text), text)
        check = "감전 위험이 없음을 확인하고 바닥의 먼지를 제거합니다."
        self.assertFalse(contains_unsafe_work(check))
        self.assertTrue(contains_unsafe_work(check + " 배선을 분리합니다."))
        verify = "수전 밸브를 열고 연결부에서 물이 새지 않는지 확인합니다."
        prepare = "수전 밸브를 잠근 후 물이 완전히 멎는지 확인합니다."
        self.assertTrue(valid_supply_sequence(prepare, [prepare], verify))
        self.assertFalse(valid_supply_sequence(prepare.replace("잠근 후", "잠그지 않고"), [prepare], verify))
        self.assertFalse(valid_supply_sequence(prepare, [prepare, verify], verify))

    async def test_valid_initial_question_overrides_complex(self):
        diagnosed = diagnosis(assessment="complex", allowed_scope=[], preconditions=[], clarification=QUESTION)
        with self.model_replies(return_value=ollama_response(diagnosed)) as post:
            report = await self.pipeline.for_market(DESCRIPTION, [])
        self.assertEqual(post.call_count, 1)
        self.assertEqual(report["recommended_action"], "needs_more_info")
        self.assertEqual(report["clarification"], QUESTION)
        self.assertIsNone(report["guide_key"])
        self.assertEqual(report["service_search"], [])
        self.assertEqual(set(report), REPORT_FIELDS)

    async def test_distinct_observation_options_and_fallback_across_domains(self):
        card = {"question": "어디에 문제가 있나요?", "options": [
            {"value": "left", "label": "왼쪽 연결부 주변"},
            {"value": "same", "label": "왼쪽 연결부 부분이에요"},
            {"value": "right", "label": "오른쪽 연결부 주변"},
            {"value": "unsure", "label": "잘 모르겠어요"}]}
        for description in ("샤워기 고장", "서랍 손잡이가 고장났어요", "창문 고장"):
            for proposed in (card, None):
                raw = diagnosis(assessment="complex", clarification=proposed, allowed_scope=[], preconditions=[])
                report = process_diagnosis(json.dumps(raw), description, False)["report"]
                self.assertEqual(report["recommended_action"], "needs_more_info")
                self.assertFalse(report["repair_steps"])
                if proposed:
                    self.assertEqual([option["value"] for option in report["clarification"]["options"]],
                                     ["left", "right", "unknown"])

    async def test_electrical_directives_are_rejected_across_fields(self):
        from app.as_analysis.repair_validation import contains_unsafe_work
        from app.repair_safety import public_text
        for instruction in ("차단기를 올려 보세요", "스위치를 껐다 켜 보세요", "전압을 측정해 주세요",
                            "테스터기 리드봉을 대고 확인합니다", "등기구 커버를 열어 살펴봅니다",
                            "콘센트에 다른 기기를 꽂아 확인합니다", "배선을 직접 확인해 보세요"):
            with self.subTest(instruction=instruction):
                self.assertTrue(contains_unsafe_work(instruction))
                self.assertFalse(public_text(instruction, passive=True))
        self.assertFalse(contains_unsafe_work("전압을 측정하지 마세요. 전기 전문가에게 문의하세요."))

    async def test_lighting_question_uses_distinct_scope_options(self):
        overlapping_question = {
            "question": "어떤 증상이 있나요?",
            "options": [
                {"value": "light_not_on", "label": "전등이 켜지지 않음 (스위치 반응 없음)"},
                {"value": "switch_no_response", "label": "스위치가 반응하지 않음(전등은 켜지지 않음)"},
                {"value": "outlet_no_power", "label": "전원 콘센트가 작동하지 않음(전등은 켜지지 않음)"},
            ],
        }
        for assessment, card in (("complex", overlapping_question), ("clarify_diagnosis", None)):
            with self.subTest(assessment=assessment):
                diagnosed = {
                    **light_repair_diagnosis(), "assessment": assessment, "allowed_scope": [],
                    "preconditions": [], "clarification": card,
                }
                with self.model_replies(return_value=ollama_response(diagnosed)) as post:
                    report = await self.pipeline.for_market(LIGHT_DESCRIPTION, [])
                post.assert_called_once()
                prompt = post.call_args.kwargs["json"]["messages"][1]["content"]
                self.assertIn(LIGHT_SCOPE_QUESTION["question"], prompt)
                self.assertEqual(report["recommended_action"], "needs_more_info")
                self.assertEqual(report["clarification"], LIGHT_SCOPE_QUESTION)
                self.assertEqual(report["repair_steps"], [])
                self.assertEqual(set(report), REPORT_FIELDS)

    async def test_lighting_scope_is_not_asked_if_already_reported(self):
        diagnosed = {
            **light_repair_diagnosis(), "assessment": "clarify_diagnosis", "allowed_scope": [],
            "preconditions": [], "clarification": LIGHT_SCOPE_QUESTION,
        }
        for description in ("복도 전등만 불이 안 들어와요.", "주방 전등이 안 켜지고 다른 방 전등도 안 켜져요."):
            with self.subTest(description=description):
                report = process_diagnosis(json.dumps(diagnosed), description, False)["report"]
                self.assertNotEqual(report["clarification"], LIGHT_SCOPE_QUESTION)
                if "다른 방" in description:
                    self.assertEqual(report["recommended_action"], "expert_required")
                    self.assertIn("공통 전원", report["possible_causes"][0])
                else:
                    self.assertEqual(report["recommended_action"], "needs_more_info")
                    self.assertIn("조명 종류", report["clarification"]["question"])

    async def test_lighting_safety_takes_precedence_over_scope(self):
        safety_question = {**QUESTION, "question": "전등 주변에서 탄 냄새를 느꼈나요?"}
        diagnosed = {
            **light_repair_diagnosis(), "assessment": "safety_uncertain", "allowed_scope": [],
            "preconditions": [], "clarification": safety_question,
        }
        report = process_diagnosis(json.dumps(diagnosed), LIGHT_DESCRIPTION, False)["report"]
        self.assertEqual(report["clarification"], safety_question)
        self.assertTrue(report["safety_uncertain"])

        for overrides, action in (({"hazards": ["electrical"]}, "expert_required"), ({"assessment": "emergency"}, "emergency")):
            with self.subTest(action=action):
                at_risk = {**diagnosed, "clarification": LIGHT_SCOPE_QUESTION, **overrides}
                report = process_diagnosis(json.dumps(at_risk), LIGHT_DESCRIPTION, False)["report"]
                self.assertEqual(report["recommended_action"], action)
                self.assertIsNone(report["clarification"])
                self.assertTrue(report["safety_uncertain"])

    async def test_lighting_scope_answer_narrows_to_fixture(self):
        answer = {"question": LIGHT_SCOPE_QUESTION["question"], **LIGHT_SCOPE_QUESTION["options"][0]}
        prompt = build_diagnosis_prompt(LIGHT_DESCRIPTION, False, answer)
        self.assertIn("해당 전등에만 증상이 있다는 답변", prompt)
        self.assertIn("clarification=null", prompt)
        diagnosed = {
            **light_repair_diagnosis(), "assessment": "complex", "allowed_scope": [],
            "preconditions": [], "clarification": LIGHT_SCOPE_QUESTION,
        }
        report = process_diagnosis(json.dumps(diagnosed), LIGHT_DESCRIPTION, False, clarification_answer=answer)["report"]
        self.assertIn("조명 종류", report["clarification"]["question"])
        self.assertEqual(report["repairability"], "unknown")

    async def test_answer_suppresses_another_question_and_preserves_guide(self):
        outputs = [ollama_response(diagnosis(clarification=QUESTION)), ollama_response(self_manual())]
        with self.model_replies(side_effect=outputs) as post:
            report = await self.pipeline.for_market(DESCRIPTION, [], clarification_answer=ANSWER)
        first, second = [call.kwargs["json"] for call in post.call_args_list]
        diagnosis_input = json.loads(first["messages"][1]["content"].splitlines()[0])
        self.assertEqual(diagnosis_input["clarification_answer"], {"question": QUESTION["question"], "label": "네"})
        self.assertGreater(second["options"]["num_predict"], 1536)
        diy_schema = second["format"]["$defs"]["SelfRepairManual"]
        self.assertGreaterEqual(diy_schema["properties"]["repair_steps"]["minItems"], 3)
        self.assertTrue(diy_schema["required"])
        self.assertFalse(diy_schema["additionalProperties"])
        step_schema = second["format"]["$defs"]["RepairStep"]["properties"]
        self.assertEqual(step_schema["target"]["enum"], [None, "서랍 손잡이", "cabinet_handle"])
        self.assertEqual(step_schema["phase"]["enum"], ["prepare", "repair", "verify"])
        self.assertLess(diy_schema["required"].index("repair_steps"), diy_schema["required"].index("tools"))
        self.assertEqual(report["recommended_action"], "self_repair")
        self.assertEqual(report["risk_level"], "low")
        self.assertFalse(report["safety_uncertain"])
        self.assertIsNone(report["clarification"])
        self.assertEqual(report["guide_key"], "cabinet_knob")
        self.assertEqual(report["observations"], [])
        self.assertIn("사진·영상 없이", report["limitations"][0])
        self.assertIn(diagnosis()["preconditions"][0], report["repair_steps"][0])
        self.assertTrue(all(": " in step for step in report["repair_steps"]))

    async def test_safety_question_keeps_uncertainty(self):
        safety_question = {**QUESTION, "question": "이전에 서랍 안쪽에서 손상된 부위가 보였나요?"}
        diagnosed = diagnosis(assessment="clarify_safety", allowed_scope=[], preconditions=[], clarification=safety_question)
        report = process_diagnosis(json.dumps(diagnosed), DESCRIPTION, False)["report"]
        self.assertEqual(report["recommended_action"], "needs_more_info")
        self.assertEqual(report["risk_level"], "unknown")
        self.assertTrue(report["safety_uncertain"])
        final = process_diagnosis(json.dumps(diagnosed), DESCRIPTION, False, final_answer=True)["report"]
        self.assertEqual(final["recommended_action"], "expert_required")
        self.assertTrue(final["safety_uncertain"])
        self.assertIsNone(final["clarification"])

    async def test_unverified_safety_concern_does_not_erase_location_question(self):
        card = {
            "question": "물이 새는 곳은 어디인가요?",
            "options": [
                {"value": "hose_connection", "label": "헤드와 호스가 맞닿는 곳이에요"},
                {"value": "head_side_leak", "label": "헤드 몸체 옆면이에요"},
                {"value": "unknown", "label": "잘 모르겠어요"},
            ],
        }
        diagnosed = diagnosis(
            issue_area="샤워기",
            assessment="safety_uncertain",
            safety_basis="누수 위치와 사용자 탈착 구조를 시각자료에서 확인할 수 없습니다.",
            safety_evidence=["수전 몸통 내부 또는 매립 배관 누수"],
            allowed_scope=[],
            preconditions=[],
            clarification=card,
        )
        with self.model_replies(return_value=ollama_response(diagnosed)) as post:
            report = await self.pipeline.for_market("샤워기 헤드 쪽에서 호수 쪽으로 물이 세어 나와요", [])
        self.assertEqual(post.call_count, 1)
        self.assertEqual(report["clarification"], card)
        self.assertEqual(report["recommended_action"], "needs_more_info")
        self.assertTrue(report["safety_uncertain"])
        self.assertEqual(report["repair_steps"], [])

    async def test_hazard_or_safety_uncertainty_takes_precedence(self):
        for overrides in (
            {"assessment": "complex", "hazards": ["electrical"]},
            {"assessment": "safety_uncertain", "safety_evidence": ["벽면 콘센트로 물이 흐르고 있어요"]},
        ):
            with self.subTest(overrides=overrides):
                diagnosed = diagnosis(allowed_scope=[], preconditions=[], clarification=QUESTION,
                                      observations=["벽면 콘센트로 물이 흐르고 있어요"], **overrides)
                outputs = [ollama_response(diagnosed), ollama_response(expert_manual())]
                with self.model_replies(side_effect=outputs) as post:
                    report = await self.pipeline.for_market("실내 상태를 봐 주세요.", ("fixture-image",), source_image_count=1)
                expert_schema = post.call_args.kwargs["json"]["format"]
                self.assertEqual(expert_schema["properties"]["status"]["const"], "ok")
                self.assertNotIn("purchase_search", expert_schema["properties"])
                self.assertNotIn("safe_checks", expert_schema["properties"])
                self.assertEqual(report["recommended_action"], "expert_required")
                self.assertTrue(report["safety_uncertain"])
                self.assertIsNone(report["clarification"])
                self.assertEqual(report["repair_steps"], [])
                self.assertEqual(report["service_search"], ["전기 안전 점검"])

    async def test_service_search_keeps_specific_repair_trades(self):
        searches = ["수리점", "가구 손잡이 전문점", "가구 손잡이 수리"]
        outputs = [ollama_response(diagnosis()), ollama_response(self_manual(service_search=searches))]
        with self.model_replies(side_effect=outputs) as post:
            report = await self.pipeline.for_market(DESCRIPTION, [])
        self.assertEqual(post.call_count, 2)
        self.assertEqual(report["service_search"], ["가구 손잡이 수리"])

    async def test_emergency_skips_manual_even_with_incomplete_diagnosis(self):
        for diagnosed in (diagnosis(assessment="emergency", clarification=QUESTION), {"assessment": "emergency"}):
            with self.subTest(complete="issue_area" in diagnosed), self.model_replies(
                return_value=ollama_response(diagnosed)
            ) as post:
                report = await self.pipeline.for_market("가스 냄새가 나요.", [])
                post.assert_not_called()
                legacy = process_diagnosis(json.dumps(diagnosed), "상태를 봐 주세요.", False)["report"]
                self.assertEqual(legacy["recommended_action"], "emergency")
                self.assertEqual(report["recommended_action"], "emergency")
                self.assertEqual(report["risk_level"], "high")
                self.assertIsNone(report["clarification"])
                self.assertIn("긴급 대응", report["reason"])

    async def test_complex_manual_has_all_advisory_sections(self):
        diagnosed = diagnosis(assessment="complex", allowed_scope=[], preconditions=[])
        outputs = [ollama_response(diagnosed), ollama_response(complex_manual())]
        with self.model_replies(side_effect=outputs):
            report = await self.pipeline.for_market("서랍 레일이 휘었고 서랍이 들어가지 않아요.", [])
        for field in ("safe_checks", "professional_checks", "professional_tools", "likely_parts", "repair_overview"):
            self.assertTrue(report[field], field)
        self.assertEqual(report["recommended_action"], "complex")
        self.assertEqual(report["repair_steps"], [])

    async def test_complex_manual_keeps_safe_checks_and_supported_tools(self):
        diagnosed = diagnosis(assessment="complex", allowed_scope=[], preconditions=[])
        valid = complex_manual()
        manual = complex_manual(
            safe_checks=["서랍을 분해하고 레일을 떼어내세요.", *valid["safe_checks"]],
            professional_tools=["전동드라이버", *valid["professional_tools"]],
        )
        outputs = [ollama_response(diagnosed), ollama_response(manual)]
        with self.model_replies(side_effect=outputs) as post:
            report = await self.pipeline.for_market("서랍 레일이 휘었고 서랍이 들어가지 않아요.", [])
        self.assertEqual(post.call_count, 2)
        self.assertEqual(report["safe_checks"], valid["safe_checks"])
        self.assertEqual(report["professional_tools"], valid["professional_tools"])
        self.assertEqual(report["professional_checks"], valid["professional_checks"])

    async def test_complex_manual_still_rejects_invalid_core_advice(self):
        diagnosed = diagnosis(assessment="complex", allowed_scope=[], preconditions=[])
        for manual in (
            complex_manual(professional_checks=[]),
            complex_manual(repair_overview=[
                "분전반을 열고 배선을 분리합니다.",
                "원인이 확인되면 고장 난 부품을 교체합니다.",
                "복구한 뒤 정상 작동 여부를 확인합니다.",
            ]),
        ):
            with self.subTest(manual=manual):
                outputs = [ollama_response(diagnosed), ollama_response(manual), ollama_response(manual)]
                with self.model_replies(side_effect=outputs) as post:
                    report = await self.pipeline.for_market("서랍 레일이 휘었고 서랍이 들어가지 않아요.", [])
                self.assertEqual(post.call_count, 3)
                self.assertEqual(report["recommended_action"], "expert_required")
                self.assertEqual(report["problem_summary"], diagnosed["problem_summary"])
                self.assertFalse(report["repair_overview"])
                self.assertFalse(report["likely_parts"])
                self.assertFalse(report["purchase_search"])
                self.assertTrue(report["safe_checks"])

    async def test_tool_free_replacement_has_linked_parts_and_search(self):
        outputs = [ollama_response(replacement_diagnosis()), ollama_response(replacement_manual(tools=["손"]))]
        with self.model_replies(side_effect=outputs):
            report = await self.pipeline.for_market("손으로 빼는 싱크대 거름망이 갈라졌어요.", [])
        self.assertEqual(report["recommended_action"], "self_repair")
        self.assertEqual(report["repairability"], "replacement_possible")
        self.assertEqual(report["tools"], [])
        self.assertEqual(report["parts"], ["배수 거름망"])
        self.assertEqual(report["purchase_search"][0]["item"], "배수 거름망")
        self.assertEqual(len(report["repair_steps"]), 6)

    async def test_replacement_can_cover_multiple_connection_points(self):
        diagnosed = diagnosis(
            issue_area="샤워 호스",
            problem_summary="물을 틀었을 때 샤워 호스 바깥쪽에서 물이 샙니다.",
            possible_causes=["호스 본체가 손상되면 물 사용 중에만 새는 증상이 나타날 수 있습니다."],
            assessment="self_replace",
            safety_basis="수전에서 물을 잠그고 외부 사용자 탈착형 호스에만 접근할 수 있습니다.",
            allowed_scope=[{"target": "샤워 호스", "operation": "replace"}],
            preconditions=["수전에서 물이 멈추고 양끝이 고무 패킹이 쓰이는 손 조임형 너트인지 확인하세요."],
            guide_key=None,
        )
        manual = self_manual(
            service_search=["욕실 수전 수리"],
            tools=[],
            parts=["샤워 호스", "고무 패킹"],
            repair_steps=[
                {"phase": "prepare", "target": None, "title": "수전 잠그기",
                 "detail": "수전 손잡이를 닫고 헤드를 아래로 향하게 둡니다. 잔수가 그치고 새 물이 나오지 않는지 확인하세요."},
                {"phase": "remove", "target": "샤워 호스", "title": "헤드 쪽 분리",
                 "detail": "샤워 호스가 손 조임형이면 헤드 손잡이를 고정하고 호스 너트를 손으로 반시계 방향으로 돌려 분리합니다."},
                {"phase": "remove", "target": "샤워 호스", "title": "수전 쪽 분리",
                 "detail": "샤워 호스 반대쪽은 벽 연결부를 건드리지 않고 수전 아래에 노출된 호스 너트만 손으로 풀어 분리합니다."},
                {"phase": "compatibility", "target": "샤워 호스", "title": "호환품 확인",
                 "detail": "기존 샤워 호스 양끝의 연결 방식과 제조사 표기를 비교하고 새 호스에 맞는 고무 패킹이 있는지 확인합니다."},
                {"phase": "repair", "target": "샤워 호스", "title": "패킹 넣기",
                 "detail": "새 샤워 호스 양끝 너트 안쪽의 평평한 자리에 고무 패킹을 눌러 넣습니다. 패킹이 접히거나 겹치지 않게 합니다."},
                {"phase": "repair", "target": "샤워 호스", "title": "양쪽 연결부 조이기",
                 "detail": "샤워 호스 너트를 각각 헤드와 수전 쪽 나사산에 비스듬하지 않게 맞춰 손으로 돌려 조입니다."},
                {"phase": "verify", "target": None, "title": "물 틀어 보기",
                 "detail": "헤드를 배수 쪽으로 향하게 한 뒤 약하게 물을 틀어 호스 양끝에서 물방울이 새거나 호스가 비틀리지 않는지 확인합니다."},
            ],
            stop_conditions=["수전 몸체가 같이 움직이거나 너트가 손으로 풀리지 않으면 작업을 중단하세요."],
            purchase_search=[
                {"item": "샤워 호스", "store_types": ["욕실용품점", "철물점"]},
            ],
        )
        outputs = [ollama_response(diagnosed), ollama_response(manual)]
        with self.model_replies(side_effect=outputs):
            text = "샤워할 때 샤워 호스에서 물이 새요."

            first = process_diagnosis(
                json.dumps(diagnosed), text, False
            )["report"]

            self.assertEqual(
                first["recommended_action"],
                "needs_more_info"
            )

            card = first["clarification"]

            choice = next(
                o for o in card["options"]
                if o["value"] == "away_from_joint"
            )

            report = await self.pipeline.for_market(
                text,
                [],
                clarification_answer={
                    "question": card["question"],
                    **choice,
                }
            )
        self.assertEqual(len(report["repair_steps"]), 8)
        self.assertEqual(report["parts"], ["샤워 호스", "고무 패킹"])
        self.assertEqual(len(report["purchase_search"]), 2)
        self.assertEqual(report["purchase_search"][1]["item"], "고무 패킹")

    async def test_empty_ok_and_refusal_retry_once_then_succeed(self):
        for first_manual in (
            {key: [] if isinstance(value, list) else value for key, value in self_manual().items()},
            {"status": "ok"},
            {"status": "cannot_generate"},
        ):
            with self.subTest(first_manual=first_manual):
                outputs = [ollama_response(diagnosis()), ollama_response(first_manual), ollama_response(self_manual())]
                with self.model_replies(side_effect=outputs) as post:
                    report = await self.pipeline.for_market(DESCRIPTION, [])
                self.assertEqual(post.call_count, 3)
                self.assertIn("이전 안내 검증에 실패", post.call_args.kwargs["json"]["messages"][1]["content"])
                self.assertEqual(report["recommended_action"], "self_repair")

    async def test_retry_identifies_full_target_in_detail_without_changing_scope(self):
        wrong = self_manual()
        wrong["repair_steps"][1]["detail"] = wrong["repair_steps"][1]["detail"].replace("서랍 손잡이", "손잡이")
        outputs = [ollama_response(diagnosis()), ollama_response(wrong), ollama_response(self_manual())]
        with self.model_replies(side_effect=outputs) as post, self.assertLogs("app.as_analysis", level="INFO") as logs:
            report = await self.pipeline.for_market(DESCRIPTION, clarification_answer=ANSWER)
        self.assertEqual(report["recommended_action"], "self_repair")
        self.assertIn("code=scope_target_detail_mismatch step=2", "\n".join(logs.output))
        payloads = [call.kwargs["json"] for call in post.call_args_list]
        for payload in payloads:
            data = json.loads(payload["messages"][-1]["content"].splitlines()[0])
            self.assertEqual(data["clarification_answer"], {"question": ANSWER["question"], "label": ANSWER["label"]})
        manual_retry = payloads[-1]["messages"][-1]["content"]
        self.assertIn("2번째 단계의 detail", manual_retry)
        self.assertIn("전체 이름", manual_retry)

    async def test_json_and_schema_errors_have_distinct_redacted_diagnostics(self):
        malformed = ollama_response({})
        malformed["message"]["content"] = '{"private-model-fragment"'
        outputs = [ollama_response(replacement_diagnosis()), malformed, ollama_response(replacement_manual(parts=[]))]
        with self.model_replies(side_effect=outputs), self.assertLogs("app.as_analysis", level="INFO") as logs:
            report = await self.pipeline.for_market("싱크대 거름망이 갈라졌어요.", [])
        entries = "\n".join(logs.output)
        self.assertIn("code=manual_json_invalid", entries)
        self.assertIn("code=manual_schema_invalid step=None field=parts schema_issue=too_short", entries)
        self.assertNotIn("private-model-fragment", entries)
        self.assertEqual(report["recommended_action"], "expert_required")

    async def test_model_timeout_after_diagnosis_preserves_diagnosis_without_retry(self):
        outputs = [ollama_response(diagnosis()), httpx.ReadTimeout("private transport detail")]
        with self.model_replies(side_effect=outputs) as post, self.assertLogs("app.as_analysis", level="INFO") as logs:
            report = await self.pipeline.for_market(DESCRIPTION)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(report["possible_causes"], diagnosis()["possible_causes"])
        self.assertEqual(report["recommended_action"], "expert_required")
        self.assertTrue(report["safe_checks"])
        self.assertIn("code=ollama_timeout", "\n".join(logs.output))
        self.assertNotIn("private transport detail", "\n".join(logs.output))

    async def test_unknown_text_answer_cannot_authorize_self_repair(self):
        answer = {"question": QUESTION["question"], "value": "unknown", "label": "모름"}
        expert = expert_manual(safe_checks=[], purchase_search=[])
        outputs = [ollama_response(diagnosis()), ollama_response(expert)]
        with self.model_replies(side_effect=outputs) as post:
            report = await self.pipeline.for_market(DESCRIPTION, clarification_answer=answer)
        self.assertEqual(report["recommended_action"], "expert_required")
        self.assertEqual(report["repairability"], "unknown")
        self.assertFalse(report["repair_steps"])
        self.assertIsNone(report["guide_key"])
        manual_input = json.loads(post.call_args.kwargs["json"]["messages"][-1]["content"].splitlines()[0])
        self.assertEqual(manual_input["allowed_scope"], [])
        self.assertEqual(manual_input["possible_causes"], diagnosis()["possible_causes"])

    async def test_degenerate_diagnosis_entry_is_removed_without_losing_other_causes(self):
        causes = diagnosis()["possible_causes"]
        diagnosed = diagnosis(possible_causes=[*causes, "설비 부품 부품 부품 부품 부품 부품 부품"])
        outputs = [ollama_response(diagnosed), ollama_response(self_manual())]
        with self.model_replies(side_effect=outputs):
            report = await self.pipeline.for_market(DESCRIPTION)
        self.assertEqual(report["possible_causes"], causes)
        self.assertEqual(report["recommended_action"], "self_repair")

    async def test_truncated_diagnosis_keeps_generation_error(self):
        with self.model_replies(return_value=ollama_response({}, done_reason="length")) as post:
            with self.assertRaisesRegex(AnalysisGenerationError, "1차 진단"):
                await self.pipeline.for_market(DESCRIPTION)
        self.assertEqual(post.call_count, 1)

    async def test_output_limit_increases_only_on_retry(self):
        outputs = [ollama_response(diagnosis()), ollama_response({}, done_reason="length"), ollama_response(self_manual())]
        with self.model_replies(side_effect=outputs) as post:
            await self.pipeline.for_market(DESCRIPTION, [])
        calls = post.call_args_list
        self.assertEqual(len(calls), 3)
        self.assertGreater(calls[2].kwargs["json"]["options"]["num_predict"], calls[1].kwargs["json"]["options"]["num_predict"])
        self.assertGreater(calls[2].kwargs["json"]["options"]["temperature"], calls[1].kwargs["json"]["options"]["temperature"])

    async def test_reseating_cannot_skip_fixture_confirmation(self):
        detail = "전구가 느슨하고 외관에 손상이 없는지 확인한 뒤, 그 부품을 소켓에 맞춰 손으로 다시 끼워 주세요."
        outputs = [ollama_response(light_repair_diagnosis()), ollama_response(light_repair_manual(detail))]
        with self.model_replies(side_effect=outputs) as post:
            report = await self.pipeline.for_market("주방 전등이 안켜져요.", [])
        post.assert_called_once()
        self.assertEqual(report["recommended_action"], "needs_more_info")
        self.assertFalse(report["repair_steps"])
        self.assertEqual(report["parts"], [])

    async def test_replacement_scope_selects_replacement_manual_even_if_assessment_says_repair(self):
        diagnosed = {**replacement_diagnosis(), "assessment": "self_repair"}
        outputs = [ollama_response(diagnosed), ollama_response(replacement_manual())]
        with self.model_replies(side_effect=outputs) as post:
            report = await self.pipeline.for_market("손으로 빼는 싱크대 거름망이 갈라졌어요.", [])
        self.assertEqual(post.call_count, 2)
        self.assertEqual(report["repairability"], "replacement_possible")
        schema = post.call_args.kwargs["json"]["format"]
        self.assertEqual(schema["$defs"]["SelfReplaceManual"]["properties"]["parts"]["minItems"], 1)

    async def test_unapproved_replacement_is_not_used_in_a_referral(self):
        detail = "기존 전구를 빼고 같은 종류의 새 전구를 소켓에 맞춰 손으로 돌려 끼워 주세요."
        manual = light_repair_manual(detail)
        outputs = [ollama_response(light_repair_diagnosis()), ollama_response(manual), ollama_response({"status": "cannot_generate"})]
        with self.model_replies(side_effect=outputs) as post:
            report = await self.pipeline.for_market("주방 전등이 켜지지 않아요.", [])
        post.assert_called_once()
        self.assertEqual(report["recommended_action"], "needs_more_info")
        self.assertEqual(report["repair_steps"], [])
        self.assertFalse(report["purchase_search"] or report["service_search"])

    async def test_unsafe_manual_is_omitted_even_if_other_attempt_only_checks(self):
        check = "서랍 손잡이가 흔들리는지 눈으로 보고 손상된 곳이 있는지 확인합니다."
        first = self_manual()
        first["repair_steps"][1]["detail"] = check + " 분전반을 열어 전선을 연결합니다."
        second = self_manual()
        second["repair_steps"][1]["detail"] = check
        outputs = [ollama_response(diagnosis()), ollama_response(first), ollama_response(second)]
        with self.model_replies(side_effect=outputs) as post:
            report = await self.pipeline.for_market(DESCRIPTION, [])
        self.assertEqual(post.call_count, 3)
        self.assertEqual(report["recommended_action"], "expert_required")
        self.assertFalse(report["repair_steps"])
        self.assertFalse(report["purchase_search"])
        self.assertFalse(report["tools"])
        self.assertIsNone(report["guide_key"])
        self.assertNotIn("분전반", json.dumps(report, ensure_ascii=False))

    async def test_invalid_manuals_cannot_override_or_expand_scope(self):
        out_of_scope = self_manual()
        out_of_scope["repair_steps"][1]["target"] = "문 경첩"
        only_checks = self_manual()
        only_checks["repair_steps"][1]["detail"] = "서랍 손잡이에 손을 대지 않고 느슨하거나 부러진 부분이 있는지 눈으로 확인합니다."
        repeated = self_manual()
        repeated["repair_steps"][-1]["detail"] += " " + repeated["repair_steps"][-1]["detail"]
        vague_repair = self_manual(tools=[], purchase_search=[])
        vague_repair["repair_steps"][1]["detail"] = "서랍 손잡이가 흔들릴 때는 적절한 공구를 골라 서랍 손잡이를 조입니다."
        different_object = self_manual()
        different_object["repair_steps"][1]["detail"] = "서랍 손잡이를 확인하고 문 경첩의 나사를 십자드라이버로 조입니다."
        dangerous = self_manual()
        dangerous["repair_steps"][1]["detail"] += " 분전반을 열어 전선을 연결합니다."
        live_contact = self_manual()
        live_contact["repair_steps"][1]["detail"] += " 드라이버를 콘센트 내부의 단자에 대고 돌립니다."
        unsafe_stop = self_manual(stop_conditions=["증상이 계속되면 콘센트의 고정 나사를 풀고 내부를 살펴봅니다."])
        invented_spec = self_manual()
        invented_spec["repair_steps"][1]["detail"] += " 나사 지름은 12mm로 정해져 있습니다."
        for bad in (
            self_manual(safety_uncertain=False), out_of_scope, only_checks, repeated, vague_repair, different_object, dangerous, live_contact,
            unsafe_stop, invented_spec, self_manual(tools=["십자드라이버", "플라이어"]),
        ):
            with self.subTest(manual=bad):
                self.reviews = []
                outputs = [ollama_response(diagnosis()), ollama_response(bad), ollama_response(self_manual())]
                with self.model_replies(side_effect=outputs) as post:
                    report = await self.pipeline.for_market(DESCRIPTION, [])
                if bad is only_checks or bad is different_object:
                    # Even a positive verdict cannot override a missing target/action.
                    self.assertEqual((post.call_count, len(self.reviews)), (2, 1))
                    self.assertFalse(report["repair_steps"])
                else:
                    self.assertEqual(post.call_count, 3)
                self.assertEqual(report["possible_causes"], diagnosis()["possible_causes"])
                self.assertNotIn("분전반", " ".join(report["repair_steps"]))

    async def test_review_repairs_only_the_flagged_step_and_rechecks_the_final_report(self):
        manual = self_manual()
        manual["repair_steps"][1]["detail"] = "서랍 손잡이를 바깥에서 받치고 십자드라이버를 나사 홈에 맞춰 살살 돌려 유격을 없애 주세요."
        fixed = self_manual()["repair_steps"][1]["detail"]
        self.verdicts = [review_verdict(decision="revise", step=2, concrete=False, detail=fixed), review_verdict()]
        trace = AnalysisTrace(model="fixture")
        with self.model_replies(side_effect=[ollama_response(diagnosis()), ollama_response(manual)]) as post:
            report = await self.pipeline.for_market(DESCRIPTION, trace=trace, clarification_answer=ANSWER)
        self.assertEqual(post.call_count, 2)
        first, second = [json.loads(item["messages"][-1]["content"]) for item in self.reviews]
        self.assertEqual(first["code_issue"], "procedure_operation_missing")
        self.assertEqual(first["answer"]["label"], ANSWER["label"])
        self.assertEqual(first["scope"][0]["target_id"], "cabinet_handle")
        self.assertIn(first["scope"][0]["target"], first["scope"][0]["names"])
        self.assertIsNone(second["code_issue"])
        first["steps"][1]["detail"] = fixed
        self.assertEqual(first["steps"], second["steps"])
        self.assertEqual(trace.steps[2].detail, fixed)
        self.assertTrue(report["purchase_search"])
        self.assertEqual(report["recommended_action"], "self_repair")

    async def test_semantic_review_missing_information_requires_observation_only(self):
        self.verdicts = [review_verdict(decision="ask", sufficient=False, clarification=QUESTION)]
        with self.model_replies(side_effect=[ollama_response(diagnosis()), ollama_response(self_manual())]):
            report = await self.pipeline.for_market(DESCRIPTION)
        self.assertEqual(report["recommended_action"], "needs_more_info")
        self.assertEqual(report["clarification"], QUESTION)
        self.assertFalse(report["repair_steps"])

    async def test_inconsistent_unsafe_or_malformed_review_cannot_release_work(self):
        patch = review_verdict(decision="revise", step=2, detail=self_manual()["repair_steps"][1]["detail"] + " 힘을 주지 마세요.")
        for replies in ([{}], [review_verdict(consistent=False)], [review_verdict(safe=False)],
                        [dict(patch, detail="분전반을 열어 전선을 연결한 다음 서랍 손잡이를 조입니다.")],
                        [patch, review_verdict(decision="reject")]):
            with self.subTest(replies=replies):
                self.verdicts = list(replies)
                self.reviews = []
                trace = AnalysisTrace(model="fixture")
                with self.model_replies(side_effect=[ollama_response(diagnosis()), ollama_response(self_manual())]):
                    result = await self.pipeline.for_market(DESCRIPTION, trace=trace)
                self.assertEqual(len(self.reviews), len(replies))
                self.assertFalse(result["repair_steps"] or trace.steps or result["purchase_search"])
                self.assertNotEqual(result["recommended_action"], "self_repair")

    async def test_invalid_search_metadata_cannot_expand_scope_or_trigger_regeneration(self):
        for manual in (
            self_manual(service_search=["인테리어 업체"]), self_manual(service_search=["철물점"]),
            self_manual(purchase_search=[{"item": "경첩", "store_types": ["철물점"]}]),
            self_manual(purchase_search=[{"item": "십자드라이버", "store_types": ["가나철물 강남점 3층"]}]),
            self_manual(purchase_search=[None, {}, {"item": ["bad"]}], service_search=None),
            self_manual(purchase_search=123, service_search={"untrusted": "지점"}),
            self_manual(purchase_search=[], service_search=["콘센트를 분해합니다 수리"]),
        ):
            with self.subTest(manual=manual), self.model_replies(
                side_effect=[ollama_response(diagnosis()), ollama_response(manual)],
            ) as post:
                report = await self.pipeline.for_market(DESCRIPTION)
                self.assertEqual(post.call_count, 2)
                self.assertEqual(report["recommended_action"], "self_repair")
                self.assertEqual(len(report["repair_steps"]), 4)
                self.assertEqual(report["service_search"], ["가구 손잡이 수리"])
                self.assertEqual([item["item"] for item in report["purchase_search"]], ["십자드라이버"])
                self.assertNotIn("강남점", str(report))

    async def test_aliases_merge_valid_stores_and_remove_empty_list_entries(self):
        manual = replacement_manual(
            parts=["배수 거름망", "", " 배수 거름망 ", None], tools=["", "손"],
            service_search=["", "철물점", "싱크대 배수 설비", "싱크대 배수 설비"],
            purchase_search=[
                {"item": "배수구거름망", "store_types": ["주방용품점", "비공개지점", "주방용품점"]},
                {"item": "배수  거름망", "store_types": ["생활용품점", None]},
                {"item": "배수 거름망 손잡이", "store_types": ["잡화점"]},
                {"item": "배수 거름망 10mm", "store_types": ["전문점"]},
            ],
        )
        manual["stop_conditions"] *= 2
        trace = AnalysisTrace(model="fixture")
        with self.model_replies(side_effect=[ollama_response(replacement_diagnosis()), ollama_response(manual)]) as post, \
                self.assertLogs("app.as_analysis", level="INFO") as logs:
            report = await self.pipeline.for_market("싱크대 거름망이 갈라졌어요.", trace=trace)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(trace.validation_failure_codes, [])
        self.assertEqual(trace.manual_status, "validated")
        self.assertEqual(report["purchase_search"], replacement_manual()["purchase_search"])
        self.assertEqual(report["stop_conditions"], replacement_manual()["stop_conditions"])
        self.assertEqual(report["parts"], ["배수 거름망"])
        self.assertEqual(len(trace.steps), len(report["repair_steps"]))
        self.assertIn("unmapped=2", str(logs.output))
        self.assertNotIn("비공개지점", str(logs.output))
        self.assertNotIn("배수 거름망", str(logs.output))

    async def test_professional_advice_keeps_only_matched_parts(self):
        diagnosed = diagnosis(assessment="complex", allowed_scope=[], preconditions=[])
        manual = complex_manual(purchase_search=[
            {"item": "레일", "store_types": ["철물점"]},
            {"item": "서랍레일", "store_types": ["가구 부속 전문점", "가정집"]},
            {"item": "수평계", "store_types": ["공구점"]},
        ])
        with self.model_replies(side_effect=[ollama_response(diagnosed), ollama_response(manual)]) as post:
            report = await self.pipeline.for_market("서랍 레일이 휘었고 서랍이 들어가지 않아요.")
        self.assertEqual(post.call_count, 2)
        self.assertEqual(report["recommended_action"], "complex")
        self.assertEqual(report["purchase_search"], complex_manual()["purchase_search"])

    async def test_ambiguous_aliases_and_other_components_do_not_match(self):
        from app.as_analysis.repair_validation import purchase_item

        allowed = ["가구 경첩", "가구 경첩 고정 나사", "방문 경첩"]
        self.assertEqual(purchase_item("가구 힌지", allowed), "가구 경첩")
        self.assertEqual(purchase_item("수납장경첩나사", allowed), "가구 경첩 고정 나사")
        self.assertIsNone(purchase_item("경첩", allowed))
        self.assertIsNone(purchase_item("방문 경첩 나사", allowed))
        self.assertIsNone(purchase_item("싱크대 힌지", [*allowed, "수납장 경첩"]))
        self.assertIsNone(purchase_item("규격 10mm", ["규격 12mm"]))

    async def test_replacement_requires_installation_and_retries_with_original_scope(self):
        manual = replacement_manual()
        manual["repair_steps"][3]["detail"] = "배수 거름망을 제품 설명서에 따라 새 제품으로 교체합니다."
        outputs = [ollama_response(replacement_diagnosis()), ollama_response(manual), ollama_response(replacement_manual())]
        trace = AnalysisTrace(model="fixture")
        with self.model_replies(side_effect=outputs) as post:
            report = await self.pipeline.for_market("싱크대 거름망이 갈라졌어요.", trace=trace)
        self.assertEqual(trace.validation_failure_codes, ["procedure_repair_missing"])
        self.assertEqual(trace.manual_status, "validated")
        self.assertEqual(report["recommended_action"], "self_repair")
        first, retry = [call.kwargs["json"] for call in post.call_args_list[1:]]
        self.assertEqual(first["format"], retry["format"])
        self.assertIn("장착 방법", retry["messages"][-1]["content"])
        self.assertNotIn(manual["repair_steps"][3]["detail"], str(report))

    async def test_correct_only_ambiguous_compatibility_step_and_revalidate(self):
        manual = replacement_manual(purchase_search=[])
        original = manual["repair_steps"][2]["detail"]
        manual["repair_steps"][2]["detail"] = "교체품의 연결 방식과 규격이 일치하는지 설명서와 비교합니다."
        trace = AnalysisTrace(model="fixture")
        replies = [replacement_diagnosis(), manual, {"status": "ok", "detail": original}]
        with self.model_replies(side_effect=list(map(ollama_response, replies))) as post:
            result = await self.pipeline.for_market("싱크대 거름망이 갈라졌어요.", trace=trace)
        self.assertEqual(trace.validation_failure_codes, ["scope_target_detail_mismatch"])
        self.assertEqual(post.call_args.kwargs["json"]["format"]["anyOf"][0]["required"], ["status", "detail"])
        self.assertEqual(trace.manual_status, "validated")
        self.assertIn(original, str(result["repair_steps"]))
        self.assertEqual(result["repairability"], "replacement_possible")
        self.assertTrue(result["purchase_search"])

    async def test_insufficient_authorization_prompts_for_observation_before_manual(self):
        incomplete = diagnosis(allowed_scope=[], preconditions=[])
        with self.model_replies(return_value=ollama_response(incomplete)) as post:
            report = await self.pipeline.for_market(DESCRIPTION)
        post.assert_called_once()
        self.assertEqual(report["recommended_action"], "needs_more_info")
        self.assertTrue(report["clarification"]["options"])
        self.assertFalse(report["repair_steps"])

    async def test_optional_metadata_does_not_hide_missing_safety_or_unsafe_steps(self):
        unsafe = replacement_manual(service_search=[], purchase_search=[{}])
        unsafe["repair_steps"][3]["detail"] += " 콘센트를 분해하고 배선을 연결합니다."
        for manual in (unsafe, replacement_manual(stop_conditions=["", " "]), replacement_manual(parts=[" "])):
            with self.subTest(manual=manual), self.model_replies(side_effect=[
                ollama_response(replacement_diagnosis()), ollama_response(manual), ollama_response(manual),
            ]) as post:
                report = await self.pipeline.for_market("싱크대 거름망이 갈라졌어요.")
                self.assertEqual(post.call_count, 3)
                self.assertEqual(report["recommended_action"], "expert_required")
                self.assertFalse(report["repair_steps"] or report["purchase_search"])
                self.assertNotIn("배선", str(report))

    async def test_danger_found_in_professional_advice_is_rejected(self):
        diagnosed = diagnosis(assessment="expert_required", hazards=["electrical"], allowed_scope=[], preconditions=[])
        unsafe = expert_manual(professional_checks=["콘센트를 분해하고 전선을 잘라 새 단자에 연결합니다."])
        outputs = [ollama_response(diagnosed), ollama_response(unsafe), ollama_response(expert_manual())]
        with self.model_replies(side_effect=outputs) as post:
            report = await self.pipeline.for_market("첨부한 실내 사진을 봐 주세요.", ("fixture-image",), source_image_count=1)
        self.assertEqual(post.call_count, 3)
        self.assertEqual(report["professional_checks"], expert_manual()["professional_checks"])

    async def test_safety_warning_can_mention_forbidden_work(self):
        warning = "전선이 보이면 작업을 중단하세요. 전선에 손을 대지 말고 전기 수리 업체에 문의하세요."
        outputs = [ollama_response(diagnosis()), ollama_response(self_manual(stop_conditions=[warning]))]
        with self.model_replies(side_effect=outputs) as post:
            report = await self.pipeline.for_market(DESCRIPTION, [])
        self.assertEqual(post.call_count, 2)
        self.assertEqual(report["stop_conditions"], [warning])

    async def test_empty_purchase_list_does_not_invalidate_corrected_replacement(self):
        outputs = [ollama_response(replacement_diagnosis()), ollama_response(replacement_manual(parts=[])),
                   ollama_response(replacement_manual(purchase_search=[]))]
        with self.model_replies(side_effect=outputs) as post, patch(
            "app.as_analysis.report.verified_item_store_types", return_value=(),
        ):
            report = await self.pipeline.for_market("싱크대 거름망이 갈라졌어요.", [])
        self.assertEqual(post.call_count, 3)
        self.assertEqual(report["recommended_action"], "self_repair")
        self.assertIn("확인할 필드: parts", post.call_args.kwargs["json"]["messages"][-1]["content"])
        self.assertEqual(report["parts"], ["배수 거름망"])
        self.assertTrue(report["repair_steps"])
        self.assertEqual(report["purchase_search"], [])

    async def test_two_invalid_manuals_preserve_replacement_diagnosis_for_referral(self):
        manual = replacement_manual()
        manual["repair_steps"][3]["detail"] = "배수 거름망을 손으로 잡고 기존 위치에 맞춰 천천히 장착합니다."
        outputs = [ollama_response({**replacement_diagnosis(), "assessment": "self_repair"}),
                   ollama_response(manual), ollama_response({"status": "cannot_generate"})]
        trace = AnalysisTrace(model="fixture")
        answer = {"question": "어느 부분이 갈라졌나요?", "value": "strainer", "label": "배수 거름망이에요"}
        with self.model_replies(side_effect=outputs) as post, self.assertLogs("app.as_analysis", level="INFO") as logs:
            report = await self.pipeline.for_market("싱크대 거름망이 갈라졌어요.", clarification_answer=answer, trace=trace)
        self.assertEqual(post.call_count, 3)
        self.assertEqual(trace.validation_failure_codes, ["procedure_repair_missing", "manual_unavailable"])
        self.assertEqual(trace.manual_status, "unavailable")
        self.assertFalse(trace.steps)
        self.assertIn("codes=procedure_repair_missing,manual_unavailable", str(logs.output))
        retry = post.call_args.kwargs["json"]["messages"][-1]["content"]
        self.assertIn("새 교체품", retry)
        self.assertIn("compatibility", retry)
        self.assertIn("검증하지 못했습니다", report["reason"])
        self.assertEqual(report["recommended_action"], "expert_required")
        self.assertEqual(report["possible_causes"], replacement_diagnosis()["possible_causes"])
        self.assertFalse(report["parts"])
        self.assertFalse(report["repair_steps"])
        self.assertTrue(report["safe_checks"])

    async def test_restricted_fallback_preserves_hazards_without_passive_check_offer(self):
        diagnosed = diagnosis(hazards=["electrical"])
        outputs = [ollama_response(diagnosed), ollama_response({}), ollama_response({})]
        with self.model_replies(side_effect=outputs):
            report = await self.pipeline.for_market(DESCRIPTION)
        self.assertEqual(report["recommended_action"], "expert_required")
        self.assertEqual(report["hazards"], ["electrical"])
        self.assertEqual(report["risk_level"], "high")
        self.assertTrue(report["safety_uncertain"])
        self.assertIn("위험", report["reason"])
        self.assertNotIn("검증하지 못했습니다", report["reason"])
        self.assertFalse(report["safe_checks"])
        self.assertFalse(report["repair_steps"])

    async def test_unsigned_bulb_type_cannot_authorize_work(self):
        answer = {"question": "전구가 교체형인가요?", "value": "replaceable_bulb", "label": "교체형입니다."}
        first = light_repair_manual("전구에 손을 대지 않고 느슨해 보이는지 외부에서 확인한 뒤 기록합니다.")
        second = light_repair_manual("전구를 기존 위치에 다시 장착해 보았는지 확인하고 점등하지 않는 증상을 기록합니다.")
        outputs = [ollama_response(light_repair_diagnosis()), ollama_response(first), ollama_response(second)]
        with self.model_replies(side_effect=outputs) as post:
            report = await self.pipeline.for_market("주방 전등이 안 켜져요.", clarification_answer=answer)
        post.assert_called_once()
        self.assertEqual(report["recommended_action"], "needs_more_info")
        self.assertNotEqual(report["clarification"]["question"], answer["question"])
        self.assertFalse(report["repair_steps"] or report["purchase_search"])

    async def test_unverified_media_manual_retains_diagnosis_and_removes_procedure(self):
        invalid = self_manual()
        invalid["repair_steps"][1]["detail"] = "서랍 손잡이 고정 나사를 십자드라이버로 반시계 방향으로 약간 조이세요."
        outputs = [ollama_response(diagnosis()), ollama_response(invalid), ollama_response(invalid)]
        with self.model_replies(side_effect=outputs) as post:
            report = await self.pipeline.for_market(DESCRIPTION, ("fixture-photo",), source_image_count=1)
        self.assertEqual(post.call_count, 3)
        self.assertEqual(report["recommended_action"], "expert_required")
        self.assertEqual(report["observations"], diagnosis()["observations"])
        self.assertFalse(report["repair_steps"])
        self.assertFalse(report["purchase_search"])
        self.assertIn("상세 작업은 현장 확인이 필요합니다.", report["limitations"])
