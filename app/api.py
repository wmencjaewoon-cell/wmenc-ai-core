import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse

from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.text import RepairCompletion, RepairContext, is_repair_question, repair_context, safety_prefix
from app.chat_intent import analyze_question
from app.date_time import date_time_answer
from app.errors import ApiError
from app.fresh_search import fresh_search
from app.grounded_answer import GroundedAnswer
from app.image_search import prepare_image_search
from app.ollama import OllamaChat, OllamaClient
from app.product_catalog import purchase_is_local, wants_purchase
from app.product_schema import ProductSearchMetadata, ProductSearchResponse
from app.product_search import ProductSearchService, purchase_answer
from app.prompts import (
    COMPANY_QUESTION_PROMPT,
    FRESH_SEARCH_EVIDENCE_PROMPT,
    IMAGE_REFERENCE_PROMPT,
    REPAIR_PROCEDURE_PROMPT,
    SYMPTOM_PROMPT,
    WEB_SEARCH_EVIDENCE_PROMPT,
    WEB_SEARCH_NO_EVIDENCE_PROMPT,
    WM_AI_SYSTEM_PROMPT,
    WORK_UNCERTAINTY_PROMPT,
)
from app.repair_followup import read_selection
from app.repair_schema import RepairResult
from app.schemas import (
    AssistantMessage,
    ChatRequest,
    ChatResponse,
    ErrorResponse,
    HealthResponse,
    ImageSearchMetadata,
    ImageSearchResponse,
    ModelsResponse,
    OllamaHealth,
    SearchMetadata,
    WebSearchResponse,
)
from app.search_query import MAX_QUERY_LENGTH, explicit_web_search, local_only
from app.searxng import SearXNGClient
from app.system_context import SystemContext
from app.user_api import AUTH_RESPONSES, OptionalUserSession
from app.user_context_chat import context_answer
from app.web_search import prepare_web_search, search_evidence
from app.work_guidance import SAFETY_PROMPTS

router = APIRouter()


async def get_ollama(request: Request) -> OllamaClient:
    return request.app.state.ollama


async def get_search(request: Request) -> SearXNGClient:
    return request.app.state.searxng


async def get_products(request: Request) -> ProductSearchService:
    return request.app.state.products


async def get_analysis(request: Request) -> AnalysisPipeline:
    return request.app.state.analysis


Ollama = Annotated[OllamaClient, Depends(get_ollama)]
Search = Annotated[SearXNGClient, Depends(get_search)]
Products = Annotated[ProductSearchService, Depends(get_products)]
SpecializedAnalysis = Annotated[AnalysisPipeline, Depends(get_analysis)]
OLLAMA_ERROR_RESPONSES = {
    502: {"model": ErrorResponse, "description": "Ollama 응답 오류"},
    503: {"model": ErrorResponse, "description": "Ollama 서버 사용 불가"},
    504: {"model": ErrorResponse, "description": "Ollama 타임아웃"},
}
NDJSON = "application/x-ndjson"
_ANSWER_TOKEN_LIMITS = {"symptom": 450, "repair": 720, "visual": 280, "design": 280, "appearance": 360}
SEARCH_ERROR_RESPONSES = {
    400: {"model": ErrorResponse, "description": "공개 검색에 사용할 수 없는 검색어"},
    502: {"model": ErrorResponse, "description": "검색 서버 또는 외부 엔진 응답 오류"},
    503: {"model": ErrorResponse, "description": "검색 사용 불가"},
    504: {"model": ErrorResponse, "description": "검색 타임아웃"},
}


@dataclass(slots=True)
class PreparedResponse:
    stream: bool
    search: SearchMetadata
    images: ImageSearchMetadata

    def fields(self) -> dict[str, object]:
        return {
            **self.search.model_dump(mode="json", by_alias=True),
            **self.images.model_dump(mode="json", by_alias=True),
        }


@dataclass(slots=True)
class PreparedChat(PreparedResponse):
    generation: OllamaChat
    answer_filter: GroundedAnswer
    products: asyncio.Task[ProductSearchMetadata]


@dataclass(slots=True)
class PreparedRepair(PreparedResponse):
    analysis: AnalysisPipeline
    context: RepairContext
    evidence: str
    excerpts: dict[int, str]
    products: ProductSearchService

    async def complete(self) -> RepairCompletion:
        return await self.analysis.for_chat(self.context, self.search, self.images, self.evidence, self.excerpts)

    async def find_products(self, report: RepairResult) -> ProductSearchMetadata:
        return await self.products.for_chat(
            self.context.body.product_search, self.context.question.text, history=self.context.user_turns, report=report,
        )


