import io
import unittest
from contextlib import redirect_stdout

import httpx

from app.as_analysis.market import MarketProject
from app.config import Settings
from scripts.check_deployment import Checks, check_public_route, verify_callback

PROJECT = "https://project-fixture.supabase.co"
CALLBACK = "/functions/v1/complete-as-ai-analysis"
START = "/analyze-supabase/start"


class DeploymentCheckTests(unittest.TestCase):
    def test_callback_uses_only_configured_project_and_never_reports_the_secret_or_body(self):
        settings = Settings(SUPABASE_URL=PROJECT, AS_AI_CALLBACK_URL=PROJECT + CALLBACK,
                            AS_AI_CALLBACK_SECRET="fixture-secret")

        def handler(request):
            self.assertEqual(str(request.url), PROJECT + CALLBACK)
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.headers["X-WMENC-AI-SECRET"], "fixture-secret")
            self.assertEqual(request.content, b"{}")
            return httpx.Response(400, json={"error": "분석, 사용자 또는 lease 번호가 올바르지 않습니다."})

        output = io.StringIO()
        checks = Checks()
        with httpx.Client(transport=httpx.MockTransport(handler)) as client, redirect_stdout(output):
            verify_callback(checks, client, MarketProject.from_settings(settings), settings)
            self.assertFalse(checks.failed)
            mismatched = Settings(SUPABASE_URL=PROJECT, AS_AI_CALLBACK_URL="https://other.test" + CALLBACK,
                                  AS_AI_CALLBACK_SECRET="fixture-secret")
            verify_callback(checks, client, MarketProject.from_settings(mismatched), mismatched)
            self.assertTrue(checks.failed)
        self.assertIn("PASS Supabase 콜백 인증 (HTTP 400)", output.getvalue())
        self.assertNotIn("fixture-secret", output.getvalue())
        self.assertNotIn("분석, 사용자 또는 lease", output.getvalue())

    def test_public_route_requires_core_marker_and_blocks_malformed_chat(self):
        cases = (
            ({"X-WM-AI-Backend": "wmenc-ai-core"}, 404, False),
            ({}, 404, True),
            ({"X-WM-AI-Backend": "wmenc-ai-core"}, 422, True),
        )
        for headers, chat_status, expected_failure in cases:
            with self.subTest(marked=bool(headers), chat_status=chat_status):
                def handler(request):
                    self.assertNotIn("X-WMENC-AI-SECRET", request.headers)
                    self.assertNotIn("Authorization", request.headers)
                    if request.url.path == START:
                        self.assertEqual(request.content, b"{}")
                        return httpx.Response(401, json={"detail": "AI 서버 인증에 실패했습니다."}, headers=headers)
                    if request.url.path == "/api/v1/chat":
                        self.assertEqual(request.content, b"{}")
                        return httpx.Response(chat_status)
                    return httpx.Response(404)

                checks = Checks()
                with (httpx.Client(transport=httpx.MockTransport(handler)) as client,
                      redirect_stdout(io.StringIO())):
                    check_public_route(checks, client, "https://new-worker.test")
                self.assertEqual(checks.failed, expected_failure)
