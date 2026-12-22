"""Inference-only smoke test. No DB, Meta client, token file or .env."""

import argparse
import asyncio
from contextlib import aclosing

from app.config import Settings
from app.ollama import OllamaClient
from app.threads.analyzer import analyze
from app.threads.config import ThreadsSettings


async def check(url: str, model: str):
    settings = Settings(OLLAMA_BASE_URL=url, OLLAMA_MODEL=model)
    config = ThreadsSettings(account="1", dsn="unused")
    async with aclosing(OllamaClient(settings)) as client:
        result, usage = await analyze(
            client, config, "오래된 아파트 주방을 리모델링하려고 해요. 시공 업체 추천 부탁드립니다.", None, 0
        )
        print(
            "model",
            model,
            "decision",
            result.decision,
            "draft_length",
            len(result.comment),
            "tokens",
            usage.input_tokens,
            usage.output_tokens,
            "elapsed_ms",
            usage.elapsed_ms,
        )
        if result.decision != "candidate" or not result.comment:
            raise SystemExit("Unexpected review decision. Check model and prompt.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument("--model", default="qwen3-vl:8b-instruct")
    args = parser.parse_args()
    asyncio.run(check(args.ollama_url, args.model))
