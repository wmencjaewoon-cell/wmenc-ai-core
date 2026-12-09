import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

import httpx
from pydantic import SecretStr

from app.user_schema import UserContextResponse
from scripts.verify_supabase_accounts import (
    Account, CheckError, PRIVATE_COLUMNS, Results, auth_failure, auth_payload, configured_project, password_token, verify_rls,
)


class AccountVerifierTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.accounts = tuple(
            Account(alias, SecretStr(f"fixture-token-{alias}"), UserContextResponse(user_id=UUID(int=index)))
            for index, alias in enumerate(("A", "B"), 1)
        )
        self.requests = []
        self.responses = {}
        self.results = Results()
        self.enterContext(redirect_stdout(io.StringIO()))
        self.clients = tuple([
            await self.enterAsyncContext(httpx.AsyncClient(base_url="https://fixture.supabase.co",
                                         transport=httpx.MockTransport(self.handle))) for _ in self.accounts
        ])

    def handle(self, request: httpx.Request) -> httpx.Response:
        actor = next(account for account in self.accounts if request.headers["Authorization"] == account.headers["Authorization"])
        owner = next(account for account in self.accounts if request.url.params["user_id"] == f"eq.{account.own.user_id}")
        table = request.url.path.rsplit("/", 1)[1]
        self.assertTrue(request.url.path.startswith("/rest/v1/"))
        self.assertEqual(request.method, "HEAD")
        self.assertEqual(request.headers["Prefer"], "count=exact")
        self.assertEqual(request.url.params["limit"], "1")
        self.assertEqual(request.url.params["select"], PRIVATE_COLUMNS[table])
        operation = (table, actor.alias, owner.alias)
        self.requests.append(operation)
        code, row_range = self.responses.get(operation, (200, "0-0/1" if actor == owner else "*/0"))
        return httpx.Response(code, headers={"Content-Range": row_range}, content=b"unused fixture payload")

    def decision(self, name: str):
        return next(item for item in self.results.items if item["check"] == name)["status"]

    async def test_checks_own_rows_first_and_accepts_empty_or_explicitly_denied_cross_read(self):
        self.responses["user_regions", "A", "B"] = (403, "")
        await verify_rls(self.clients, self.accounts, self.results)
        self.assertEqual(self.requests[:4], [("user_regions", "A", "A"), ("user_regions", "B", "B"),
                                            ("user_regions", "A", "B"), ("user_regions", "B", "A")])
        self.assertTrue(all(item["status"] == "pass" for item in self.results.items))

    async def test_missing_owner_fixture_and_unavailable_actor_baseline_never_pass(self):
        self.responses["user_regions", "B", "B"] = (200, "*/0")
        self.responses["user_region_settings", "B", "B"] = (401, "")
        await verify_rls(self.clients, self.accounts, self.results)
        self.assertNotIn(("user_regions", "A", "B"), self.requests)
        self.assertEqual(self.decision("user_regions.A_cannot_read_B"), "inconclusive")
        self.assertEqual(self.decision("user_regions.B_cannot_read_A"), "pass")
        self.assertNotIn(("user_region_settings", "B", "A"), self.requests)
        self.assertEqual(self.decision("user_region_settings.B_cannot_read_A"), "inconclusive")

    async def test_visible_cross_rows_fail_and_inconclusive_responses_are_not_counted_as_denials(self):
        self.responses.update({("user_regions", "A", "B"): (206, "0-0/2"),
                               ("user_regions", "B", "A"): (401, ""),
                               ("user_region_settings", "A", "B"): (200, "*/*"),
                               ("user_region_settings", "B", "A"): (200, "0-0/0")})
        await verify_rls(self.clients, self.accounts, self.results)
        self.assertEqual(self.decision("user_regions.A_cannot_read_B"), "fail")
        self.assertEqual(self.decision("user_regions.B_cannot_read_A"), "inconclusive")
        self.assertEqual(self.decision("user_region_settings.A_cannot_read_B"), "inconclusive")
        self.assertEqual(self.decision("user_region_settings.B_cannot_read_A"), "inconclusive")
        with TemporaryDirectory() as directory:
            report = Path(directory) / "report.json"
            self.assertEqual(self.results.save(report), 1)
            text = report.read_text(encoding="utf-8")
            self.assertEqual(json.loads(text)["status"], "fail")
            self.assertEqual(report.stat().st_mode & 0o777, 0o600)
            for account in self.accounts:
                self.assertNotIn(str(account.own.user_id), text)
                self.assertNotIn(account.token.get_secret_value(), text)
            self.assertNotIn("unused fixture payload", text)

    async def test_runner_accepts_only_https_hosted_project_and_unprivileged_key(self):
        with TemporaryDirectory() as directory:
            env = Path(directory) / ".env"
            for origin, key in (("https://example.com", "sb_publishable_fixture"),
                                ("https://fixture.supabase.co", "sb_secret_fixture")):
                env.write_text(f"EXPO_PUBLIC_SUPABASE_URL={origin}\nEXPO_PUBLIC_SUPABASE_PUBLISHABLE_KEY={key}\n")
                with self.assertRaises(CheckError):
                    configured_project(env)
            env.write_text("EXPO_PUBLIC_SUPABASE_URL=https://fixture.supabase.co\n"
                           "EXPO_PUBLIC_SUPABASE_PUBLISHABLE_KEY=sb_publishable_fixture\n")
            settings, origin, _ = configured_project(env)
            self.assertTrue(settings.supabase_enabled)
            self.assertEqual(origin, "https://fixture.supabase.co")


class PasswordDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def test_app_password_request_trims_both_values_and_reports_only_safe_fields(self):
        email = "fixture-account@example.test"
        password = "fixture-private-password"
        public_key = "sb_publishable_fixture_diagnostic_key"
        access_token = "fixture-private-access-token"
        refresh_token = "fixture-private-refresh-token"
        sensitive = (email, password, public_key, access_token, refresh_token)

        def handle(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.path, "/auth/v1/token")
            self.assertEqual(dict(request.url.params), {"grant_type": "password"})
            self.assertEqual(request.headers["apikey"], public_key)
            self.assertEqual(request.headers["Authorization"], f"Bearer {public_key}")
            self.assertEqual(request.headers["X-Supabase-Api-Version"], "2024-01-01")
            self.assertEqual(json.loads(request.content), {"email": email, "password": password, "gotrue_meta_security": {}})
            return httpx.Response(400, headers={"X-Supabase-Api-Version": "2024-01-01"}, json={
                "code": "invalid_credentials", "message": " ".join(sensitive),
                "access_token": access_token, "refresh_token": refresh_token,
            })

        results = Results()
        out = io.StringIO()
        async with httpx.AsyncClient(base_url="https://fixture.supabase.co", headers={"apikey": public_key},
                                     transport=httpx.MockTransport(handle)) as cloud:
            with patch("scripts.verify_supabase_accounts.hidden", side_effect=[f"\ufeff{email}\u00a0", f"\t{password}\u2003"]):
                with redirect_stdout(out):
                    self.assertIsNone(await password_token("A", cloud, results))
        self.assertEqual(results.items[0]["error_code"], "invalid_credentials")
        self.assertEqual(results.items[0]["http"], 400)
        self.assertIn("HTTP 400  error_code=invalid_credentials", out.getvalue())
        with TemporaryDirectory() as directory:
            report = Path(directory) / "result.json"
            self.assertEqual(results.save(report), 1)
            report_text = report.read_text(encoding="utf-8")
        for value in sensitive:
            self.assertNotIn(value, out.getvalue() + report_text)

    async def test_reports_supported_legacy_body_and_header_codes_without_raw_messages(self):
        responses = (
            (httpx.Response(400, json={"code": 400, "error_code": "email_not_confirmed"}), "email_not_confirmed"),
            (httpx.Response(429, headers={"X-Sb-Error-Code": "over_request_rate_limit"}, text="gateway response"),
             "over_request_rate_limit"),
        )
        for response, expected in responses:
            with self.subTest(code=expected):
                self.assertEqual(auth_failure(response, auth_payload(response))["error_code"], expected)

    async def test_omits_potential_secrets_in_unknown_codes_and_malformed_payloads(self):
        untrusted = "fixture-private-key-not-an-auth-code"
        cases = (
            (httpx.Response(400, json={"code": untrusted, "error_code": untrusted, "msg": untrusted},
                            headers={"X-Sb-Error-Code": untrusted}), "unrecognized_auth_error_code"),
            (httpx.Response(502, text=untrusted), "auth_error_code_missing"),
            (httpx.Response(400, json=[untrusted]), "auth_error_code_missing"),
        )
        for response, expected in cases:
            with self.subTest(reason=expected):
                fields = auth_failure(response, auth_payload(response))
                self.assertEqual(fields["reason"], expected)
                self.assertNotIn("error_code", fields)
                self.assertNotIn(untrusted, json.dumps(fields))

    async def test_empty_credentials_do_not_send_an_auth_request(self):
        def handle(_: httpx.Request) -> httpx.Response:
            self.fail("An empty credential was sent to Supabase")

        results = Results()
        async with httpx.AsyncClient(base_url="https://fixture.supabase.co", transport=httpx.MockTransport(handle)) as cloud:
            with patch("scripts.verify_supabase_accounts.hidden", side_effect=["\ufeff\t", "fixture-password"]):
                with redirect_stdout(io.StringIO()):
                    self.assertIsNone(await password_token("A", cloud, results))
        self.assertEqual(results.items[0]["reason"], "missing_credentials")