@dataclass(slots=True)
class PreparedText(PreparedResponse):
    model: str
    answer: str
    products: ProductSearchMetadata
    done_reason: str


@router.get(
    "/health", response_model_exclude_none=True, responses={503: {"model": HealthResponse}}
)
async def health(response: Response, ollama: Ollama) -> HealthResponse:
    try:
        version = await ollama.version()
    except ApiError as exc:
        response.status_code = 503
        return HealthResponse(
            status="degraded", ollama=OllamaHealth(status="unavailable", error=exc.detail)
        )
    return HealthResponse(status="ok", ollama=OllamaHealth(status="ok", version=version))


@router.get("/api/v1/models", responses=OLLAMA_ERROR_RESPONSES)
async def models(ollama: Ollama) -> ModelsResponse:
    return ModelsResponse(
        default_model=ollama.settings.ollama_model, models=await ollama.models()
    )


@router.get(
    "/api/v1/search/web",
    summary="SearXNG 웹 검색",
    responses=SEARCH_ERROR_RESPONSES,
)
async def search_web(
    query: Annotated[str, Query(min_length=1, max_length=MAX_QUERY_LENGTH, description="공개 검색어")],
    searxng: Search,
) -> WebSearchResponse:
    return await searxng.search(query)


@router.get(
    "/api/v1/search/images",
    summary="SearXNG 이미지 검색",
    description="검색 메타데이터로 고른 이미지 주소와 원본 게시물 주소를 제공합니다. 표시 가능 여부·내용·이용 권한은 확인이 필요합니다.",
    responses=SEARCH_ERROR_RESPONSES,
)
async def search_images(
    query: Annotated[str, Query(min_length=1, max_length=MAX_QUERY_LENGTH, description="공개 이미지 검색어")],
    searxng: Search,
    limit: Annotated[int | None, Query(ge=1, le=10, description="반환 개수. 설정된 기본값은 5입니다.")] = None,
) -> ImageSearchResponse:
    return await searxng.search_images(query, limit)


@router.get(
    "/api/v1/search/products", summary="공구 및 부품의 온라인 구매 후보 검색",
    description="검색 결과에서 상품 상세, 판매처 검색 및 가격 비교 링크를 분류합니다. 검색 시점의 메타데이터입니다.",
    responses=SEARCH_ERROR_RESPONSES,
)
async def search_products(
    query: Annotated[str, Query(min_length=1, max_length=MAX_QUERY_LENGTH, description="공개 공구 또는 부품 이름")],
    products: Products,
    limit: Annotated[int | None, Query(ge=1, le=10, description="최대 반환 건수. 기본 설정은 5입니다.")] = None,
) -> ProductSearchResponse:
    return await products.search_direct(query, limit)


