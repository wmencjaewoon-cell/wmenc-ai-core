import asyncio
import json
import unittest
from datetime import datetime
from time import time
from unittest.mock import patch
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx

from repair_fixtures import review_fixture

from app.as_analysis.reviewed_guides import ReviewedGuides
from app.config import Settings
from app.main import app
from app.web_limits import WebRequestLimiter
from test_image_search import image
from test_market_analysis_api import picture
from test_market_analysis_pipeline import DESCRIPTION, QUESTION, diagnosis, ollama_response, self_manual
from test_supabase_context import _ORIGIN, _PUBLISHABLE, _USER_A, _USER_B, bearer, token_for

BASE = "/api/v1/web"
ANALYZE = BASE + "/as/analyze"
IMAGES = BASE + "/search/images"
CHAT = BASE + "/chat"
CHAT_BODY = {
    "messages": [{"role": "user", "content": "안녕하세요."}], "stream": True,
    "web_search": "off", "image_search": "off", "product_search": "off",
}


class PausedChat(httpx.AsyncByteStream):
    def __init__(self):
        self.streaming = asyncio.Event()
        self.finish = asyncio.Event()

    async def __aiter__(self):
        yield b'{"model":"fixture","done":false,"message":{"role":"assistant","content":"Hello."}}\n'
        self.streaming.set()
        await self.finish.wait()
        yield b'{"model":"fixture","done":true,"done_reason":"stop","message":{"role":"assistant","content":""}}\n'


class WebAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        config = Settings(OLLAMA_BASE_URL="http://ollama.test", SEARXNG_BASE_URL="http://searx.test",
                          SUPABASE_ENABLED=True, SUPABASE_URL=_ORIGIN, SUPABASE_PUBLISHABLE_KEY=_PUBLISHABLE,
                          WM_AI_WEB_TEST_ENABLED=True, WM_AI_WEB_TEST_USER_IDS=_USER_A,
                          AS_IMAGE_TRUSTED_DOMAINS="maker.example.com")
        self.allowed, self.other = bearer(token_for(_USER_A)), bearer(token_for(_USER_B))
        self.auth_subjects = {self.allowed["Authorization"]: _USER_A, self.other["Authorization"]: _USER_B}
        self.anonymous_users = set()
        self.foreign_profile = False
        self.profile_filters = []
        self.auth_requests, self.model_requests, self.search_queries, self.nearby_requests = [], [], [], []
        self.responses = []
        http_class = httpx.AsyncClient

        def transport(**kwargs):
            host = httpx.URL(kwargs["base_url"]).host
            handler = {"ollama.test": self.ollama, "searx.test": self.searx, "wm-supabase.test": self.supabase}[host]
            return http_class(transport=httpx.MockTransport(handler), **kwargs)

        self.enterContext(patch("app.main.load_settings", return_value=config))
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=transport))
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.http = await self.enterAsyncContext(http_class(
            base_url="http://127.0.0.1", transport=httpx.ASGITransport(app=app),
        ))

    async def supabase(self, request):
        self.assertEqual(request.headers["apikey"], _PUBLISHABLE)
        self.assertNotIn("x-wmenc-ai-secret", request.headers)
        subject = self.auth_subjects.get(request.headers["Authorization"])
        if request.url.path == "/auth/v1/user":
            self.auth_requests.append(subject)
            if subject is None:
                return httpx.Response(401, json={"internal": "sensitive-auth-reply"})
            return httpx.Response(200, json={"id": subject, "app_metadata": {"role": "admin"},
                                             "is_anonymous": subject in self.anonymous_users})
        if request.url.path == "/rest/v1/profiles":
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.params["id"], f"eq.{subject}")
            self.profile_filters.append(request.url.params["id"])
            return httpx.Response(200, json=[{"id": _USER_A if self.foreign_profile else subject, "status": "active",
                                              "display_name": None, "role": "user", "user_type": "personal",
                                              "business_verified": False, "store_verification_status": "none"}])
        if request.url.path in {"/rest/v1/user_region_settings", "/rest/v1/user_regions"}:
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.params["user_id"], f"eq.{subject}")
            return httpx.Response(200, json=[])
        self.assertEqual((request.method, request.url.path, subject), ("POST", "/functions/v1/nearby-as-places", _USER_A))
        self.nearby_requests.append(json.loads(request.content))
        return httpx.Response(200, json={"internal": [], "external": [], "warning": "시험 응답"})

    async def ollama(self, request):
        self.assertEqual((request.method, request.url.path), ("POST", "/api/chat"))
        self.assertNotIn("authorization", request.headers)
        if review := review_fixture(self, request):
            return review
        self.model_requests.append(json.loads(request.content))
        response = self.responses.pop(0)
        return response if isinstance(response, httpx.Response) else httpx.Response(200, json=response)

    async def searx(self, request):
        query = request.url.params["q"]
        self.search_queries.append(query)
        self.assertEqual(request.url.params["categories"], "images")
        if "십자 드라이버" in query:
            return httpx.Response(200, json={"results": [image(1, title="십자 드라이버 공구 형태")]})
        if "서랍 손잡이 형태" == query:
            return httpx.Response(200, json={"results": [image(4, title="서랍 손잡이 전체 외형", url="https://maker.example.com/handle-overview")]})
        return httpx.Response(200, json={"results": [
            image(2, title="서랍 손잡이 고정 나사 조임", url="https://maker.example.com/handle"),
            image(3, title="서랍 손잡이 전선 분전반 작업", url="https://maker.example.com/unrelated"),
        ]})

    async def post_analysis(self, **body):
        return await self.http.post(ANALYZE, headers=self.allowed, json={"description": DESCRIPTION, **body})

    async def test_explicit_allowlist_and_legacy_secret_remain_separate(self):
        for headers, expected in (({}, 401), (self.other, 403), (bearer(token_for(_USER_A, key=b"invalid")), 401)):
            denied = await self.http.post(ANALYZE, headers=headers, json={"description": DESCRIPTION})
            self.assertEqual(denied.status_code, expected)
            self.assertNotIn("sensitive-auth-reply", denied.text)
        legacy = await self.http.post("/analyze-supabase/start", json={}, headers=self.allowed)
        self.assertEqual(legacy.status_code, 401)
        self.assertEqual(legacy.headers["x-wm-ai-backend"], "wmenc-ai-core")
        with patch.object(app.state.settings, "web_test_enabled", False):
            disabled = await self.post_analysis()
        self.assertEqual(disabled.status_code, 404)
        self.assertFalse(self.model_requests)

    async def test_allow_all_admits_project_accounts_and_keeps_auth_checks(self):
        with (patch.object(app.state.settings, "web_allow_all_users", True),
              patch.object(app.state.settings, "web_test_user_ids", frozenset())):
            permitted = ((self.allowed, "십자 드라이버 모양"), (self.other, "십자 드라이버 형태"))
            for headers, query in permitted:
                response = await self.http.get(IMAGES, headers=headers, params={"query": query})
                self.assertEqual(response.status_code, 200)
            before = len(self.auth_requests)
            for headers, code in (
                ({}, "auth_required"),
                (bearer(token_for(_USER_A, exp=int(time()) - 10)), "expired_access_token"),
                (bearer(token_for(_USER_A, iss="https://other-project.test/auth/v1")), "token_project_mismatch"),
            ):
                response = await self.http.get(IMAGES, headers=headers, params={"query": "십자 드라이버"})
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["error"]["code"], code)
            self.assertEqual(len(self.auth_requests), before)
            bad_signature = bearer(token_for(_USER_A, key=b"invalid"))
            response = await self.http.get(IMAGES, headers=bad_signature, params={"query": "십자 드라이버"})
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.json()["error"]["code"], "invalid_access_token")
            self.anonymous_users.add(_USER_B)
            response = await self.http.get(IMAGES, headers=self.other, params={"query": "십자 드라이버"})
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json()["error"]["code"], "auth_user_not_allowed")
            with patch.object(app.state.settings, "web_test_enabled", False):
                response = await self.http.get(IMAGES, headers=self.allowed, params={"query": "십자 드라이버"})
            self.assertEqual(response.status_code, 404)
        self.assertEqual(self.search_queries, ["십자 드라이버 모양", "십자 드라이버 형태"])

    async def test_allow_all_keeps_private_data_scoped_to_the_verified_user(self):
        endpoint = BASE + "/user/context"
        with patch.object(app.state.settings, "web_allow_all_users", True):
            for uid, headers in ((_USER_A, self.allowed), (_USER_B, self.other)):
                response = (await self.http.get(endpoint, headers=headers)).raise_for_status()
                self.assertEqual(response.json()["user_id"], uid)
            response = await self.http.get(endpoint, headers=self.other, params={"user_id": _USER_A})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(self.profile_filters, [f"eq.{_USER_A}", f"eq.{_USER_B}"])
            self.foreign_profile = True
            response = await self.http.get(endpoint, headers=self.other)
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json()["error"]["code"], "user_scope_violation")

    async def test_web_chat_clock_uses_verified_session_and_returns_direct_stream(self):
        body = {**CHAT_BODY, "messages": [{"role": "user", "content": "오늘 날짜 알려줘"}]}
        denied = await self.http.post(CHAT, json=body)
        self.assertEqual(denied.status_code, 401)
        with patch("app.system_context.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 10, tzinfo=ZoneInfo("Asia/Seoul"))
            response = (await self.http.post(CHAT, headers=self.allowed, json=body)).raise_for_status()
        delta, done = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(delta["content"], "오늘은 2026년 12월 10일 목요일입니다.")
        self.assertEqual(done["answer"], delta["content"])
        self.assertEqual(done["done_reason"], "system_time")
        self.assertEqual(self.auth_requests, [_USER_A])
        self.assertFalse(self.profile_filters)
        self.assertFalse(self.model_requests)
        self.assertFalse(self.search_queries)

    async def test_request_rate_uses_a_rolling_window_and_verified_user_id(self):
        limiter = WebRequestLimiter(max_concurrent=2, max_requests=2, window_seconds=60)
        rotated = bearer(token_for(_USER_A, jti="rotated-token"))
        self.auth_subjects[rotated["Authorization"]] = _USER_A
        query = {"query": "십자 드라이버"}
        rejected_query = {"query": "십자 드라이버 손잡이"}
        with (patch.object(app.state, "web_limits", limiter), patch.object(app.state.settings, "web_allow_all_users", True),
              patch("app.web_limits.monotonic", return_value=100.0) as clock):
            self.assertEqual((await self.http.get(IMAGES, headers=self.allowed, params=query)).status_code, 200)
            clock.return_value = 114.0
            # This handler uses the authorization dependency as an argument as well as at router level.
            self.assertEqual((await self.post_analysis(description="가스 냄새가 강하게 납니다.")).status_code, 200)
            rejected = await self.http.get(IMAGES, headers=rotated, params=rejected_query)
            self.assertEqual(rejected.status_code, 429)
            self.assertEqual(rejected.json()["error"]["code"], "web_rate_limited")
            self.assertEqual(rejected.headers["retry-after"], "46")
            self.assertEqual(rejected.headers["cache-control"], "no-store")
            self.assertEqual((await self.http.get(IMAGES, headers=self.other,
                                                  params={"query": "십자 드라이버 종류"})).status_code, 200)
            clock.return_value = 160.0
            self.assertEqual((await self.http.get(IMAGES, headers=self.allowed, params=query)).status_code, 200)
            rejected = await self.http.get(IMAGES, headers=self.allowed, params=rejected_query)
            self.assertEqual(rejected.status_code, 429)
            self.assertEqual(rejected.headers["retry-after"], "14")
        self.assertEqual(self.search_queries, ["십자 드라이버", "십자 드라이버 종류"])

    async def test_stream_holds_one_user_slot_and_shares_the_existing_model_limit(self):
        limiter = WebRequestLimiter(max_concurrent=1, max_requests=2, window_seconds=60)
        paused = PausedChat()
        self.responses = [httpx.Response(200, stream=paused)]
        query = {"query": "십자 드라이버"}
        with patch.object(app.state, "web_limits", limiter), patch.object(app.state.settings, "web_allow_all_users", True):
            running = asyncio.create_task(self.http.post(CHAT, headers=self.allowed, json=CHAT_BODY))
            try:
                await asyncio.wait_for(paused.streaming.wait(), timeout=2)
                rejected = await self.http.get(IMAGES, headers=self.allowed, params=query)
                self.assertEqual(rejected.status_code, 429)
                self.assertEqual(rejected.json()["error"]["code"], "web_user_busy")
                self.assertEqual((await self.http.get(IMAGES, headers=self.other, params=query)).status_code, 200)
                model_busy = await self.http.post(CHAT, headers=self.other, json=CHAT_BODY)
                self.assertEqual(model_busy.status_code, 429)
                self.assertEqual(model_busy.json()["error"]["code"], "chat_busy")
                self.assertEqual(len(self.model_requests), 1)
            finally:
                paused.finish.set()
                completed = await asyncio.wait_for(running, timeout=2)
            self.assertEqual(json.loads(completed.text.splitlines()[-1])["type"], "done")
            self.assertEqual((await self.http.get(IMAGES, headers=self.allowed, params=query)).status_code, 200)

    async def test_cancelled_stream_releases_user_and_model_slots(self):
        limiter = WebRequestLimiter(max_concurrent=1, max_requests=2, window_seconds=60)
        paused = PausedChat()
        self.responses = [httpx.Response(200, stream=paused), ollama_response("안녕하세요.")]
        with patch.object(app.state, "web_limits", limiter):
            running = asyncio.create_task(self.http.post(CHAT, headers=self.allowed, json=CHAT_BODY))
            try:
                await asyncio.wait_for(paused.streaming.wait(), timeout=2)
            finally:
                running.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(running, timeout=2)
            retried = await self.http.post(CHAT, headers=self.allowed, json={**CHAT_BODY, "stream": False})
            self.assertEqual(retried.status_code, 200)
            self.assertEqual(len(self.model_requests), 2)

    async def test_web_chat_keeps_ndjson_and_validates_token_once(self):
        chunks = [{"model": "fixture", "done": False, "message": {"role": "assistant", "content": "안녕하세요."}},
                  {"model": "fixture", "done": True, "done_reason": "stop", "message": {"role": "assistant", "content": ""}}]
        self.responses = [httpx.Response(200, text="\n".join(json.dumps(chunk) for chunk in chunks) + "\n")]
        response = await self.http.post(BASE + "/chat", headers=self.allowed, json={
            "messages": [{"role": "user", "content": "안녕하세요."}], "stream": True,
            "web_search": "off", "image_search": "off", "product_search": "off",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/x-ndjson", response.headers["content-type"])
        self.assertEqual(response.headers["cache-control"], "no-store")
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(self.auth_requests, [_USER_A])

    async def test_colloquial_light_failure_asks_before_generating_expert_advice(self):
        description = "주방에서 사용하는 led 전등이 나간거 같은데 어떻게 해야해?"
        for evidence in ([], ["전등이 나간거 같은데"]):
            with self.subTest(evidence=evidence):
                self.responses = [ollama_response(diagnosis(
                    issue_area="주방 LED 전등", problem_summary="LED 전등이 켜지지 않음",
                    possible_causes=["전원 공급 문제", "전등 자체 고장", "스위치 또는 콘센트 문제", "전선 연결 불량"],
                    assessment="safety_uncertain", safety_evidence=evidence, allowed_scope=[], preconditions=[],
                    guide_key=None,
                ))]
                first = (await self.post_analysis(description=description)).raise_for_status().json()
                self.assertEqual(first["status"], "needs_more_info")
                self.assertEqual(first["diagnostics"]["manual_status"], "not_requested")
                self.assertEqual(first["diagnostics"]["difficulty"], "unknown")
                self.assertFalse(first["steps"] or first["report"]["professional_checks"])
                self.assertFalse(first["report"]["service_search"])
                self.assertIn("single_light_failure", [item["value"] for item in first["clarification"]["options"]])
        warning = (await self.post_analysis(description=description + " 탄 냄새가 나요.")).raise_for_status().json()
        self.assertEqual(warning["status"], "emergency")
        self.assertIsNone(warning["clarification"])

    async def test_ambiguous_electrical_checklists_never_show_as_validated(self):
        from test_market_analysis_pipeline import expert_manual
        for check in ("전등 스위치 작동 여부 확인", "콘센트에 전원이 공급되는지 확인",
                      "전등 본체의 연결 상태 및 외관 이상 여부 확인"):
            with self.subTest(check=check):
                bad = expert_manual(professional_checks=[check])
                self.responses = [ollama_response(diagnosis(assessment="safety_uncertain", allowed_scope=[],
                                                            preconditions=[])),
                                  ollama_response(bad), ollama_response(bad)]
                result = (await self.post_analysis(description="첨부한 설비에 대한 분석 요청")).raise_for_status().json()
                self.assertEqual(result["status"], "limited")
                self.assertEqual(result["diagnostics"]["manual_status"], "unavailable")
                self.assertEqual(result["diagnostics"]["validation_failure_codes"], ["unsafe_procedure"] * 2)
                self.assertNotIn(check, str(result["report"]))

    async def test_lighting_steps_use_signed_scope_and_reviewed_guide_only(self):
        desc = "주방 LED 전등 고장"
        self.responses = [ollama_response(diagnosis(assessment="complex", allowed_scope=[], preconditions=[]))
                          for _ in range(6)]

        async def submit(card=None, value=None):
            selection = None
            if card:
                option = next(choice for choice in card["options"] if choice["value"] == value)
                selection = {"question_id": card["id"], "option_id": option["id"]}
            return (await self.post_analysis(description=desc, clarification_answer=selection,
                                             include_images=False)).raise_for_status().json()

        first = await submit()
        self.assertEqual(first["status"], "needs_more_info")
        self.assertIsNone(first["report"]["can_self_repair"])
        self.assertEqual(first["diagnostics"]["manual_status"], "not_requested")
        second = await submit(first["clarification"], "single_light_failure")
        self.assertIn("조명 종류", second["clarification"]["question"])
        integrated = await submit(second["clarification"], "integrated_led")
        self.assertEqual(integrated["report"]["recommended_action"], "expert_required")
        self.assertIn("컨버터", integrated["report"]["professional_checks"][0])
        self.assertFalse(integrated["steps"] or integrated["report"]["can_self_repair"])
        third = await submit(second["clarification"], "screw_bulb")
        self.assertIn("전원 차단", third["clarification"]["question"])
        blocked = await submit(third["clarification"], "bulb_access_blocked")
        self.assertFalse(blocked["steps"] or blocked["report"]["can_self_repair"])
        approved = await submit(third["clarification"], "bulb_conditions_confirmed")
        self.assertEqual(approved["diagnostics"]["manual_status"], "reviewed_guide")
        self.assertTrue(approved["report"]["can_self_repair"])
        self.assertEqual(approved["steps"][-1]["phase"], "verify")
        for field in ("service_search", "purchase_search", "possible_causes"):
            self.assertTrue(approved["report"][field])
        self.assertTrue(approved["tools"] and approved["parts"])

    async def test_unsafe_electrical_checks_cannot_be_silently_pruned_and_validated(self):
        from test_market_analysis_pipeline import complex_manual
        bad = complex_manual(safe_checks=["차단기를 다시 올려 보세요."])
        self.responses = [ollama_response(diagnosis(assessment="complex", allowed_scope=[], preconditions=[])),
                          ollama_response(bad), ollama_response(bad)]
        result = (await self.post_analysis(include_images=False)).raise_for_status().json()
        self.assertEqual(result["status"], "limited")
        self.assertEqual(result["diagnostics"]["manual_status"], "unavailable")
        self.assertEqual(result["diagnostics"]["validation_failure_codes"], ["unsafe_procedure"] * 2)
        self.assertFalse(result["steps"] or result["report"]["can_self_repair"])
        self.assertNotIn("차단기", str(result["report"]))

    async def test_non_lighting_history_is_bound_and_used_in_next_diagnosis(self):
        new = {"question": "언제부터 흔들렸나요?", "options": [
            {"value": "new", "label": "설치 직후부터"}, {"value": "old", "label": "한동안 사용한 후부터"}]}
        self.responses = [ollama_response(diagnosis(clarification=QUESTION)),
                          ollama_response(diagnosis(clarification=new)), ollama_response(diagnosis()),
                          ollama_response(self_manual())]
        data = (await self.post_analysis(include_images=False)).raise_for_status().json()
        for question in (QUESTION, new):
            card = data["clarification"]
            self.assertEqual(card["question"], question["question"])
            answer = {"question_id": card["id"], "option_id": card["options"][0]["id"]}
            data = (await self.post_analysis(clarification_answer=answer, include_images=False)).raise_for_status().json()
        self.assertIn("이전 선택: 네", self.model_requests[-2]["messages"][-1]["content"])
        self.assertEqual(data["report"]["recommended_action"], "self_repair")
        self.assertEqual(data["steps"][-1]["phase"], "verify")

    async def test_observations_precede_unconfirmed_replacement_across_turns(self):
        description = "세면대 배수 불량이에요."
        assumed = diagnosis(issue_area="세면대", assessment="self_replace",
                            problem_summary="거름망을 제거한 후 물이 새고 있어요.",
                            allowed_scope=[{"target": "배수 거름망", "operation": "replace"}],
                            preconditions=["거름망이 손으로 분리되는지 확인합니다."],
                            possible_causes=["배수 거름망 손상 때문에 누수가 생겼습니다."])
        self.responses = [ollama_response(assumed)] * 3
        selection = None
        for choice in ("slow_flow", "clear_inlet", "one_fixture"):
            result = (await self.post_analysis(description=description, include_images=False,
                                               clarification_answer=selection)).raise_for_status().json()
            self.assertEqual(result["status"], "needs_more_info")
            self.assertEqual(result["diagnostics"]["manual_status"], "not_requested")
            self.assertNotIn("거름망", str(result["report"]))
            self.assertNotIn("누수", str(result["report"]))
            card = result["clarification"]
            option = next(item for item in card["options"] if item["value"] == choice)
            selection = {"question_id": card["id"], "option_id": option["id"]}
        self.assertEqual(len(self.model_requests), 3)
        data = json.loads(self.model_requests[-1]["messages"][-1]["content"].splitlines()[0])
        self.assertIn("천천히", data["previous_clarifications"][0]["label"])
        self.assertIn("없었어요", data["clarification_answer"]["label"])

    async def test_followup_choice_is_bound_to_user_and_input(self):
        self.responses = [ollama_response(diagnosis(clarification=QUESTION)), ollama_response(diagnosis()),
                          ollama_response(self_manual())]
        initial = (await self.post_analysis(include_images=False)).raise_for_status().json()
        self.assertEqual(initial["status"], "needs_more_info")
        card = initial["clarification"]
        selection = {"question_id": card["id"], "option_id": card["options"][0]["id"]}
        wrong = await self.post_analysis(description=DESCRIPTION + " 새 증상", clarification_answer=selection)
        self.assertEqual(wrong.status_code, 422)
        with patch.object(app.state.settings, "web_test_user_ids", frozenset({UUID(_USER_A), UUID(_USER_B)})):
            cross = await self.http.post(ANALYZE, json={"description": DESCRIPTION, "clarification_answer": selection},
                                         headers=self.other)
        self.assertEqual(cross.status_code, 422)
        final = (await self.post_analysis(clarification_answer=selection, include_images=False)).raise_for_status().json()
        self.assertEqual(final["report"]["recommended_action"], "self_repair")
        self.assertEqual(final["mode"], "web_test")
        self.assertIsNone(final["clarification"])
        self.assertEqual(len(self.model_requests), 3)
        self.assertFalse(app.state.analysis_jobs._active)

    async def test_media_route_checks_auth_before_parsing_and_reuses_media_pipeline(self):
        uri = BASE + "/as/analyze-media"
        files = [("files", ("local.jpg", picture(), "image/jpeg")), ("files", ("local.mp4", b"video", "video/mp4"))]
        body = {"payload": json.dumps({"description": DESCRIPTION, "include_images": False})}
        with patch("app.web_api.MultiPartParser") as parser:
            self.assertEqual((await self.http.post(uri, data=body, files=files)).status_code, 401)
        parser.assert_not_called()
        self.responses = [ollama_response(diagnosis(clarification=QUESTION))]
        with patch("app.as_analysis.analyzer.extract_video_frames", return_value=[picture()]) as video:
            result = (await self.http.post(uri, data=body, files=files, headers=self.allowed)).raise_for_status().json()
        video.assert_called_once()
        self.assertEqual(result["status"], "needs_more_info")
        self.assertEqual(len(self.model_requests[0]["messages"][-1]["images"]), 2)
        self.assertEqual(self.model_requests[0]["options"]["num_ctx"], 8192)

    async def test_scoped_synonym_images_and_verified_tool_purchase(self):
        manual = self_manual(purchase_search=[])
        step = manual["repair_steps"][1]
        step.update(target="cabinet_handle", detail=step["detail"].replace("서랍 손잡이", "서랍장 손잡이"))
        self.responses = [ollama_response(diagnosis()), ollama_response(manual)]
        self.responses[0].update(prompt_eval_count=250, eval_count=35)
        self.responses[1].update(prompt_eval_count=200, eval_count=40)
        result = (await self.post_analysis()).raise_for_status().json()
        self.assertEqual(result["diagnostics"]["input_tokens"], 555)
        self.assertEqual(result["diagnostics"]["output_tokens"], 115)
        self.assertEqual(result["diagnostics"]["difficulty"], "easy")
        labels = {entry["kind"] for entry in result["images"]}
        self.assertTrue({"target", "tool", "repair_step"}.issubset(labels))
        self.assertEqual(result["report"]["purchase_search"][0]["item"], "십자드라이버")
        steps = {step["step_id"]: step["image_ids"] for step in result["steps"]}
        self.assertEqual(len(steps), len(result["steps"]))
        for entry in result["images"]:
            self.assertEqual(entry["verification_status"], "metadata_matched")
            self.assertNotIn("unrelated", entry["source_url"])
            self.assertTrue(all(entry["id"] in steps[step_id] for step_id in entry["related_step_ids"]))
        self.assertTrue(result["tools"][0]["image_ids"])

    async def test_reviewed_guide_and_before_after_image_take_precedence(self):
        app.state.analysis.guides = ReviewedGuides.model_validate({"guides": [{
            "id": "fixture-handle", "target_id": "cabinet_handle", "operation": "adjust", "status": "published",
            "reviewed_at": "2026-12-01", "source": "internal", "applicability": ["안쪽 나사가 풀려"],
            "manual": self_manual(), "images": [{
                "kind": "before_after", "phase": "repair", "step_number": 2, "description": "조임 전후 참고",
                "image_url": "https://assets.example.com/guide.jpg", "source_url": "https://guide.example.com/handle",
            }],
        }]})
        self.responses = [ollama_response(diagnosis())]
        result = (await self.post_analysis()).raise_for_status().json()
        self.assertEqual(result["diagnostics"]["manual_status"], "reviewed_guide")
        self.assertEqual(result["diagnostics"]["guide_id"], "fixture-handle")
        self.assertEqual(len(self.model_requests), 1)
        self.assertEqual(result["images"][0]["verification_status"], "reviewed")
        self.assertEqual(result["images"][0]["kind"], "before_after")

    async def test_failed_manual_withholds_difficulty_and_keeps_professional_search(self):
        manual = self_manual()
        manual["repair_steps"][1].update(target="cabinet_hinge", detail="가구 경첩의 나사를 십자드라이버로 조입니다.")
        self.responses = [ollama_response(diagnosis()), ollama_response(manual), ollama_response(manual)]
        result = (await self.post_analysis()).raise_for_status().json()
        self.assertEqual(result["status"], "limited")
        self.assertEqual(result["diagnostics"]["difficulty"], "unknown")
        self.assertEqual(result["diagnostics"]["manual_status"], "unavailable")
        self.assertEqual(result["diagnostics"]["validation_failure_codes"], ["scope_unapproved_target"] * 2)
        self.assertEqual(result["report"]["recommended_action"], "expert_required")
        self.assertIn("가구 손잡이 수리", result["report"]["service_search"])
        self.assertIsNone(result["report"]["can_self_repair"])
        self.assertIn("검증하지 못했습니다", result["report"]["reason"])
        self.assertTrue(result["report"]["possible_causes"])
        self.assertFalse(result["steps"] or result["images"] or self.search_queries)

    async def test_hazard_never_attaches_images_or_runs_image_search(self):
        result = (await self.post_analysis(description="가스 냄새가 강하게 납니다.")).raise_for_status().json()
        self.assertEqual(result["status"], "emergency")
        self.assertFalse(result["images"] or result["steps"] or self.model_requests or self.search_queries)

    async def test_nearby_uses_only_existing_record_ids_and_same_bearer(self):
        body = {"analysis_id": str(UUID(int=10)), "home_id": str(UUID(int=11))}
        result = await self.http.post(BASE + "/as/nearby", headers=self.allowed, json=body)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.nearby_requests, [body])
        extra = await self.http.post(BASE + "/as/nearby", headers=self.allowed, json={**body, "latitude": 37.1})
        self.assertEqual(extra.status_code, 422)
        self.assertEqual(self.nearby_requests, [body])
