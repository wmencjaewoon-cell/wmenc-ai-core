import json
import re
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.errors import ApiError
from app.model_usage import ModelUsage, measure_model
from app.ollama import OllamaClient
from app.schemas import ChatMessage, ChatRequest
from app.threads.config import ThreadsSettings
from app.threads.prompts import BASE_PROMPT, RULES

Short = Annotated[str, Field(min_length=1, max_length=300)]
BLOCKED = re.compile(
    r"(광고|홍보|영업|업체|댓글|연락|쪽지|[Dd][Mm]).{0,14}(사절|금지|거절|싫|말아|말라|마세요|받지|불가|제외|필요없|안받|금합니다|하지마|말아|원치|원하지|거부|하지말|됐어요|괜찮습니다|금물|[Xx❌])|광고없이|분쟁|피해사례|소송|사기피해|noads|nospam",
    re.I,
)
REQUEST = re.compile(
    r"(시공|인테리어|리모델링|업체|공사).{0,25}(견적|업체|상담|추천).{0,14}(부탁|구해|구하|받고싶|해주|해주세요|찾아|찾고|환영|해줘|원해|원하)"
)
PRIVATE = re.compile(r"https?://|www\.|@|(?:\d[\s-]*){8}|카톡|오픈채팅|\x00", re.I)
UNSAFE = re.compile(
    r"무료|할인|최저가|보장|무조건|100%|\d+\s*(?:만원|억원|원)|절대안전|예약가능|즉시시공|디엠|DM", re.I
)


class Assessment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    summary: Short
    facts: list[Short] = Field(max_length=8)
    missing_info: list[Short] = Field(max_length=8)
    decision: Literal["candidate", "review", "skip"]
    reason: Short
    comment: str = Field(max_length=500)


def compact(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", text.casefold())


def blocked(text: str) -> bool:
    return bool(BLOCKED.search(compact(text)) or BLOCKED.search(text) or PRIVATE.search(text))


def valid_comment(text: str) -> bool:
    return bool(
        10 <= len(text.strip()) <= 500
        and "우명건축" in text
        and not PRIVATE.search(text)
        and not UNSAFE.search(text)
        and not UNSAFE.search(compact(text))
    )


def automatic(post, comment: str, decision: str) -> bool:
    stamp = post["posted_at"]
    return bool(
        decision == "candidate"
        and valid_comment(comment)
        and not blocked(post["body"])
        and REQUEST.search(compact(post["body"]))
        and not re.search(
            r"거절|금지|거부|제외|사절|하지마|말아|원하지|필요없|받지|싶지|안해|마세요|❌", post["body"]
        )
        and stamp
        and timedelta(0) <= datetime.now(timezone.utc) - stamp < timedelta(hours=24)
    )


async def analyze(
    ollama: OllamaClient, cfg: ThreadsSettings, text: str, prompt, idle: int, previous: str = ""
) -> tuple[Assessment, ModelUsage]:
    usage = ModelUsage()
    if blocked(text):
        return Assessment(
            summary="분석 제외",
            decision="skip",
            facts=[],
            missing_info=[],
            reason="광고 거부, 분쟁 또는 개인정보 포함 가능성",
            comment="",
        ), usage
    if len(text) > 1600:
        return Assessment(
            summary="긴 게시글",
            decision="review",
            facts=[],
            missing_info=[],
            reason="전체 내용 관리자 확인 필요",
            comment="",
        ), usage
    system = BASE_PROMPT
    if prompt:
        system += "\n추가 작성 지침과 우선 적용할 말투\n" + prompt["instructions"] + "\n" + prompt["tone"]
    if previous:
        system += "\n이전 초안과 다른 표현으로 다시 작성한다."
    payload = json.dumps({"post": text, "previous_draft": previous}, ensure_ascii=False)
    chat = ChatRequest(messages=[ChatMessage(role="user", content=payload)])

    async def infer():
        return await ollama.structured(
            chat,
            system_prompt=system + RULES,
            output_format=Assessment.model_json_schema(),
            temperature=cfg.temperature,
            num_predict=cfg.predict,
            think=False,
        )

    with measure_model(usage):
        result = await ollama.scheduler.when_idle(idle, infer)
    try:
        if result.done_reason not in ("stop", None):
            raise ValueError
        value = Assessment.model_validate_json(result.message.content)
    except ValueError:
        raise ApiError(502, "threads_analysis_invalid", "AI 분석 결과를 검증하지 못했습니다.") from None
    if value.decision == "candidate" and not valid_comment(value.comment):
        value.decision, value.reason = "review", "댓글 표현 또는 소속 표시를 확인해 주세요."
    if value.decision != "candidate":
        value.comment = ""
    return value, usage
