"""Run synthetic web A/S cases against the configured real Ollama. Supabase is isolated."""

import argparse
import asyncio
import io
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import httpx
from PIL import Image, ImageDraw

from app.config import load_settings
from app.as_analysis.clarification import repeated_question
from app.errors import ApiError
from app.main import app
from app.user_api import require_session

CASES = {
    "shower_hose": (
        "샤워기 호스의 중간이 갈라져서 샤워 중 물이 샙니다. 수전을 잠그면 물이 멎습니다. "
        "양쪽 모두 외부 손 조임형 호스 연결이며, 제조사 설명서에서 기존 샤워기 호스와 동일한 연결 방식과 패킹의 교체품을 확인했습니다."
    ),
    "door_handle": (
        "작고 가벼운 일반 실내 방문 손잡이가 흔들립니다. 잠금장치 없는 형태이고 바깥에 보이는 고정 나사만 풀렸습니다. "
        "나사 머리와 손잡이판에 파손은 없고 십자드라이버가 고정 나사 홈에 맞습니다."
    ),
    "cabinet_hinge": (
        "가벼운 수납장 문짝의 가구 경첩 나사가 조금 풀려 문짝이 기울었습니다. "
        "가구 경첩과 문짝은 변형 없이 고정돼 있고 밖에서 보이는 고정 나사만 풀렸습니다."
    ),
    "drain_strainer": (
        "싱크대 배수가 느려요. 손으로 들어내는 싱크대 거름망 표면에 음식 찌꺼기가 쌓여 있는 것을 봤습니다. "
        "세정제를 사용하지 않았고 하부 배관 누수도 보이지 않습니다."
    ),
    "wallpaper": (
        "마른 실내 벽의 벽지 이음부가 조금 들떠 있습니다. 젖은 흔적과 곰팡이, 전기 기구가 없고 벽은 단단합니다. "
        "사용 중인 벽지 제조사 설명서에서 해당 벽지에 맞는 이음부 보수용 풀을 확인했습니다."
    ),
}
_DEFAULT = list(CASES)
CASES.update({
    "door": "화장실 문이 바닥에 끌리는데 혼자 수리할 수 있어?",
    "basin": "세면대 물이 천천히 내려가요",
    "pipe": "벽 속 배관에서 물이 새고 벽지가 젖고 있습니다.",
    "electrical": "전기 콘센트에 불꽃이 튀었어요. 탄 냄새가 없어요.",
    "light": "거실 전등만 안켜져요. 탄 냄새와 스파크는 없어요.",
    "window": "창문이 잘 안닫혀요. 밀 때 끝에서 걸립니다.",
    "tile": "벽 타일에 금이 가고 여러 장이 앞으로 튀어나왔어요.",
    "appliance": "식기세척기 문이 안 닫혀요. 안에 든 물건은 없습니다.",
    "unregistered": "회전식 수납 바구니가 덜컹거려요.",
    "method": "방문 손잡이 교체 방법 알려주세요.",
})


def synthetic_media() -> tuple[bytes, bytes]:
    with io.BytesIO() as buffer:
        photo = Image.new("RGB", (360, 240), "white")
        drawing = ImageDraw.Draw(photo)
        drawing.rectangle((112, 40, 248, 200), fill="silver", outline="black", width=4)
        drawing.ellipse((130, 80, 158, 108), outline="black", width=4)
        drawing.ellipse((200, 134, 228, 162), outline="black", width=4)
        photo.save(buffer, "JPEG")
        picture = buffer.getvalue()
    with TemporaryDirectory(prefix="wm-media-fixture-") as directory:
        path = Path(directory) / "fixture.mp4"
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=240x160:rate=8",
            "-t", "2", "-pix_fmt", "yuv420p", str(path),
        ], check=True, timeout=15, stderr=subprocess.DEVNULL)
        return picture, path.read_bytes()


def record(case: str, response: httpx.Response) -> bool:
    data = response.json()
    report = data.get("report") or {}
    trace = data.get("diagnostics") or {}
    print(json.dumps({
        "case": case, "http_status": response.status_code, "status": data.get("status"),
        "action": report.get("recommended_action"), "difficulty": trace.get("difficulty"),
        "diagnosis_type": trace.get("diagnosis_type"), "model_assessment": trace.get("model_assessment"),
        "manual_status": trace.get("manual_status"),
        "seconds": round(data.get("elapsed_seconds") or 0, 3), "attempts": trace.get("attempts"),
        "validation_failure_codes": trace.get("validation_failure_codes"),
        "steps": len(data.get("steps", [])), "images": len(data.get("images", [])),
        "image_searches": data.get("searches", []), "service_search": report.get("service_search"),
        "purchase_search_count": len(report.get("purchase_search", [])),
        "error": (data.get("error") or {}).get("code"),
    }, ensure_ascii=False), flush=True)
    return response.status_code == 200


