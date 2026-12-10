"""Run synthetic web A/S cases against the configured real Ollama. Supabase is isolated."""

import argparse
import asyncio
import io
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import httpx
from PIL import Image, ImageDraw

from app.config import load_settings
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


async def verify(cases: list[str], images: bool, media: bool) -> int:
    tester = UUID(int=1)
    settings = load_settings().model_copy(update={
        "web_test_enabled": True, "web_test_user_ids": frozenset({tester}), "supabase_enabled": False,
        "supabase_url": None, "as_backend_secret": None, "as_callback_url": None, "as_callback_secret": None,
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
                for case in cases:
                    response = await http.post("/api/v1/web/as/analyze", json={
                        "description": CASES[case], "include_images": images,
                    })
                    failed |= not record(case, response)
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
    parser.add_argument("--media-only", action="store_true", help="합성 사진과 영상을 실제 모델로 분석합니다.")
    parser.add_argument("cases", nargs="*", metavar="CASE", help=", ".join(CASES))
    args = parser.parse_args()
    cases = args.cases or list(CASES)
    if any(case not in CASES for case in cases):
        parser.error("지원하지 않는 시험 사례입니다.")
    return asyncio.run(verify([] if args.media_only else cases, args.images, args.media_only))


if __name__ == "__main__":
    raise SystemExit(main())