async def open_chat(
    body: ChatRequest, ollama: Ollama, search: Search, products: Products, user: OptionalUserSession,
    analysis: SpecializedAnalysis,
) -> AsyncIterator[PreparedChat | PreparedRepair | PreparedText]:
    system_context = SystemContext.capture(ollama.settings.system_timezone)
    question = analyze_question(body.messages)
    selection = None
    if body.clarification_answer is not None:
        previous = [message for message in body.messages[:-1] if message.role == "user"]
        selection = read_selection(body.clarification_answer, [message.content for message in previous])
        prior = analyze_question(previous)
        question = replace(
            question, intent="repair" if question.intent == "repair" else "symptom",
            risk=question.risk or prior.risk, web=question.web if question.intent == "repair" else False,
        )

    if selection is None and (clock_answer := date_time_answer(question.text, system_context)) is not None:
        yield PreparedText(body.stream, SearchMetadata(), ImageSearchMetadata(), ollama.settings.ollama_model,
                           clock_answer, ProductSearchMetadata(), "system_time")
        return

    repair = repair_context(body, question, selection, system_context) if is_repair_question(question, selection) else None
    private_answer = await context_answer(
        question.text, body.location, user, allow_local=not (question.risk or (repair and repair.hazards)),
    )
    if private_answer is not None:
        text, reason = private_answer
        yield PreparedText(body.stream, SearchMetadata(), ImageSearchMetadata(), ollama.settings.ollama_model,
                           text, ProductSearchMetadata(), reason)
        return

    freshness = fresh_search(question.text, system_context) if not (repair or question.risk or question.company) else None
    if freshness is not None:
        question = replace(question, web=True, needs_facts=True)
    purchasing = bool(
        not repair and not question.company and freshness is None and not local_only(question.text)
        and wants_purchase(question.text)
    )
    if purchasing and not explicit_web_search(question.text):
        question = replace(question, web=False)
    search_body = body
    if repair and repair.hazards:
        question = replace(question, web=False)
        search_body = body.model_copy(update={"web_search": "off", "image_search": "off"})
    elif repair and (question.web is None or repair.needs_issue_area):
        question = replace(question, web=False)
    web_task = asyncio.create_task(prepare_web_search(
        search_body, question, search, ollama, system_context=system_context, freshness=freshness,
    ))
    image_task = asyncio.create_task(prepare_image_search(search_body, question, search))
    try:
        metadata, images = await asyncio.gather(web_task, image_task)
    finally:
        for task in (web_task, image_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(web_task, image_task, return_exceptions=True)

    restricted = question.risk or (repair and repair.hazards)
    evidence, excerpts = ("", {}) if restricted else search_evidence(metadata, ollama.settings.ollama_num_ctx)
    if metadata.search_used and not excerpts:
        metadata = metadata.model_copy(update={"search_used": False})
    if repair:
        yield PreparedRepair(body.stream, metadata, images, analysis, repair, evidence, excerpts, products)
        return
    if freshness is not None and not excerpts:
        yield PreparedText(body.stream, metadata, images, ollama.settings.ollama_model,
                           freshness.limitation(), ProductSearchMetadata(), "freshness_unverified")
        return

    user_turns = [message.content for message in body.messages if message.role == "user"]
    if purchasing:
        listings = await products.for_chat(body.product_search, question.text, history=user_turns)
        answer = ("온라인으로 구매할 후보를 검색할 수 있습니다. 방문 구매처는 판매점의 위치와 재고를 확인해 주세요."
                  if purchase_is_local(question.text) else purchase_answer(listings))
        yield PreparedText(body.stream, metadata, images, ollama.settings.ollama_model, answer, listings, "product_search")
        return

    prompts = [WM_AI_SYSTEM_PROMPT]
    if excerpts:
        prompts.append(WEB_SEARCH_EVIDENCE_PROMPT)
        if freshness is not None:
            prompts.append(FRESH_SEARCH_EVIDENCE_PROMPT)
    elif question.needs_facts or (metadata.search_status != "skipped" and not question.visual):
        prompts.append(WEB_SEARCH_NO_EVIDENCE_PROMPT)
    if question.work:
        prompts.append(WORK_UNCERTAINTY_PROMPT)
        prompts.append(SYMPTOM_PROMPT if question.intent == "symptom" or question.risk else REPAIR_PROCEDURE_PROMPT)
    if question.risk:
        prompts.append(SAFETY_PROMPTS[question.risk])
    if question.company:
        prompts.append(COMPANY_QUESTION_PROMPT)
    if question.tool_name:
        prompts.append(
            f"표준 공구 이름 {question.tool_name}\n기본 형태 용어 {', '.join(question.tool_terms)}\n"
            "형태는 위 용어로 설명하고 새 규격이나 구조를 추정하지 마세요."
        )
    if question.visual or (body.image_search == "on" and not question.work):
        prompts.append(IMAGE_REFERENCE_PROMPT)
        if body.image_search == "on" and not question.visual and not question.company:
            prompts.append("사용자가 이미지 검색을 켰습니다. 참고 이미지 카드에 대해 먼저 답하세요.")
        prompts.append(f"이번 검색으로 제공되는 참고 이미지는 {len(images.images)}개입니다.")
    filter_links = bool(question.visual or question.needs_facts or metadata.search_status != "skipped"
                        or images.image_search_status != "skipped")
    num_predict = 240 if question.company else _ANSWER_TOKEN_LIMITS.get(question.intent)
    product_task = asyncio.create_task(products.for_chat(
        "off" if question.company else body.product_search, question.text, history=user_turns,
    ))
    try:
        async with ollama.open_chat(
            body, system_prompt="\n\n".join(prompts), evidence=evidence,
            temperature=0.2 if excerpts or question.work or question.company or question.visual else None,
            num_predict=num_predict, system_context=system_context,
        ) as generation:
            yield PreparedChat(
                stream=body.stream, search=metadata, images=images, generation=generation,
                answer_filter=GroundedAnswer(
                    question, body.messages, excerpts, check_references=filter_links, image_count=len(images.images),
                    web_attempted=metadata.search_query is not None,
                    freshness_notice=freshness.evidence_notice() if freshness is not None else "",
                ),
                products=product_task,
            )
    finally:
        if not product_task.done():
            product_task.cancel()
        await asyncio.gather(product_task, return_exceptions=True)


def ndjson_line(data: dict[str, object]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"


def done_event(
    session: PreparedResponse, model: str, reason: str | None, answer: str, products: ProductSearchMetadata,
    repair_result: RepairResult | None = None,
) -> str:
    return ndjson_line({
        "type": "done", "model": model, "done_reason": reason, "answer": answer, **session.fields(),
        **products.model_dump(mode="json"),
        "repair_result": repair_result.model_dump(mode="json") if repair_result is not None else None,
    })


async def chat_events(session: PreparedChat) -> AsyncIterator[str]:
    answer_parts = []
    try:
        async for chunk in session.generation.chunks():
            content = session.answer_filter.feed(chunk.message.content, final=chunk.done)
            if content:
                answer_parts.append(content)
                yield ndjson_line({"type": "delta", "content": content})
            if chunk.done:
                yield done_event(session, chunk.model, chunk.done_reason, "".join(answer_parts), await session.products)
    except ApiError as exc:
        yield ndjson_line({"type": "error", "error": exc.detail.model_dump()})


async def repair_events(session: PreparedRepair) -> AsyncIterator[str]:
    notice = safety_prefix(session.context.safety_notice)
    if notice:
        yield ndjson_line({"type": "delta", "content": notice})
    try:
        completion = await session.complete()
        content = completion.answer.removeprefix(notice) if notice else completion.answer
        if content:
            yield ndjson_line({"type": "delta", "content": content})
        products = await session.find_products(completion.result)
        yield done_event(session, completion.model, completion.done_reason, completion.answer, products, completion.result)
    except ApiError as exc:
        yield ndjson_line({"type": "error", "error": exc.detail.model_dump()})


async def text_events(session: PreparedText) -> AsyncIterator[str]:
    yield ndjson_line({"type": "delta", "content": session.answer})
    yield done_event(session, session.model, session.done_reason, session.answer, session.products)


@router.post(
    "/api/v1/chat",
    response_model=ChatResponse,
    summary="대화 및 웹·이미지·상품 검색 기반 답변",
    description="JSON과 NDJSON의 done에 A/S 분석 및 검색 결과를 전달합니다. 일반 개발 채팅의 인증은 선택 사항입니다.",
    openapi_extra={"security": [{}]},
    responses={
        200: {"content": {NDJSON: {"schema": {"type": "string"}}}},
        404: {"model": ErrorResponse, "description": "설정한 모델을 찾을 수 없음"},
        429: {"model": ErrorResponse, "description": "대화 동시 실행 한도 초과"},
        **AUTH_RESPONSES,
        502: {"model": ErrorResponse, "description": "Supabase 또는 Ollama 응답 오류"},
        503: {"model": ErrorResponse, "description": "Supabase 또는 Ollama 사용 불가"},
        504: {"model": ErrorResponse, "description": "Supabase 또는 Ollama 타임아웃"},
    },
)
async def chat(
    request: Request, response: Response,
    session: Annotated[PreparedChat | PreparedRepair | PreparedText, Depends(open_chat, scope="request")],
) -> ChatResponse | StreamingResponse:
    private = "authorization" in request.headers or (isinstance(session, PreparedText) and session.done_reason != "product_search")
    private_headers = {"Cache-Control": "no-store", "Vary": "Authorization"} if private else {}
    if session.stream:
        if isinstance(session, PreparedRepair):
            events = repair_events(session)
        elif isinstance(session, PreparedText):
            events = text_events(session)
        else:
            events = chat_events(session)
        return StreamingResponse(
            events, media_type=NDJSON, headers=private_headers or {"Cache-Control": "no-cache"}
        )
    response.headers.update(private_headers)
    repair_result = None
    if isinstance(session, PreparedRepair):
        completion = await session.complete()
        answer, repair_result = completion.answer, completion.result
        listings = await session.find_products(completion.result)
        model, reason = completion.model, completion.done_reason
    elif isinstance(session, PreparedText):
        answer, listings = session.answer, session.products
        model, reason = session.model, session.done_reason
    else:
        completion = await session.generation.complete()
        answer = session.answer_filter.feed(completion.message.content, final=True)
        listings = await session.products
        model, reason = completion.model, completion.done_reason
    return ChatResponse(
        model=model,
        message=AssistantMessage(role="assistant", content=answer),
        done_reason=reason,
        answer=answer,
        repair_result=repair_result,
        **session.search.model_dump(),
        **session.images.model_dump(),
        **listings.model_dump(),
    )
