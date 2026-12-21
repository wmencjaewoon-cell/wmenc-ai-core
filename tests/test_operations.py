import base64
import io
import json
import logging
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from pydantic import SecretStr

from app.__main__ import logging_config
from app.operations import OperationsFormatter, RequestMetadataMiddleware
from scripts.check_deployment import Checks
from scripts.check_web_operations import CHAT, CONTEXT, check_public, check_session, check_stream


class RequestMetadataTests(unittest.IsolatedAsyncioTestCase):
    async def test_streaming_logs_only_route_template_and_transport_status(self) -> None:
        app = FastAPI()
        app.add_middleware(RequestMetadataMiddleware)

        @app.get("/notes/{note_id}")
        def endpoint() -> StreamingResponse:
            return StreamingResponse(iter([b"private response", b"\n"]))

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            with self.assertLogs("app.operations", "INFO") as captured:
                response = await client.get("/notes/private-path?token=private-query", headers={"Authorization": "Bearer secret"})
                failed = await client.get("/missing/private-path")
        self.assertEqual((response.status_code, response.content, failed.status_code), (200, b"private response\n", 404))
        self.assertIn("route=/notes/{note_id} status=200 delivery=sent", captured.output[0])
        self.assertIn("route=unmatched status=404", captured.output[1])
        self.assertNotIn("private", "\n".join(captured.output))
        self.assertNotIn("secret", "\n".join(captured.output))

    def test_traceback_message_is_removed_from_production_logs(self) -> None:
        with TemporaryDirectory() as tmp:
            config = logging_config(Path(tmp))
        self.assertEqual(config["handlers"]["operations_file"]["backupCount"], 5)
        self.assertEqual(config["loggers"]["httpx"]["handlers"], ["discard"])
        try:
            raise ValueError("private attachment URL")
        except ValueError:
            record = logging.LogRecord("uvicorn.error", logging.ERROR, "source.py", 1, "private input", (), sys.exc_info())
        rendered = OperationsFormatter().format(record)
        self.assertEqual(rendered, "exception_type=ValueError")


class WebOperationsTests(unittest.TestCase):
    _PRIVATE = {"Cache-Control": "no-store", "Vary": "Authorization"}

    def test_site_probe_rejects_swagger_and_accepts_same_spa_shell(self) -> None:
        def serve(request: httpx.Request) -> httpx.Response:
            if request.url.path in {CONTEXT, CHAT}:
                code = "invalid_access_token" if "Authorization" in request.headers else "auth_required"
                return httpx.Response(401, headers=self._PRIVATE, json={"error": {"code": code}})
            if request.url.path in {"/", "/docs", "/health"}:
                body = "<html>Swagger UI</html>" if request.url.path == "/docs" else "<html>WM AI</html>"
                return httpx.Response(200, headers={"Content-Type": "text/html"}, text=body)
            return httpx.Response(404)

        checks, output = Checks(), io.StringIO()
        with httpx.Client(base_url="https://wm-ai.test", transport=httpx.MockTransport(serve)) as client, redirect_stdout(output):
            check_public(checks, client, site=True)
        self.assertTrue(checks.failed)
        self.assertIn("PASS 내부 경로 차단 /health", output.getvalue())
        self.assertIn("FAIL 내부 경로 차단 /docs", output.getvalue())

    def test_session_probe_never_generates_after_context_for_a_different_user(self) -> None:
        subject = "00000000-0000-4000-8000-000000000001"
        other = "00000000-0000-4000-8000-000000000002"
        claims = base64.urlsafe_b64encode(json.dumps({"sub": subject}).encode()).decode().rstrip("=")
        token = SecretStr(f"header.{claims}.signature")

        def serve(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, CONTEXT)
            return httpx.Response(200, headers=self._PRIVATE, json={"user_id": other, "company_access": "unverified"})

        checks, output = Checks(), io.StringIO()
        with httpx.Client(base_url="https://wm-ai.test", transport=httpx.MockTransport(serve)) as client, redirect_stdout(output):
            check_session(checks, client, token)
        self.assertTrue(checks.failed)
        self.assertNotIn(other, output.getvalue())

    def test_stream_probe_fails_incomplete_or_truncated_response_without_printing_text(self) -> None:
        complete = '{"type":"done","answer":"privacy marker","completion_status":"complete","done_reason":"stop","model":"test"}\n'
        for terminal in (complete, complete.replace('"complete"', '"incomplete"'), ""):
            with self.subTest(terminal_present=bool(terminal), complete=terminal == complete):
                def serve(_: httpx.Request) -> httpx.Response:
                    return httpx.Response(200, headers={**self._PRIVATE, "Content-Type": "application/x-ndjson"},
                                          text='{"type":"delta","content":"privacy marker"}\n' + terminal)

                checks, output = Checks(), io.StringIO()
                with httpx.Client(base_url="https://wm-ai.test", transport=httpx.MockTransport(serve)) as client, redirect_stdout(output):
                    check_stream(checks, client, {"Authorization": "Bearer private-token"})
                self.assertEqual(checks.failed, terminal != complete)
                self.assertNotIn("privacy marker", output.getvalue())
                self.assertNotIn("private-token", output.getvalue())
