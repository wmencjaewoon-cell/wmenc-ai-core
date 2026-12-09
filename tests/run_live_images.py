"""Exercise the running WM AI Core development server with its configured upstreams."""

import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

_QUESTIONS = (
    ("greeting", "안녕하세요. 너는 누구야?", "auto", "auto", False, None),
    ("shower", "샤워기 호스 교체 방법을 자세히 알려줘.", "auto", "auto", True, "repair_step"),
    ("hinge", "싱크대 경첩 교체 방법을 알려줘.", "auto", "auto", False, "part"),
    ("tool", "몽키스패너가 어떻게 생겼는지 보여줘.", "off", "on", False, "tool"),
    ("interior", "모던한 거실 인테리어 사진을 보여줘.", "off", "auto", False, "interior_reference"),
    ("leak", "변기 뒤쪽에서 물이 새요.", "off", "auto", False, "cause"),
    ("electric", "주방 전등이 안 켜져요.", "auto", "auto", False, None),
    ("image_off", "몽키스패너가 어떻게 생겼는지 보여줘.", "off", "off", False, None),
    ("text_stream", "안녕하세요. 너는 누구야?", "off", "off", True, None),
)


def _json(response: httpx.Response) -> dict:
    try:
        return response.json()
    except ValueError:
        return {"body": response.text[:2000]}


def _timed_get(client: httpx.Client, path: str, **params) -> dict:
    start = perf_counter()
    try:
        response = client.get(path, params=params or None)
        return {"http": response.status_code, "seconds": perf_counter() - start, "body": _json(response)}
    except httpx.HTTPError as exc:
        return {"http": None, "seconds": perf_counter() - start, "error": str(exc)}


def _verify_images(images: list[dict]) -> list[str]:
    errors = []
    urls = set()
    for image in images:
        url = image["image_url"]
        if url in urls:
            errors.append("duplicate image URL")
        urls.add(url)
        if urlsplit(url).scheme not in {"http", "https"} or image["source_url"] == url:
            errors.append("invalid image or indistinguishable source URL")
        if image["source_url"] and urlsplit(image["source_url"]).hostname != image["source_domain"]:
            errors.append("source domain mismatch")
        if image["usage_rights"] != "verification_required" or image["origin"] != "search_result":
            errors.append("missing provenance or rights status")
        if (image.get("relevance_basis") != "search_metadata" or image.get("content_verification") != "not_checked"
                or image.get("asset_availability") != "not_checked"):
            errors.append("missing distinction between metadata and image content checks")
    return errors


