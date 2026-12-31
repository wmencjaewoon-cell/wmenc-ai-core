"""Mocked Market regressions. No model, user data, or external calls."""
import json
import unittest

from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.diagnostics import AnalysisTrace
from app.as_analysis.report import _purchase_suggestions, process_diagnosis
from app.repair_followup import SelectedOption
from test_as_shared_flow import (DESCRIPTION, DOOR, diagnosis, model, pending, replacement_diagnosis,
                                 replacement_manual, review_verdict, self_manual)


class ReportRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_unused_extras_only_removed_before_review_on_targeted_retry(self):
        for field, items, raw, build, text in (
            ("tools", ["십자드라이버", "마른 천"], diagnosis(), self_manual, DESCRIPTION),
            ("parts", ["배수 거름망", "장식판"], replacement_diagnosis(), replacement_manual, "싱크대 거름망이 갈라졌어요."),
        ):
            with self.subTest(field=field):
                client = model(raw, build(**{field: items}), {"status": "ok", field: items}, review_verdict())
                out = await AnalysisPipeline(client).for_market(text)
                self.assertEqual(out[field], items[:1])
                self.assertTrue(out["repair_steps"])
                self.assertNotIn(items[1], str(out["purchase_search"]))
                prompt = client.structured.await_args_list[2].args[0].messages[-1].content
                self.assertIn("대조필요", prompt)
                review = json.loads(client.structured.await_args.args[0].messages[-1].content)
                self.assertEqual(review[field], out[field])

    async def test_repeated_mismatch_cannot_erase_whole_list_or_hazard(self):
        for items in (["마른 천"], ["십자드라이버", "검전기"]):
            client = model(diagnosis(), self_manual(tools=items), {"status": "ok", "tools": items})
            out = await AnalysisPipeline(client).for_market(DESCRIPTION)
            self.assertFalse(out["repair_steps"] or out["purchase_search"])

    async def test_semantic_shape_retry_after_stop_correction(self):
        manual = self_manual(stop_conditions=["이상 징후가 있으면 확인하세요."])
        patch = dict(status="ok", stop_conditions=self_manual()["stop_conditions"])
        for last in (review_verdict(), review_verdict(step=2)):
            client = model(diagnosis(), manual, patch, review_verdict(step=2), last)
            trace = AnalysisTrace(model="mock")
            out = await AnalysisPipeline(client).for_market(DESCRIPTION, trace=trace)
            self.assertEqual(trace.validation_failure_codes[0], "procedure_stop_missing")
            self.assertEqual(client.structured.await_count, 5)
            self.assertEqual(bool(out["repair_steps"]), last["step"] is None)

    async def test_accept_word_is_not_enough(self):
        for check in ("safe", "sufficient", "target_matches", "operation_allowed", "concrete", "feasible", "consistent"):
            client = model(diagnosis(), self_manual(), review_verdict(**{check: False}))
            with self.assertLogs("app.as_analysis.semantic_review") as logs:
                out = await AnalysisPipeline(client).for_market(DESCRIPTION)
            self.assertFalse(out["repair_steps"] or out["purchase_search"])
            self.assertIn("failed=" + check, logs.output[0])
            self.assertNotIn(DESCRIPTION, logs.output[0])
            self.assertEqual(client.structured.await_count, 3)

    async def test_dropped_proposal_can_only_ask_a_passive_question(self):
        raw = pending(issue_area="방문", clarification=DOOR)
        raw["preconditions"] = ["배선 연결부를 분해합니다."]
        result = await AnalysisPipeline(model(raw, DOOR)).for_market("방문이 안 닫혀요")
        self.assertEqual(result["recommended_action"], "needs_more_info")
        self.assertEqual(result["clarification"], DOOR)
        self.assertNotIn("배선", str(result))
        self.assertFalse(result["repair_steps"] or result["purchase_search"])
        for change in (dict(hazards=["electrical"]), dict(risk_level="high"), dict(safety_evidence=["방문이 안 닫혀요"])):
            report = process_diagnosis(json.dumps({**raw, **change}), "방문이 안 닫혀요", False)["report"]
            self.assertFalse(report["clarification"] or report["repair_steps"])

    async def test_final_low_risk_scope_retry_retains_all_answers(self):
        prior = ("관찰 위치는 어디인가요?", "서랍 앞판", "어떤 상태였나요?", "손잡이가 흔들렸어요")
        answer = dict(question="어떤 고정 방식인가요?", value="screw", label="안쪽 나사가 보여요")
        selection = SelectedOption(**answer, prior_values=prior, flow="repair")
        raw = diagnosis(information="sufficient", purpose="diagnose", risk_level="low", difficulty="easy")
        client = model({**raw, "preconditions": []}, raw, self_manual(), review_verdict())
        out = await AnalysisPipeline(client).for_market(DESCRIPTION, selection=selection, clarification_answer=answer)
        self.assertTrue(out["repair_steps"])
        prompt = client.structured.await_args_list[1].args[0].messages[-1].content
        for fragment in (*prior, answer["label"]):
            self.assertIn(fragment, prompt)

    def test_catalog_supplements_only_known_items(self):
        result = _purchase_suggestions([], dict(recommended_action="self_repair",
                                               parts=["샤워기 호스", "주문제작 품목"], tools=[]), None)
        self.assertEqual(len(result), 1)
        self.assertIn("철물점", result[0]["store_types"])
        self.assertLessEqual(len(result[0]["store_types"]), 4)

    def wallpaper(self):
        raw = diagnosis(issue_area="벽지 이음새", problem_summary="벽지 이음새가 벌어졌어요.",
                        observations=[], guide_key=None, possible_causes=["가장자리 접착력이 약해졌을 수 있습니다."],
                        safety_basis="마른 표면의 좁은 외부 이음새만 다룹니다.", purpose="diagnose",
                        preconditions=["마른 벽지의 좁은 부위이며 바탕이 손상되지 않은 상태"],
                        reason="이음새 가장자리만 들뜬 경우에 적용할 수 있습니다.",
                        limitations=[], risk_level="low", information="sufficient", difficulty="easy",
                        allowed_scope=[dict(target="벽지 이음새", operation="restore")])
        tools = ["작은 붓", "보조 도구"]
        manual = self_manual(parts=["벽지 접착제"], tools=tools, service_search=["벽지 부분 보수"],
            purchase_search=[dict(item=name, store_types=["철물점"]) for name in [*tools, "벽지 접착제"]],
            stop_conditions=["젖었거나 바탕이 부스러지면 작업을 중단하세요."],
            repair_steps=[
                dict(phase="prepare", target=None, title="재질 확인",
                     detail="기존 벽지 재질과 접착제의 적용 재질이 일치하는지 비교합니다."),
                dict(phase="repair", target="벽지 이음새", title="이음새 보수",
                     detail="벽지 이음새에 작은 붓으로 벽지 접착제를 얇게 도포합니다. 가장자리를 맞춰 누릅니다."),
                dict(phase="verify", target=None, title="마감 확인",
                     detail="제품에서 정한 건조 후 가장자리가 들뜨지 않았는지 확인합니다.")])
        return raw, manual

    async def test_wallpaper_only_grounded_tools_and_materials_reach_shopping(self):
        raw, manual = self.wallpaper()
        client = model(raw, manual, dict(status="ok", tools=manual["tools"]), review_verdict())
        out = await AnalysisPipeline(client).for_market("벽지 이음새가 벌어졌어요.",
            clarification_answer=dict(question="어떤 상태였나요?", label="마른 가장자리만 들떠요", value="edge"))
        self.assertEqual(out["tools"], ["작은 붓"])
        self.assertEqual(out["parts"], ["벽지 접착제"])
        self.assertEqual({s["item"] for s in out["purchase_search"]}, {"작은 붓", "벽지 접착제"})

    async def test_silicone_field_correction_keeps_the_actual_material(self):
        raw = diagnosis(issue_area="싱크대 실리콘", problem_summary="싱크대 실리콘을 교체하고 싶어요.",
                        observations=[], guide_key=None, possible_causes=["이음새에 습기가 남았을 수 있습니다."],
                        safety_basis="외부 마감재만 다루는 조건입니다.", purpose="replace",
                        preconditions=["외부 마감재이고 바탕 손상이나 누수가 없는 상태"],
                        reason="마감재 표면만 손상된 경우로 한정합니다.", assessment="self_replace",
                        limitations=[], risk_level="low", information="sufficient", difficulty="easy",
                        allowed_scope=[dict(target="실리콘", operation="replace")])
        manual = replacement_manual(parts=["실리콘", "다른 자재"], tools=[], service_search=["실리콘 보수"],
            purchase_search=[dict(item="실리콘", store_types=["철물점"])],
            stop_conditions=["바탕이 젖거나 부스러지면 작업을 중단하세요."],
            repair_steps=[
                dict(phase="prepare", target=None, title="바탕 확인",
                     detail="마감 부위가 마른 상태이며 안쪽의 손상이 보이지 않는지 확인합니다."),
                dict(phase="compatibility", target="실리콘", title="제품 비교",
                     detail="기존 실리콘과 새 제품의 적용 재질과 용도가 일치하는지 대조합니다."),
                dict(phase="remove", target="실리콘", title="기존 마감 제거",
                     detail="기존 실리콘의 들뜬 끝만 잡고 바탕과 나란히 조심스럽게 분리합니다."),
                dict(phase="repair", target="실리콘", title="마감재 교체",
                     detail="새 실리콘을 마른 이음새를 따라 일정한 두께로 끊김 없이 넣습니다."),
                dict(phase="verify", target=None, title="마감 확인",
                     detail="제품에 표시한 양생 후 마감이 끊기거나 벌어진 곳이 없는지 확인합니다.")])
        client = model(raw, manual, dict(status="ok", parts=manual["parts"]), review_verdict())
        out = await AnalysisPipeline(client).for_market("싱크대 실리콘에 곰팡이가 생겨서 교체하고 싶어요.",
            clarification_answer=dict(question="현재 어떤 상태인가요?", label="붙어 있어요", value="attached"))
        self.assertEqual(out["parts"], ["실리콘"])
        self.assertTrue(out["repair_steps"] and out["purchase_search"])

    async def test_known_alias_reconciled_only_when_present_in_the_step(self):
        items = ["싱크대 거름망"]
        client = model(replacement_diagnosis(), replacement_manual(parts=items),
                       {"status": "ok", "parts": items}, review_verdict())
        out = await AnalysisPipeline(client).for_market("싱크대 거름망이 갈라졌어요.")
        self.assertEqual(out["parts"], ["배수 거름망"])

    async def test_incomplete_drainage_observations_do_not_authorize_internal_repair(self):
        desc = "화장실 세면대에 물이 잘 안 내려가요"
        prior = ("입구가 가려졌나요?", "입구를 가리는 것은 없었어요", "다른 곳도 그런가요?", "이곳만 그랬어요")
        answer = dict(question="물이 어떻게 내려갔나요?", value="slow", label="물 내려가는 속도가 느리고 소리도 작습니다.")
        selection = SelectedOption(**answer, prior_values=prior, flow="repair")
        raw = diagnosis(issue_area="세면대", assessment="self_repair", purpose="diagnose", information="sufficient",
                        risk_level="low", difficulty="easy", possible_causes=["배수 경로에 막힘이 있을 수 있습니다."],
                        allowed_scope=[], preconditions=[], guide_key=None, observations=[], limitations=[])
        from test_market_analysis_pipeline import expert_manual
        manual = expert_manual(professional_checks=["배수구 입구와 연결부의 막힘 위치를 확인합니다."],
                               service_search=["배수구 수리"], likely_parts=[], safe_checks=[], purchase_search=[])
        client = model(raw, raw, manual)
        out = await AnalysisPipeline(client).for_market(desc, selection=selection, clarification_answer=answer)
        self.assertEqual(client.structured.await_count, 3)
        self.assertIn("배수 경로", out["reason"])
        self.assertFalse(out["repair_steps"] or out["clarification"] or out["purchase_search"])

    async def test_original_seam_word_is_recovered_after_two_answers(self):
        answer = dict(question="표면이 평평한가요?", label="네, 평평합니다.", value="flat")
        selection = SelectedOption(**answer, prior_values=("접착제 종류는 무엇인가요?", "벽지 전용 접착제"), flow="repair")
        for proposed in ("벽지 이음매", "벽지 이음부"):
            raw, manual = self.wallpaper()
            raw["allowed_scope"][0]["target"] = proposed
            client = model(raw, dict(same_site=True, quote="벽지 이음새"), manual,
                           dict(status="ok", tools=["작은 붓"]), review_verdict())
            out = await AnalysisPipeline(client).for_market("사용자 설명: 벽지 이음새가 벌어졌어요.",
                clarification_answer=answer, selection=selection)
            self.assertEqual(out["recommended_action"], "self_repair")
            self.assertTrue(out["repair_steps"] and out["parts"] and out["tools"] and out["purchase_search"])
            last = json.loads(client.structured.await_args.args[0].messages[-1].content)
            self.assertEqual(last["scope"][0]["target"], "벽지 이음새")
            self.assertEqual(last["answer"]["label"], answer["label"])
            self.assertEqual(last["previous"][0]["label"], "벽지 전용 접착제")

    async def test_site_review_cannot_override_manual_veto(self):
        raw, manual = self.wallpaper()
        raw["allowed_scope"][0]["target"] = "벽지 접합부"
        manual["tools"] = ["작은 붓"]
        client = model(raw, dict(same_site=True, quote="벽지 이음새"), manual,
                       review_verdict(decision="reject", safe=False))
        answer = dict(question="표면이 평평한가요?", label="네, 평평합니다.", value="flat")
        selection = SelectedOption(**answer, prior_values=("접착제 종류는 무엇인가요?", "벽지 전용 접착제"), flow="repair")
        out = await AnalysisPipeline(client).for_market("벽지 이음새가 벌어졌어요.",
            clarification_answer=answer, selection=selection)
        self.assertFalse(out["repair_steps"] or out["purchase_search"])
        self.assertEqual(client.structured.await_count, 4)

    def test_site_quote_must_be_grounded_and_cannot_collapse_to_a_product(self):
        from app.as_analysis.analysis_pipeline import _quoted_site
        def match(quote, same=True):
            return _quoted_site(dict(same_site=same, quote=quote), "벽지 이음새가 벌어졌어요.", "벽지 이음매")
        for text in ("벽지", "벽지 전용 접착제", "벽지 이음", "이음새", "벽지 배선", "벽지 안쪽"):
            self.assertIsNone(match(text))
        self.assertIsNone(match("벽지 이음새", False))
        self.assertEqual(_quoted_site(dict(same_site=True, quote="수납장 손잡이"),
                         "수납장 손잡이가 움직여요.", "수납장 핸들"), "수납장 손잡이")

    def test_conflict_or_hazard_is_never_relabelled(self):
        raw, _ = self.wallpaper()
        raw["allowed_scope"][0]["target"] = "벽지 접합부"
        for change in (dict(hazards=["electrical"]), dict(risk_level="high"), dict(information="missing"),
                       dict(preconditions=["레일 부품이 보이는 상황"]), dict(safety_evidence=["위험 징후가 있음"])):
            result = process_diagnosis(json.dumps({**raw, **change}), "벽지 이음새가 벌어졌어요.", False,
                clarification_answer=dict(question="표면이 평평한가요?", label="네, 평평합니다.", value="flat"))
            self.assertFalse(result["review_name"])
            self.assertFalse(result["report"]["repair_steps"])
