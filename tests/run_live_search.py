"""Run against the local development server and its configured upstreams."""

import json
import re
import unittest

import httpx

_QUESTION = "Python pathlib Path.read_text의 반환값을 공식 문서에서 검색해 주세요."


def payload(question: str, **options) -> dict:
    return {"messages": [{"role": "user", "content": question}], **options}


class LiveSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = httpx.Client(base_url="http://127.0.0.1:8100", timeout=220, trust_env=False)
        cls.addClassCleanup(cls.client.close)

    def json_response(self, response: httpx.Response) -> dict:
        self.assertEqual(response.status_code, 200, response.text[:800])
        return response.json()

    def assert_grounded(self, response: dict):
        self.assertTrue(response["search_used"], response)
        self.assertIn(response["search_status"], {"success", "partial"})
        self.assertTrue(response["search_query"])
        self.assertTrue(response["answer"].strip())
        valid = {str(source["id"]) for source in response["sources"]}
        cited = set(re.findall(r"\[([0-9]+)\]", response["answer"]))
        self.assertTrue(valid)
        self.assertTrue(cited, response["answer"])
        self.assertLessEqual(cited, valid)

    def test_direct_search_and_swagger(self):
        health = self.json_response(self.client.get("/health"))
        self.assertEqual(health["ollama"]["status"], "ok")
        spec = self.json_response(self.client.get("/openapi.json"))
        self.assertIn("/api/v1/search/web", spec["paths"])
        search = self.json_response(self.client.get(
            "/api/v1/search/web", params={"query": "Python pathlib 공식 문서"}
        ))
        self.assertIn(search["status"], {"success", "partial"})
        self.assertTrue(search["results"])
        for result in search["results"]:
            self.assertTrue(result["url"].startswith(("https://", "http://")))
            self.assertIn("publishedDate", result)

    def test_plain_chat(self):
        response = self.json_response(self.client.post(
            "/api/v1/chat", json=payload("한국어로 짧게 인사해 주세요.")
        ))
        self.assertEqual(response["search_status"], "skipped")
        self.assertFalse(response["search_used"])
        self.assertEqual(response["answer"], response["message"]["content"])
        self.assertTrue(response["answer"].strip())

    def test_search_based_chat(self):
        response = self.json_response(self.client.post("/api/v1/chat", json=payload(_QUESTION)))
        self.assertEqual(response["answer"], response["message"]["content"])
        self.assert_grounded(response)

    def test_search_based_stream(self):
        deltas = []
        with self.client.stream(
            "POST", "/api/v1/chat", json=payload(_QUESTION, web_search="on", stream=True)
        ) as response:
            if not response.is_success:
                response.read()
            if response.status_code != 200:
                self.fail(f"HTTP {response.status_code} {response.text[:800]}")
            self.assertTrue(response.headers["content-type"].startswith("application/x-ndjson"))
            for line in response.iter_lines():
                event = json.loads(line)
                if event["type"] == "done":
                    self.assertEqual("".join(deltas), event["answer"])
                    self.assert_grounded(event)
                    return
                self.assertEqual(event["type"], "delta", event)
                deltas.append(event["content"])
        self.fail("The stream ended before the done event")


if __name__ == "__main__":
    unittest.main()
