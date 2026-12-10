import json
import unittest
from unittest.mock import patch
from uuid import UUID

import httpx

from app.as_analysis.reviewed_guides import ReviewedGuides
from app.config import Settings
from app.main import app
from test_image_search import image
from test_market_analysis_api import picture
from test_market_analysis_pipeline import DESCRIPTION, QUESTION, diagnosis, ollama_response, self_manual
from test_supabase_context import _ORIGIN, _PUBLISHABLE, _USER_A, _USER_B, bearer, token_for

BASE = "/api/v1/web"
ANALYZE = BASE + "/as/analyze"


class WebAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        config = Settings(OLLAMA_BASE_URL="http://ollama.test", SEARXNG_BASE_URL="http://searx.test",
                          SUPABASE_ENABLED=True, SUPABASE_URL=_ORIGIN, SUPABASE_PUBLISHABLE_KEY=_PUBLISHABLE,
                          WM_AI_WEB_TEST_ENABLED=True, WM_AI_WEB_TEST_USER_IDS=_USER_A,
                          AS_IMAGE_TRUSTED_DOMAINS="maker.example.com")
        self.allowed, self.other = bearer(token_for(_USER_A)), bearer(token_for(_USER_B))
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
        user = {_USER_A: self.allowed, _USER_B: self.other}
        subject = next((uid for uid, headers in user.items() if headers["Authorization"] == request.headers["Authorization"]), None)
        if request.url.path == "/auth/v1/user":
            self.auth_requests.append(subject)
            if subject is None:
                return httpx.Response(401, json={"internal": "sensitive-auth-reply"})
            return httpx.Response(200, json={"id": subject, "app_metadata": {"role": "admin"}})
        self.assertEqual((request.method, request.url.path, subject), ("POST", "/functions/v1/nearby-as-places", _USER_A))
        self.nearby_requests.append(json.loads(request.content))
        return httpx.Response(200, json={"internal": [], "external": [], "warning": "시험 응답"})

    async def ollama(self, request):
        self.assertEqual((request.method, request.url.path), ("POST", "/api/chat"))
        self.assertNotIn("authorization", request.headers)
        self.model_requests.append(json.loads(request.content))
        response = self.responses.pop(0)
        return response if isinstance(response, httpx.Response) else httpx.Response(200, json=response)

    async def searx(self, request):
        query = request.url.params["q"]
        self.search_queries.append(query)
        self.assertEqual(request.url.params["categories"], "images")
        if "십자 드라이버" in query:
            return httpx.Response(200, json={"results": [image(1, title="십자 드라이버 공구 형태")]})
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
        self.assertEqual(result["diagnostics"]["input_tokens"], 450)
        self.assertEqual(result["diagnostics"]["output_tokens"], 75)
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

    async def test_failed_manual_retains_low_difficulty_and_professional_search(self):
        manual = self_manual()
        manual["repair_steps"][1].update(target="cabinet_hinge", detail="가구 경첩의 나사를 십자드라이버로 조입니다.")
        self.responses = [ollama_response(diagnosis()), ollama_response(manual), ollama_response(manual)]
        result = (await self.post_analysis()).raise_for_status().json()
        self.assertEqual(result["status"], "limited")
        self.assertEqual(result["diagnostics"]["difficulty"], "easy")
        self.assertEqual(result["diagnostics"]["manual_status"], "unavailable")
        self.assertEqual(result["diagnostics"]["validation_failure_codes"], ["scope_unapproved_target"] * 2)
        self.assertEqual(result["report"]["recommended_action"], "expert_required")
        self.assertIn("가구 손잡이 수리", result["report"]["service_search"])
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