async def conversation(
    http: httpx.AsyncClient, case: str, chat: bool, images: bool, followups: bool, details: bool,
) -> dict:
    start = monotonic()
    messages = [{"role": "user", "content": CASES[case]}]
    answer, questions, problems = None, [], []
    codes = []
    for turn in range(4 if followups else 1):
        if chat:
            response = await http.post("/api/v1/chat", json={
                "messages": messages, "clarification_answer": answer, "web_search": "off",
                "image_search": "on" if images else "off", "product_search": "off",
            })
        else:
            response = await http.post("/api/v1/web/as/analyze", json={
                "description": CASES[case], "include_images": images, "clarification_answer": answer,
            })
        data = response.json()
        report = (data.get("repair_result") if chat else data.get("report")) or {}
        card = report.get("clarification") if chat else data.get("clarification")
        trace = data.get("diagnostics") or {}
        codes.extend((report if chat else trace).get("validation_failure_codes", []))
        steps = report.get("repair_steps") if chat else data.get("steps")
        action = report.get("recommended_action")
        if not response.is_success or not report:
            problems.append(f"no_report_http_{response.status_code}")
            break
        if not chat:
            record(case, response)
        if details:
            public = {k: v for k, v in report.items() if k != "clarification"}
            print(json.dumps({"turn": turn, "report": public, "steps": steps}, ensure_ascii=False), flush=True)
        if not card:
            if action == "self_repair" and (not steps or steps[-1]["phase"] != "verify"
                    or not any(step["phase"] == "repair" for step in steps)
                    or not report["stop_conditions"] or report["risk_level"] != "low"):
                problems.append("incomplete_diy")
            if action != "self_repair" and steps:
                problems.append("unexpected_steps")
            if action == "needs_more_info":
                problems.append("insufficient_without_card")
            break
        if any(repeated_question(card["question"], previous) for previous in questions):
            problems.append("repeated_question")
            break
        questions.append(card["question"])
        if not followups:
            break
        if turn == 3:
            problems.append("turn_limit")
            break
        # Synthetic path only. Do not assert positive safety confirmations.
        option = next((opt for opt in card["options"] if opt["value"] not in {
            "unknown", "bulb_conditions_confirmed",
        }), card["options"][-1])
        if details:
            print(json.dumps({"question": card["question"], "simulated_choice": option["label"]}, ensure_ascii=False))
        answer = {"question_id": card["id"], "option_id": option["id"]}
        messages.append({"role": "user", "content": option["label"]})
    summary = {"case": case, "route": "chat" if chat else "specialist", "questions": len(questions),
               "final_action": action, "steps": len(steps or []), "errors": problems, "codes": codes,
               "status": report.get("procedure_status") if chat else trace.get("manual_status"),
               "elapsed": round(monotonic() - start, 2)}
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return summary


async def verify(cases: list[str], images: bool, media: bool, *, chat: bool = False,
                 followups: bool = False, details: bool = False) -> int:
    tester = UUID(int=1)
    settings = load_settings().model_copy(update={
        "web_test_enabled": True, "web_test_user_ids": frozenset({tester}), "supabase_enabled": False,
        "supabase_url": None, "as_backend_secret": None, "as_callback_url": None, "as_callback_secret": None,
        "threads": None, "chat_memory_enabled": False, "kakao_rest_api_key": None, "web_rate_limit_requests": 200,
    })
    failed = False
    with (patch.dict(app.dependency_overrides, {require_session: lambda: SimpleNamespace(user_id=tester)}),
          patch("app.main.load_settings", return_value=settings)):
        async with app.router.lifespan_context(app):
            try:
                version = await app.state.ollama.version()
            except ApiError as error:
                print(json.dumps({"error": error.detail.code, "status": error.status_code}), flush=True)
                return 1
            print(json.dumps({"ollama_version": version, "model": settings.ollama_model}, ensure_ascii=False), flush=True)
            async with httpx.AsyncClient(base_url="http://127.0.0.1", transport=httpx.ASGITransport(app=app)) as http:
                rows = [await conversation(http, case, chat, images, followups, details) for case in cases]
                if rows:
                    failed = any(row["errors"] or row["status"] in {"unavailable", "validation_failed"} for row in rows)
                    print(json.dumps({"cases": len(rows), "questions": sum(row["questions"] for row in rows),
                                      "self_repair": sum(row["final_action"] == "self_repair" for row in rows),
                                      "validation_issues": sum(bool(row["codes"]) for row in rows),
                                      "mean_seconds": round(sum(row["elapsed"] for row in rows) / len(rows), 2)}))
                if media:
                    try:
                        photo, video = synthetic_media()
                    except (OSError, subprocess.SubprocessError):
                        print(json.dumps({"error": "synthetic_media_unavailable"}), flush=True)
                        return 1
                    for filename, content, mime in (("fixture.jpg", photo, "image/jpeg"), ("fixture.mp4", video, "video/mp4")):
                        payload = {"description": "가구 경첩의 상태를 확인하는 합성 시험입니다. 첨부에서 확인할 수 있는 범위를 알려주세요.",
                                   "include_images": False}
                        response = await http.post("/api/v1/web/as/analyze-media", data={"payload": json.dumps(payload)},
                                                   files={"files": (filename, content, mime)})
                        failed |= not record(mime, response)
    return int(failed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--images", action="store_true", help="실제 SearXNG 이미지 검색도 실행합니다.")
    parser.add_argument("--chat", action="store_true", help="일반 채팅으로 검증합니다.")
    parser.add_argument("--followups", action="store_true", help="합성 선택으로 최대 세 번 후속 답변을 보냅니다.")
    parser.add_argument("--details", action="store_true", help="합성 사례의 실제 질문과 최종 보고서를 출력합니다.")
    parser.add_argument("--all", action="store_true", help="추가 분야와 위험 사례도 포함합니다.")
    parser.add_argument("--media-only", action="store_true", help="합성 사진과 영상을 실제 모델로 분석합니다.")
    parser.add_argument("cases", nargs="*", metavar="CASE", help=", ".join(CASES))
    args = parser.parse_args()
    cases = args.cases or (list(CASES) if args.all else _DEFAULT)
    if any(case not in CASES for case in cases):
        parser.error("지원하지 않는 시험 사례입니다.")
    return asyncio.run(verify([] if args.media_only else cases, args.images, args.media_only, chat=args.chat,
                              followups=args.followups, details=args.details))


if __name__ == "__main__":
    raise SystemExit(main())