def _chat_case(client: httpx.Client, case: tuple) -> dict:
    name, question, web_mode, image_mode, stream, expected_group = case
    payload = {"messages": [{"role": "user", "content": question}], "stream": stream,
               "web_search": web_mode, "image_search": image_mode}
    start = perf_counter()
    result = {"case": name, "question": question, "web_search": web_mode, "image_search": image_mode,
              "stream": stream, "first_event_seconds": None, "first_answer_text_seconds": None, "issues": []}
    issues = result["issues"]
    body = {}
    try:
        with client.stream("POST", "/api/v1/chat", json=payload) as response:
            result["http"] = response.status_code
            if not stream or not response.is_success:
                response.read()
                body = _json(response)
            else:
                deltas = []
                for line in response.iter_lines():
                    if not line:
                        continue
                    timestamp = perf_counter() - start
                    if result["first_event_seconds"] is None:
                        result["first_event_seconds"] = timestamp
                    event = json.loads(line)
                    if event["type"] == "delta":
                        if event["content"].strip() and result["first_answer_text_seconds"] is None:
                            result["first_answer_text_seconds"] = timestamp
                        deltas.append(event["content"])
                    else:
                        body = event
                if body.get("type") != "done" or body.get("answer") != "".join(deltas):
                    issues.append("invalid or interrupted NDJSON stream")
                result["delta_count"] = len(deltas)
    except (httpx.HTTPError, ValueError) as exc:
        issues.append(str(exc))
    result.update(body=body, seconds=perf_counter() - start)
    if result.get("http") != 200 or not body.get("answer", "").strip() or issues:
        result["result"] = "failed"
        return result

    images = body["images"]
    issues.extend(_verify_images(images))
    expected_ids = {image["id"] for image in images}
    if len(images) > 10 or len(body["image_queries"]) > 3 or len(expected_ids) != len(images):
        issues.append("image limits or IDs do not match")
    for group in body["image_groups"]:
        if not set(group["image_ids"]) <= expected_ids or not group["reference_only"]:
            issues.append("image group IDs or reference flag do not match")
    if expected_group and expected_group not in {group["type"] for group in body["image_groups"]}:
        issues.append(f"expected image group {expected_group}, got {body['image_search_status']}")
    if expected_group is None and (images or body["image_search_status"] != "skipped"):
        issues.append("unexpected image search")
    if (name == "greeting" or web_mode == "off") and body["search_status"] != "skipped":
        issues.append("unexpected web search")
    if name in {"shower", "hinge"} and not body["search_used"]:
        issues.append(f"web evidence unavailable, got {body['search_status']}")
    if name == "shower" and not re.search(
        r"(?:조인|조여|체결|연결|설치)[\s\S]{0,350}(?:물(?:을)?\s*(?:열|켜|틀)|누수|물이\s*새)", body["answer"],
    ):
        issues.append("fitting and leak-check order is missing")
    if name == "leak" and not re.search(r"원인|가능성|확인해야|확인해", body["answer"]):
        issues.append("possible cause not distinguished")
    if body.get("done_reason") == "length":
        issues.append("model reached the answer length limit")
    if name == "electric" and "전기 전문가" not in body["answer"]:
        issues.append("electrician guidance missing")
    cited = {int(number) for number in re.findall(r"(?m)^- \[(\d+)\]", body["answer"])}
    sources = {source["id"]: source["url"] for source in body["sources"]}
    if not cited <= sources.keys():
        issues.append("citation ID has no response URL")
    result["citations"] = {number: sources[number] for number in sorted(cited & sources.keys())}
    if body["search_status"] == "partial" or body["image_search_status"] == "partial":
        issues.append("some search engines did not return results")
    result["result"] = "partial" if issues else "passed"
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--case", choices=[case[0] for case in _QUESTIONS], action="append")
    parser.add_argument("--timeout", type=float, default=220, help="HTTP client timeout in seconds")
    args = parser.parse_args()
    cases = [case for case in _QUESTIONS if not args.case or case[0] in args.case]
    report = {"checked_at": datetime.now(ZoneInfo("Asia/Seoul")).isoformat(timespec="seconds"), "cases": []}
    with httpx.Client(base_url="http://127.0.0.1:8100", timeout=args.timeout, trust_env=False) as client:
        report["health"] = _timed_get(client, "/health")
        if any(case[-1] for case in cases):
            report["direct_images"] = _timed_get(client, "/api/v1/search/images", query="샤워기 호스", limit=2)
            if report["direct_images"]["http"] == 200:
                report["cached_images"] = _timed_get(client, "/api/v1/search/images", query="샤워기 호스", limit=2)
                report["direct_images"]["issues"] = _verify_images(report["direct_images"]["body"]["results"])
        print(json.dumps({key: value.get("http") for key, value in report.items() if isinstance(value, dict)}), flush=True)
        for case in cases:
            result = _chat_case(client, case)
            report["cases"].append(result)
            print(json.dumps({key: value for key, value in result.items() if key != "body"}, ensure_ascii=False), flush=True)
            if args.report:
                args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return int(
        report["health"]["http"] != 200 or report.get("direct_images", {"http": 200})["http"] != 200
        or any(case["result"] != "passed" for case in report["cases"])
    )


if __name__ == "__main__":
    raise SystemExit(main())
