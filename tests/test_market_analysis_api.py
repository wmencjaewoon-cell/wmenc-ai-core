import asyncio
import io
import json
import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID

import httpx

from repair_fixtures import review_fixture
from PIL import Image
from pydantic import SecretStr

from app.as_analysis.callback_client import CallbackClient
from app.config import Settings
from app.main import app
from test_market_analysis_pipeline import ANSWER, DESCRIPTION, QUESTION, REPORT_FIELDS, diagnosis, ollama_response, self_manual

PROJECT = "https://market-fixture.test"
CALLBACK_PATH = "/functions/v1/complete-as-ai-analysis"
START = "/analyze-supabase/start"
HEADERS = {"X-WMENC-AI-SECRET": "fixture-backend-secret"}
OWNER = "f78483b0-eb65-4a2e-9d07-dea93d39d754"
ANALYSIS = "03966876-2958-4de0-a2d8-baca32f4beb5"
LEASE = "dccb9895-b185-45a0-b8d2-5b10ed822ff2"


def picture() -> bytes:
    with io.BytesIO() as output:
        Image.new("RGB", (24, 16), "white").save(output, format="JPEG")
        return output.getvalue()


class MarketAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.settings = Settings(
            OLLAMA_BASE_URL="http://ollama-fixture.test", OLLAMA_CHAT_TIMEOUT_SECONDS=5,
            SUPABASE_URL=PROJECT, AI_BACKEND_SECRET=HEADERS["X-WMENC-AI-SECRET"],
            AS_AI_CALLBACK_URL=PROJECT + CALLBACK_PATH, AS_AI_CALLBACK_SECRET="fixture-callback-secret",
            AS_AI_MAX_PENDING_JOBS=1,
        )
        self.payloads = []
        self.callbacks = []
        self.download_requests = []
        self.downloads = {}
        self.responses = []
        self.model_started = asyncio.Event()
        self.model_wait = asyncio.Event()
        self.model_wait.set()
        self.callback_ready = asyncio.Event()
        client_class = httpx.AsyncClient

        def factory(**kwargs):
            host = httpx.URL(kwargs["base_url"]).host
            handlers = {"ollama-fixture.test": self.ollama, "market-fixture.test": self.cloud}
            return client_class(transport=httpx.MockTransport(handlers[host]), **kwargs)

        self.enterContext(patch("app.main.load_settings", return_value=self.settings))
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=factory))
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.http = await self.enterAsyncContext(client_class(
            base_url="http://127.0.0.1", transport=httpx.ASGITransport(app=app),
        ))

    async def ollama(self, req):
        self.assertEqual(req.url.path, "/api/chat")
        self.assertNotIn("authorization", req.headers)
        self.assertNotIn("x-wmenc-ai-secret", req.headers)
        if review := review_fixture(self, req):
            return review
        self.payloads.append(json.loads(req.content))
        self.model_started.set()
        await asyncio.wait_for(self.model_wait.wait(), 2)
        return httpx.Response(200, json=self.responses.pop(0))

    async def cloud(self, req):
        if req.method == "GET":
            self.download_requests.append(req)
            self.assertNotIn("x-wmenc-ai-secret", req.headers)
            return httpx.Response(200, content=self.downloads[req.url.path])
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.url.path, CALLBACK_PATH)
        self.assertEqual(req.headers["x-wmenc-ai-secret"], "fixture-callback-secret")
        data = json.loads(req.content)
        self.callbacks.append(data)
        self.callback_ready.set()
        return httpx.Response(200, json={data["status"]: True})

    def job(self, **overrides):
        return {"analysis_id": ANALYSIS, "lease_id": LEASE, "user_id": OWNER, "description": DESCRIPTION,
                "categories": ["간단 AS"], "symptoms": ["손잡이 흔들림"], "media": [],
                "model": "untrusted-alternate-model", "home_context": {"region": "fixture-private-home"}, **overrides}

    def media(self, content: bytes, name: str, mime: str) -> dict:
        path = f"/storage/v1/object/sign/as-analysis-media/{OWNER}/{ANALYSIS}/{name}"
        self.downloads[path] = content
        return {"url": PROJECT + path + "?token=fixture-signed-token", "mime_type": mime, "bytes": len(content),
                "duration_seconds": 3 if mime.startswith("video/") else None}

    async def await_callback(self):
        await asyncio.wait_for(self.callback_ready.wait(), 2)
        tasks = tuple(app.state.analysis_jobs._active.values())
        await asyncio.wait_for(asyncio.gather(*tasks), 2)
        return self.callbacks[-1]

    async def test_signed_media_clarification_and_completion_match_market_contract(self):
        media = [self.media(picture(), "0.jpg", "image/jpeg"), self.media(b"fixture-video", "1.mp4", "video/mp4")]
        self.responses.extend([ollama_response(diagnosis(clarification=QUESTION, difficulty="moderate",
                                                         information="sufficient")), ollama_response(self_manual())])
        job = self.job(media=media, clarification_answer=ANSWER)
        with patch("app.as_analysis.analyzer.extract_video_frames", return_value=[picture(), picture()]) as frames:
            with self.assertLogs("httpx", level="INFO") as records:
                response = await self.http.post(START, json=job, headers=HEADERS)
                callback = await self.await_callback()
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {"accepted": True, "analysis_id": ANALYSIS, "status": "processing"})
        frames.assert_called_once_with(b"fixture-video", max_frames=7)
        self.assertEqual(len(self.download_requests), 2)
        self.assertNotIn("fixture-signed-token", "\n".join(records.output))
        first, second = self.payloads
        self.assertEqual(first["model"], self.settings.ollama_model)
        self.assertEqual(second["model"], self.settings.ollama_model)
        self.assertEqual(len(first["messages"][-1]["images"]), 3)
        self.assertEqual(first["options"]["num_ctx"], 8192)
        model_input = json.loads(first["messages"][-1]["content"].splitlines()[0])
        self.assertEqual(model_input["visual_media_order"], ["사진 1", "영상 1, 프레임 1", "영상 1, 프레임 2"])
        self.assertEqual(model_input["clarification_answer"], {"question": ANSWER["question"], "label": ANSWER["label"]})
        self.assertNotIn("images", second["messages"][-1])
        self.assertNotIn("fixture-private-home", json.dumps(self.payloads))
        self.assertEqual({key: callback[key] for key in ("user_id", "analysis_id", "lease_id")},
                         {"user_id": OWNER, "analysis_id": ANALYSIS, "lease_id": LEASE})
        self.assertEqual(callback["status"], "completed")
        self.assertEqual(callback["presentation"], {
            "difficulty": "moderate", "manual_status": "validated", "information": "sufficient",
        })
        self.assertEqual(set(callback["raw_result"]), REPORT_FIELDS)
        self.assertEqual(callback["raw_result"]["purchase_search"], self_manual()["purchase_search"])
        self.assertEqual(callback["raw_result"]["service_search"], self_manual()["service_search"])

    async def test_duplicate_in_flight_and_completed_lease_do_not_use_extra_generation(self):
        self.model_wait.clear()
        self.responses.append(ollama_response(diagnosis(clarification=QUESTION)))
        payload = self.job()
        response = await self.http.post(START, json=payload, headers=HEADERS)
        self.assertEqual(response.status_code, 202)
        await asyncio.wait_for(self.model_started.wait(), 2)
        self.assertFalse(self.callbacks)
        duplicate = await self.http.post(START, json=payload, headers=HEADERS)
        self.assertEqual(duplicate.status_code, 202)
        conflicts = await self.http.post(START, headers=HEADERS, json=self.job(lease_id=str(UUID(int=1))))
        self.assertEqual(conflicts.status_code, 409)
        full = await self.http.post(START, headers=HEADERS, json=self.job(analysis_id=str(UUID(int=2))))
        self.assertEqual(full.status_code, 429)
        chat = await self.http.post("/api/v1/chat", json={"messages": [{"role": "user", "content": "안녕하세요."}],
                                                         "web_search": "off", "image_search": "off"})
        self.assertEqual(chat.status_code, 429)
        self.model_wait.set()
        self.assertEqual((await self.await_callback())["status"], "completed")
        repeated = await self.http.post(START, json=payload, headers=HEADERS)
        self.assertEqual(repeated.status_code, 202)
        self.assertEqual(len(self.payloads), 1)
        self.assertEqual(len(self.callbacks), 1)

    async def test_bad_auth_and_mismatched_signed_attachment_are_rejected_before_download(self):
        body = self.job(media=[self.media(picture(), "0.jpg", "image/jpeg")])
        self.assertEqual((await self.http.post(START, json=body)).status_code, 401)
        self.assertEqual((await self.http.post(START, json=body, headers=[*HEADERS.items(), *HEADERS.items()])).status_code, 401)
        for old, new in ((PROJECT, "https://unrelated.test"), (OWNER, str(UUID(int=6))),
                         (ANALYSIS, str(UUID(int=7))), ("/sign/", "/public/"), ("0.jpg", "0.mp4")):
            with self.subTest(replace=old):
                candidate = {**body, "media": [{**body["media"][0], "url": body["media"][0]["url"].replace(old, new)}]}
                rejected = await self.http.post(START, headers=HEADERS, json=candidate)
                self.assertEqual(rejected.status_code, 400)
                self.assertNotIn("fixture-signed-token", rejected.text)
        self.assertFalse(self.download_requests)
        self.assertFalse(self.payloads)

    async def test_deployment_probes_distinguish_auth_from_validation_without_creating_a_job(self):
        denied = await self.http.post(START, json={})
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.headers["x-wm-ai-backend"], "wmenc-ai-core")
        self.assertEqual(denied.headers["cache-control"], "no-store")
        self.assertEqual(denied.json(), {"detail": "AI 서버 인증에 실패했습니다."})
        malformed = await self.http.post(START, json={}, headers=HEADERS)
        self.assertEqual(malformed.status_code, 422)
        self.assertFalse(app.state.analysis_jobs._active)
        self.assertFalse(self.payloads)
        self.assertFalse(self.callbacks)

    async def test_bad_download_size_sends_failure_for_same_lease(self):
        media = self.media(picture(), "0.jpg", "image/jpeg")
        media["bytes"] -= 1
        response = await self.http.post(START, json=self.job(media=[media]), headers=HEADERS)
        self.assertEqual(response.status_code, 202)
        callback = await self.await_callback()
        self.assertEqual({key: callback[key] for key in ("analysis_id", "lease_id", "user_id", "status")},
                         {"analysis_id": ANALYSIS, "lease_id": LEASE, "user_id": OWNER, "status": "failed"})
        self.assertIn("크기가", callback["error_message"])
        self.assertNotIn("raw_result", callback)
        self.assertFalse(self.payloads)

    async def test_analysis_deadline_sends_failure_for_same_lease_and_releases_capacity(self):
        async def keep_waiting(*args, **kwargs):
            await asyncio.Event().wait()

        worker = app.state.analysis_jobs
        with (patch.object(worker, "analyze", side_effect=keep_waiting),
              patch("app.as_analysis.analysis_job._JOB_TIMEOUT", 0.02)):
            response = await self.http.post(START, json=self.job(), headers=HEADERS)
            self.assertEqual(response.status_code, 202)
            callback = await self.await_callback()
        self.assertEqual(callback, {"analysis_id": ANALYSIS, "lease_id": LEASE, "user_id": OWNER,
                                    "status": "failed", "error_message": "AI 분석 시간이 너무 오래 걸렸습니다."})
        self.assertFalse(worker._active)

    async def test_manual_deadline_delivers_completed_diagnosis_before_job_timeout(self):
        ollama = app.state.ollama
        generate = ollama.structured

        async def stall_manual(*args, **kwargs):
            if "assessment" not in kwargs["output_format"].get("properties", {}):
                await asyncio.Event().wait()
            return await generate(*args, **kwargs)

        self.responses.append(ollama_response(diagnosis()))
        with (patch.object(ollama, "structured", side_effect=stall_manual),
              patch("app.as_analysis.analysis_job._JOB_TIMEOUT", 0.8),
              patch("app.as_analysis.analysis_job._FINALIZE_RESERVE_SECONDS", 0.75)):
            response = await self.http.post(START, json=self.job(), headers=HEADERS)
            self.assertEqual(response.status_code, 202)
            callback = await self.await_callback()
        self.assertEqual(callback["status"], "completed")
        self.assertEqual(callback["lease_id"], LEASE)
        self.assertEqual(callback["raw_result"]["problem_summary"], diagnosis()["problem_summary"])
        self.assertEqual(callback["raw_result"]["recommended_action"], "expert_required")
        self.assertFalse(callback["raw_result"]["repair_steps"])

    async def test_followup_logs_lifecycle_and_metrics_without_private_input_or_model_text(self):
        diagnosed = ollama_response(diagnosis())
        diagnosed.update(prompt_eval_count=300, eval_count=90)
        rejected = ollama_response({"status": "ok", "private-model-property": "private-model-value"},
                                   done_reason="private-stop-string")
        self.responses.extend([diagnosed, rejected, rejected])
        answer = {**ANSWER, "question": "추가 점검 private-question", "label": "응답 private-answer"}
        payload = self.job(description=f"{DESCRIPTION} private-customer-text", clarification_answer=answer)
        with self.assertLogs("app.as_analysis", level="INFO") as records:
            response = await self.http.post(START, json=payload, headers=HEADERS)
            self.assertEqual(response.status_code, 202)
            callback = await self.await_callback()
        log = "\n".join(records.output)
        for event in ("accepted", "model_start", "model_done", "diagnosis_done", "manual_attempt",
                      "validation_rejected", "manual_fallback", "analysis_done", "callback_done"):
            self.assertIn(f"A/S {event} analysis_id={ANALYSIS}", log)
        self.assertIn("clarification_received=True", log)
        self.assertIn("clarification_included=True", log)
        self.assertIn("prompt_eval_count=300 eval_count=90 done_reason=stop", log)
        self.assertIn("done_reason=other", log)
        self.assertIn("stage=manual attempt=2 code=manual_schema_invalid", log)
        self.assertIn("analysis_status=completed delivery=accepted", log)
        for private in (*HEADERS.values(), OWNER, LEASE, "private-customer-text", "private-question", "private-answer",
                        "private-model-property", "private-model-value", "private-stop-string", "fixture-callback-secret"):
            self.assertNotIn(private, log)
        self.assertEqual(callback["status"], "completed")
        self.assertEqual(set(callback["raw_result"]), REPORT_FIELDS)
        self.assertIsNone(callback["raw_result"]["clarification"])
        self.assertEqual(callback["raw_result"]["possible_causes"], diagnosis()["possible_causes"])

    async def test_existing_local_form_returns_safe_referral_when_text_manual_fails_validation(self):
        self.responses.extend([ollama_response(diagnosis()), *[ollama_response({"status": "ok"})] * 2])
        response = await self.http.post("/analyze-text", data={"description": DESCRIPTION})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {"success", "input", "report"})
        self.assertEqual(response.json()["report"]["recommended_action"], "expert_required")
        self.assertFalse(response.json()["report"]["repair_steps"])

    async def test_market_job_waits_for_the_live_chat_slot(self):
        self.model_wait.clear()
        self.responses.extend([
            {"model": self.settings.ollama_model, "message": {"role": "assistant", "content": "안녕하세요."}, "done": True},
            ollama_response(diagnosis(clarification=QUESTION)),
        ])
        chat = asyncio.create_task(self.http.post("/api/v1/chat", json={
            "messages": [{"role": "user", "content": "안녕하세요."}], "web_search": "off", "image_search": "off",
        }))
        await asyncio.wait_for(self.model_started.wait(), 2)
        response = await self.http.post(START, json=self.job(), headers=HEADERS)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(len(self.payloads), 1)
        self.model_wait.set()
        self.assertEqual((await chat).status_code, 200)
        self.assertEqual((await self.await_callback())["status"], "completed")
        self.assertEqual(len(self.payloads), 2)

    async def test_local_upload_sync_and_protected_safety_result(self):
        self.responses.extend([ollama_response(diagnosis(clarification=QUESTION))] * 2)
        photo = await self.http.post("/analyze-image", data={"description": DESCRIPTION},
                                     files={"image": ("fixture.jpg", picture(), "image/jpeg")})
        self.assertEqual(photo.raise_for_status().json()["input"]["image_count"], 1)
        self.assertEqual(photo.json()["report"]["clarification"], QUESTION)
        sync = await self.http.post("/analyze-supabase", json=self.job(), headers=HEADERS)
        self.assertEqual(sync.raise_for_status().json()["analysis_image_count"], 0)
        self.assertEqual(sync.json()["result"]["clarification"], QUESTION)
        safe = await self.http.post(START, json=self.job(description="가스 냄새가 강하게 나요."), headers=HEADERS)
        self.assertEqual(safe.status_code, 202)
        result = (await self.await_callback())["raw_result"]
        self.assertEqual(result["recommended_action"], "emergency")
        self.assertEqual(result["repair_steps"], [])
        self.assertEqual(result["purchase_search"], [])
        self.assertEqual(len(self.payloads), 2)

    async def test_retryable_callback_is_replayed_without_model_inference(self):
        self.responses.append(ollama_response(diagnosis(clarification=QUESTION)))
        worker = app.state.analysis_jobs
        deliver = AsyncMock(side_effect=["retryable", "accepted"])
        with patch.object(worker.callback, "send", deliver):
            for _ in range(2):
                response = await self.http.post(START, json=self.job(), headers=HEADERS)
                self.assertEqual(response.status_code, 202)
                await asyncio.wait_for(asyncio.gather(*tuple(worker._active.values())), 2)
        self.assertEqual(len(self.payloads), 1)
        self.assertEqual(deliver.await_count, 2)
        self.assertEqual(deliver.await_args_list[0].args, deliver.await_args_list[1].args)


class CallbackDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_uses_edge_acknowledgements_and_retries_transient_errors(self):
        responses = iter([httpx.Response(503), httpx.Response(200, json={"completed": True, "duplicate": True}),
                          httpx.Response(200, json={"completed": False, "failed": True})])
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: next(responses))) as client:
            callback = CallbackClient(client, PROJECT + CALLBACK_PATH, SecretStr("fixture-callback-secret"))
            with patch("app.as_analysis.callback_client.asyncio.sleep", AsyncMock()):
                self.assertEqual(await callback.send({"status": "completed"}), "accepted")
                self.assertEqual(await callback.send({"status": "completed"}), "rejected")
