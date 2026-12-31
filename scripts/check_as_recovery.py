"""Exercise the Market text path with Ollama only. No HTTP listener or Supabase callback."""
import argparse
import asyncio
import json
import logging
from contextlib import aclosing
from uuid import uuid4

from app.as_analysis.analysis_job import AnalysisJobs
from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.market import MarketJobRequest
from app.as_analysis.reviewed_guides import ReviewedGuides
from app.config import load_settings
from app.ollama import OllamaClient


async def run_case(client, guides, text, choose=input):
    worker = AnalysisJobs(AnalysisPipeline(client, guides), None, None, None, 1)
    past = []
    case_id, user = uuid4(), uuid4()
    print("문의", text)
    for turn in range(4):
        job = MarketJobRequest(analysis_id=case_id, user_id=user, lease_id=uuid4(),
                               categories=["간편 A/S"], description=text, clarification_history=past[:-1],
                               clarification_answer=past[-1] if past else None)
        payload = await worker._result(job)
        if payload["status"] != "completed":
            raise RuntimeError(payload["error_message"])
        report = payload["raw_result"]
        step = report["recommended_action"]
        card = report.get("clarification")
        metadata = payload["presentation"]
        print("결과", step, metadata)
        if step != "needs_more_info":
            print(json.dumps(report, ensure_ascii=False, indent=2))
            if step == "self_repair" and (metadata.get("manual_status") not in {"validated", "reviewed_guide"}
                                           or not report.get("repair_steps") or not report.get("stop_conditions")):
                raise RuntimeError("검증된 절차 또는 중단 조건 누락")
            return step
        if not card or not card.get("options") or turn == 3 or any(
                x["question"] == card["question"] for x in past):
            raise RuntimeError("중복 질문 또는 이어갈 수 없는 질문")
        print(card["question"])
        for index, option in enumerate(card["options"], 1):
            print(index, option["label"])
        while True:
            value = choose("이미 아는 답변 번호를 입력하세요. 종료는 q > ").strip()
            if value == "q":
                return "cancelled"
            if value.isdecimal() and 1 <= int(value) <= len(card["options"]):
                break
        past.append(dict(question=card["question"], **card["options"][int(value) - 1]))


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("text", nargs="+", help="테스트용 문구를 따옴표로 묶어 입력하세요.")
    args = parser.parse_args()
    settings = load_settings()
    if settings.ollama_base_url.host not in {"localhost", "127.0.0.1", "[::1]"}:
        parser.error("이 점검은 로컬 Ollama 전용입니다.")
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    logging.getLogger("app.as_analysis").setLevel(logging.INFO)
    print("테스트 모델", settings.ollama_model)
    results = []
    async with aclosing(OllamaClient(settings)) as client:
        guides = ReviewedGuides.load(settings.as_reviewed_guides_file)
        for text in args.text:
            result = await run_case(client, guides, text)
            results.append(result)
            if result == "cancelled":
                break
    print("입력 순서별 결과", results)


if __name__ == "__main__":
    asyncio.run(main())
