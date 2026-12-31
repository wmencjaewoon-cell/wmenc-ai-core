import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse

from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.clarification import standalone_report
from app.as_analysis.lighting import lighting_facts, resume_reviewed_lighting
from app.as_analysis.rules import SERVICE_TRADES
from app.as_analysis.visuals import link_chat_steps
from app.as_analysis.resources import supply, supply_keys
from app.as_analysis.procedures import ReviewedProcedure, complete_procedure, reviewed_step_image, select_procedure
from app.as_analysis.text import (
    RepairCompletion, RepairContext, classify_method, is_repair_question, repair_context, safety_prefix,
)
from app.calculation import Calculations, plan_calculations
from app.chat_intent import analyze_question
from app.chat_memory import ChatMemory, RecalledConversation, estimated_tokens, recent_messages
from app.errors import ApiError
from app.fresh_search import fresh_search
from app.followup_context import (
    Followup, FollowupAction, common_product, prior_product, product_reference, recalled_product_answer,
    reference_action, resolve_followup,
)
from app.grounded_answer import GroundedAnswer
from app.image_search import images_declined, prepare_image_search
from app.model_usage import measure_model
from app.nearby import NearbySearch, NearbySearchRequest, nearby_answer, requests_home, trade_lookup_only
from app.news import news_answer, news_notice
from app.ollama import OllamaChat, OllamaClient
from app.product_catalog import (
    RETAIL_TRADES,
    ProductCriteria, online_purchase_requested, product_kind, product_recall, recall_field, repeat_lookup,
)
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
from app.repair_followup import chat_choice_scope, clear_review_state, issue_review_state, read_review_state, read_selection
from app.repair_safety import HAZARD_NOTICES
from app.repair_schema import RepairResult
from app.repetition import RepetitionGuard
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
from app.search_query import MAX_QUERY_LENGTH, explicit_web_search, local_only, normalize_query, validate_public_query
from app.searxng import SearXNGClient
from app.system_context import SystemContext
from app.supabase import SupabaseSession
from app.tool_execution import ToolExecution, ToolServices, plan_tools
from app.tool_schema import FollowupResolution, MemoryDiagnostics, NearbyResult, ToolResults
from app.user_api import AUTH_RESPONSES, OptionalUserSession, require_session
from app.user_context_chat import context_answer
from app.weather import weather_answer, weather_work_advice
from app.web_search import prepare_web_search, search_evidence
from app.work_guidance import SAFETY_PROMPTS

router = APIRouter()
memory_logger = logging.getLogger("app.operations.memory")


async def get_ollama(request: Request) -> OllamaClient:
    return request.app.state.ollama


async def get_search(request: Request) -> SearXNGClient:
    return request.app.state.searxng


async def get_products(request: Request) -> ProductSearchService:
    return request.app.state.products


async def get_analysis(request: Request) -> AnalysisPipeline:
    return request.app.state.analysis


async def get_tool_services(request: Request) -> ToolServices:
    return request.app.state.tools


Ollama = Annotated[OllamaClient, Depends(get_ollama)]
Search = Annotated[SearXNGClient, Depends(get_search)]
Products = Annotated[ProductSearchService, Depends(get_products)]
SpecializedAnalysis = Annotated[AnalysisPipeline, Depends(get_analysis)]
Tools = Annotated[ToolServices, Depends(get_tool_services)]
OLLAMA_ERROR_RESPONSES = {
    502: {"model": ErrorResponse, "description": "Ollama 응답 오류"},
    503: {"model": ErrorResponse, "description": "Ollama 서버 사용 불가"},
    504: {"model": ErrorResponse, "description": "Ollama 타임아웃"},
}
NDJSON = "application/x-ndjson"
_ANSWER_TOKEN_LIMITS = {"conversation": 768, "web": 1400, "symptom": 450, "repair": 720, "visual": 480, "design": 960, "appearance": 512}
_LONG_ANSWER = re.compile(r"코드|스크립트|프로그램|정규식|구현|표로|비교\s*표|상세히|자세히|상세\s*설명|\b(?:source code|full code|table)\b", re.I)
_WEATHER_ADVICE = re.compile(r"(?:공사|시공|현장|작업|장비).{0,24}(?:주의|계획|추천|일정|준비|가능|괜찮|언제|좋은\s*날)")
_REPAIR_SECTION = re.compile(r"(?:교체|수리|보수|조정|설치|청소)\s*(?:방법|순서|과정|하는\s*법|법)|어떻게.{0,14}(?:고쳐|고치|교체)")
_NEARBY_SECTION = re.compile(r"주변|근처|인근|근방|구매처|판매처|철물점|공구점")
_EARLY_END_NOTICE = {
    "repetition": "**답변 중단** · 같은 내용이 반복되어 생성을 중단했습니다. 위 내용은 완성된 답변이 아닙니다.",
    "length": "**답변 중단** · 모델의 출력 한도에 도달했습니다. 위 내용은 완성된 답변이 아닙니다.",
}
CompletionStatus = Literal["complete", "incomplete"]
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
    tools: ToolResults | None = field(default=None, kw_only=True)
    supplement: str = field(default="", kw_only=True)
    trace: ToolExecution | None = field(default=None, kw_only=True, repr=False)
    repair_context_token: str | None = field(default=None, kw_only=True, repr=False)

    def fields(self) -> dict[str, object]:
        return {
            **self.search.model_dump(mode="json", by_alias=True),
            **self.images.model_dump(mode="json", by_alias=True),
            "tools": self.tools.model_dump(mode="json") if self.tools is not None else None,
        }

    def with_supplement(self, answer: str) -> str:
        return "\n\n".join(part for part in (answer, self.supplement) if part)

    def presentation(self, answer: str, reason: str | None, status: CompletionStatus,
                     display: str | None = None) -> dict[str, object]:
        diagnostics = self.trace.diagnostics(self.search.search_status, status, reason) if self.trace else None
        return {
            "display_answer": answer if display is None else display,
            "diagnostics": diagnostics.model_dump(mode="json") if diagnostics else None,
            "repair_context_token": self.repair_context_token,
        }


@dataclass(slots=True)
class PreparedChat(PreparedResponse):
    generation: OllamaChat
    answer_filter: GroundedAnswer
    products: asyncio.Task[ProductSearchMetadata]
    execution: ToolExecution
    started: float


@dataclass(frozen=True, slots=True)
class CompletedChat:
    model: str
    reason: str | None
    status: CompletionStatus
    answer: str
    display_answer: str


@dataclass(slots=True)
class PreparedRepair(PreparedResponse):
    analysis: AnalysisPipeline
    context: RepairContext
    evidence: str
    excerpts: dict[int, str]
    products: ProductSearchService
    search_client: SearXNGClient
    execution: ToolExecution
    nearby_search: NearbySearch = field(kw_only=True)
    user: SupabaseSession | None = field(kw_only=True, repr=False)
    auto_nearby: bool = field(default=False, init=False)
    procedure: ReviewedProcedure | None = None
    nearby_text: str = ""
    followup_action: FollowupAction | None = None

    def complete_answer(self, completion: RepairCompletion) -> str:
        sections = (completion.answer, self.nearby_text)
        if self.tools and self.tools.section_order[:1] == ["nearby"] and not completion.result.hazards:
            sections = tuple(reversed(sections))
        return self.with_supplement("\n\n".join(filter(None, sections)))

    def display(self, completion: RepairCompletion) -> str:
        if self.procedure and self.followup_action == "alternative":
            return completion.answer
        stops = set(completion.result.stop_conditions)
        notices = [HAZARD_NOTICES[hazard] for hazard in self.context.hazards if HAZARD_NOTICES[hazard] not in stops]
        return safety_prefix(" ".join(notices)).strip()

    @property
    def allow_auto_search(self) -> bool:
        return not any(local_only(turn) for turn in self.context.user_turns)

    @property
    def allow_repair_images(self) -> bool:
        return (self.context.body.image_search != "off" and self.allow_auto_search
                and not images_declined(self.context.question.text))

    async def complete(self) -> RepairCompletion:
        completion = await self._diagnose()
        report = completion.result
        body = self.context.body
        if (self.tools is None or self.tools.nearby or self.followup_action or body.product_search == "off"
                or not self.allow_auto_search or report.hazards or report.clarification or report.risk_level == "high"):
            return completion

        keys = ()
        # The wire contract has one nearby slot. Explicit searches take precedence.
        if report.recommended_action == "complex":
            trade = next((term for term in report.service_search if term in SERVICE_TRADES), None)
            if not trade:
                return completion
            query, kind, label = trade, "repair_service", f"{trade} 업체"
        elif (report.recommended_action == "self_repair" and report.risk_level == "low"
              and report.procedure_status in {"reviewed", "validated"} and report.repair_steps):
            stores = {row.item: row.store_types for row in report.purchase_search}
            entries = [supply(item.name, item.id or "", category, report.issue_area,
                              item.purchase_condition, stores.get(item.name, []), False)
                       for category, items in (("part", report.parts), ("tool", report.tools)) for item in items]
            keys = supply_keys(entries)
            if not keys:
                return completion
            first = next(row for row in entries if supply_keys([row]))
            product = product_kind(first.name, report.issue_area)
            query = product.name if product else RETAIL_TRADES[keys[0]].query
            kind, label = "product_store", f"{query} 판매점"
        else:
            return completion
        request = NearbySearchRequest(query=query, location=body.location, home_id=body.home_id,
                                      radius_m=body.nearby_radius_m)
        try:
            nearby = await self.execution.run("nearby", lambda: self.nearby_search.search(request, self.user, supply_trades=keys),
                                              lambda result: result.status)
        except ApiError as error:
            if error.status_code == 401:
                nearby = NearbyResult(status="location_required", kind=kind, location_source="home",
                                      errors=["auth_required"], notice=f"등록한 집 근처 {label} 검색에는 로그인이 필요합니다.")
            else:
                nearby = NearbyResult(status="unavailable", kind=kind, errors=[error.detail.code])
        if nearby.status == "location_required" and not nearby.notice and nearby.location_source != "home":
            nearby.notice = f"{label} 검색을 위해 위치를 선택한 뒤 이 답변에서 ‘다시 질문하기’를 눌러 주세요."
        self.tools.nearby = nearby
        self.tools.section_order = ["repair", "nearby"]
        self.auto_nearby = True
        self.nearby_text = nearby.notice if nearby.status == "location_required" and nearby.notice else nearby_answer(nearby)
        return completion

    async def _diagnose(self) -> RepairCompletion:
        if self.procedure is not None:
            completion = await self.execution.run("repair_procedure", lambda: complete_procedure(
                self.procedure, self.analysis.guides, self.search_client,
                include_images=(self.followup_action not in {"tools", "purchase", "alternative"}
                                and self.allow_repair_images),
            ), lambda _: "reviewed")
            self.images = completion.guide_images or self.images
            if self.followup_action == "photos" and not self.images.images:
                notice = ("이미지 검색을 끈 상태입니다." if not self.allow_repair_images else
                          "수리 단계와 출처를 확인할 수 있는 추가 사진을 확보하지 못했습니다.")
                completion.result.limitations.append(notice)
                completion.answer += f"\n\n{notice}"
            if self.followup_action in {"tools", "purchase", "alternative"}:
                self._focus(completion)
            return completion
        completion = await self.execution.run("repair_analysis", lambda: self.analysis.for_chat(
            self.context, self.search, self.images, self.evidence, self.excerpts,
        ), lambda result: result.result.procedure_status or result.result.analysis_status)
        if self.allow_repair_images:
            await link_chat_steps(completion.result, completion.visual_scope, self.images, self.search_client,
                                  completion.visual_product)
        return completion

    async def find_products(self, report: RepairResult) -> ProductSearchMetadata:
        if self.followup_action in {"photos", "tools", "alternative", "details"}:
            return ProductSearchMetadata()
        if self.followup_action == "purchase" and self.procedure:
            return await self.execution.run("product_search", lambda: self.products.for_chat(
                self.context.body.product_search, self.context.user_turns[-1], history=self.context.user_turns,
                report=report.model_copy(update={"tools": []}), search_images=self.allow_repair_images,
            ), lambda result: result.product_search_status)
        if self.context.body.product_search == "auto" and not self.allow_auto_search:
            return ProductSearchMetadata()
        return await self.execution.run("product_search", lambda: self.products.for_chat(
            self.context.body.product_search, self.context.question.text, history=self.context.user_turns, report=report,
            nearby=bool(self.tools and self.tools.nearby and not self.auto_nearby),
            search_images=self.allow_repair_images,
        ), lambda result: result.product_search_status)

    def _focus(self, completion: RepairCompletion) -> None:
        result = completion.result
        if self.followup_action == "tools":
            items = ", ".join(item.name for item in result.tools)
            completion.answer = f"**{result.issue_area} 교체 준비물**\n\n{items or '검토 가이드에 별도 공구가 필요하지 않습니다.'}"
        elif self.followup_action == "purchase":
            items = ", ".join(item.name for item in result.parts)
            completion.answer = (f"**필요한 부품**\n\n{items}\n\n"
                                 "구매하기 전에 기존 부품과 제조사 설명서의 규격을 비교하세요.")
        else:
            completion.answer = (f"**{result.issue_area}**에는 앞서 안내한 검토 절차를 적용할 수 있습니다. "
                                 "다른 방식이 필요한 경우 제품 모델이나 기존 고정 방식을 알려 주세요.")

    def output_result(self, result: RepairResult) -> RepairResult:
        if not self.procedure or self.followup_action not in {"tools", "purchase", "alternative"}:
            return result
        return result.model_copy(update={
            "repair_steps": [], "tools": result.tools if self.followup_action == "tools" else [],
            "parts": result.parts if self.followup_action == "purchase" else [],
        })


@dataclass(slots=True)
class PreparedText(PreparedResponse):
    model: str
    answer: str
    products: ProductSearchMetadata
    done_reason: str
    display_override: str | None = field(default=None, kw_only=True)

    def display(self) -> str:
        if self.display_override is not None:
            return self.display_override
        if self.done_reason == "product_search":
            return purchase_answer(self.products, cards=True)
        if self.done_reason in {"calculation", "system_time", "weather", "nearby_search"}:
            return ""
        return self.answer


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
    analysis: SpecializedAnalysis,
    limit: Annotated[int | None, Query(ge=1, le=10, description="반환 개수. 설정된 기본값은 5입니다.")] = None,
) -> ImageSearchResponse:
    if searxng.image_enabled:
        reviewed = reviewed_step_image(validate_public_query(query), analysis.guides)
        if reviewed:
            return reviewed
    return await searxng.search_images(query, limit)


@router.get(
    "/api/v1/search/products", summary="온라인 상품 상세 및 판매처 검색",
    description="관련 상품의 상세 주소와 확인된 가격·이미지를 제공합니다. 상세 결과가 없으면 판매처 검색이나 가격 비교 링크를 반환합니다.",
    responses=SEARCH_ERROR_RESPONSES,
)
async def search_products(
    query: Annotated[str, Query(min_length=1, max_length=MAX_QUERY_LENGTH, description="공개 상품명 및 선택 조건")],
    products: Products,
    limit: Annotated[int | None, Query(ge=1, le=10, description="최대 반환 건수. 기본 설정은 5입니다.")] = None,
) -> ProductSearchResponse:
    return await products.search_direct(query, limit)


@router.post("/api/v1/search/nearby", summary="본인 집 또는 지정한 공개 위치 주변의 판매점·수리업체 검색",
             responses=AUTH_RESPONSES)
async def search_nearby(
    payload: NearbySearchRequest, response: Response, tools: Tools, session: Annotated[SupabaseSession, Depends(require_session)],
) -> NearbyResult:
    response.headers.update({"Cache-Control": "no-store", "Vary": "Authorization"})
    return await tools.nearby.search(payload, session)


async def open_chat(
    body: ChatRequest, ollama: Ollama, search: Search, products: Products, user: OptionalUserSession,
    analysis: SpecializedAnalysis, tools: Tools,
) -> AsyncIterator[PreparedChat | PreparedRepair | PreparedText]:
    execution = ToolExecution(diagnostics_allowed=bool(user and user.user_id in ollama.settings.web_test_user_ids))
    with measure_model(execution.usage):
        async with aclosing(_prepare_chat(body, ollama, search, products, user, analysis, tools, execution)) as prepared:
            async for session in prepared:
                session.trace = execution
                yield session


async def _remember_product(
    body: ChatRequest, user: OptionalUserSession, ollama: Ollama, turns: list[str], execution: ToolExecution,
    trace: MemoryDiagnostics,
) -> ProductCriteria | None:
    subject, refinements, recalled = product_reference(turns)
    changing = reference_action(turns[-1]) == "product_filter"
    product = prior_product(turns[:-1], subject, trace, scan=recalled)
    if product:
        trace.status = "request_history"
        return product.refine(turns[-1]) if changing else product
    settings = ollama.settings
    if body.memory != "auto":
        trace.status = "opted_out"
        return None
    if not settings.chat_memory_enabled:
        trace.status = "disabled"
        return None
    if not user or not body.conversation_id:
        trace.status = "anonymous" if not user else "missing_room"
        return None
    if len(turns) > 1 and not recalled and not refinements and not repeat_lookup(turns[-2]):
        trace.status = "topic_changed"
        return None
    started = monotonic()
    memory = ChatMemory(user, body.conversation_id, turns[-1], settings.chat_memory_timeout)
    current, *others = await memory.product_rooms(subject, trace)
    if len(turns) == 1 and current:
        subject, refinements, recalled = product_reference([*current, *turns])
    product = prior_product(current, subject, trace, scan=recalled)
    candidates = []
    if product:
        candidates = [product]
        if len(turns) == 1:
            refinements = []  # Already applied by prior_product from the stored turns.
    elif recalled:
        candidates = [item for room in others if (item := prior_product(room, subject, trace, scan=True))]
    if changing:
        refinements.append(turns[-1])
    for refinement in refinements:
        candidates = [item.refine(refinement) for item in candidates]
    selected = common_product(candidates, trace)
    if selected:
        trace.status = "current_room" if product else "related_rooms"
    execution.record("chat_memory", "used" if selected else "not_used" if memory.available else "unavailable", started)
    return selected


async def _prepare_chat(
    body: ChatRequest, ollama: Ollama, search: Search, products: Products, user: OptionalUserSession,
    analysis: SpecializedAnalysis, tools: Tools, execution: ToolExecution,
) -> AsyncIterator[PreparedChat | PreparedRepair | PreparedText]:
    started = execution.started
    system_context = SystemContext.capture(ollama.settings.system_timezone)
    question = analyze_question(body.messages)
    original_question = question.text
    user_turns = [message.content for message in body.messages if message.role == "user"]
    user_id = user.user_id if user else None
    choice_scope = chat_choice_scope(body.conversation_id, user_id)
    followup = resolve_followup(question.text, user_turns[:-1]) if body.clarification_answer is None else None
    if body.clarification_answer is None and not (question.work or question.company or question.visual):
        recall = product_recall(question.text)
        repeat = repeat_lookup(question.text)
        unresolved = followup and followup.action == "product_filter" and not followup.target
        if recall or repeat or unresolved:
            trace = MemoryDiagnostics(enabled=ollama.settings.chat_memory_enabled,
                                      field=recall_field(question.text) if recall else "product")
            execution.memory = trace
            product = await _remember_product(body, user, ollama, user_turns, execution, trace)
            memory_logger.info("product_memory %s", trace.model_dump_json(exclude_none=True))
            if recall or trace.status == "ambiguous":
                yield PreparedText(body.stream, SearchMetadata(), ImageSearchMetadata(), ollama.settings.ollama_model,
                                   recalled_product_answer(product, question.text, trace), ProductSearchMetadata(),
                                   "chat_memory" if product else "context_required", tools=execution.results)
                return
            if product:
                followup = Followup("product_filter", target=product.kind.name, product=product)
            elif repeat and (len(user_turns) == 1 or product_recall(user_turns[-2])):
                followup = Followup("product_filter")
    review_state = None
    if followup is not None:
        if followup.target is None and (followup.action not in {"details", "alternative"} or len(user_turns) == 1):
            execution.results.followup = FollowupResolution(action=followup.action, status="clarification_required")
            answer = {
                "weather_day": "어느 지역의 날씨를 확인할까요?",
                "allowance": "여유분을 적용할 시공 면적과 자재 규격을 알려 주세요.",
                "product_filter": "어떤 상품을 찾으시나요? 품목명과 필요한 규격을 알려 주세요.",
            }.get(followup.action, "어떤 제품이나 수리 방법을 말씀하시는지 알려 주세요.")
            yield PreparedText(body.stream, SearchMetadata(), ImageSearchMetadata(), ollama.settings.ollama_model,
                               answer, ProductSearchMetadata(), "context_required", tools=execution.results)
            return
        if followup.target:
            execution.results.followup = FollowupResolution(action=followup.action, subject=followup.target, status="resolved")
            if followup.text:
                question = analyze_question([body.messages[-1].model_copy(update={"content": followup.text})])
                question = replace(question, visual=followup.action == "photos" or question.visual)
            if followup.lighting and followup.action != "safety_update":
                review_state = read_review_state(body.repair_context_token, body.conversation_id, user_id, user_turns[:-1])
            if followup.product and followup.action != "photos":
                listings = await execution.run("product_search", lambda: products.for_chat(
                    body.product_search, original_question, history=user_turns, criteria=followup.product,
                    search_images=body.image_search != "off",
                ), lambda result: result.product_search_status)
                yield PreparedText(body.stream, SearchMetadata(), ImageSearchMetadata(), ollama.settings.ollama_model,
                                   purchase_answer(listings), listings, "product_search", tools=execution.results)
                return
    selection = None
    if body.clarification_answer is not None:
        previous = [message for message in body.messages[:-1] if message.role == "user"]
        selection = read_selection(body.clarification_answer, [message.content for message in previous], scope=choice_scope)
        # An old button cannot confirm conditions for a newly typed fault.
        if question.text != normalize_query(selection.label) and standalone_report(question.text):
            selection = None
    if selection is not None:
        prior = analyze_question(previous)
        question = replace(
            question, intent="repair" if question.intent == "repair" else "symptom",
            risk=question.risk or prior.risk, web=question.web if question.intent == "repair" else False,
        )
        if (selection.flow == "lighting" and selection.value == "bulb_conditions_confirmed"
                and reference_action(prior.text) == "photos"):
            question = replace(question, visual=True)

    calculations = Calculations()
    if selection is None:
        previous_user_turn = user_turns[-2] if len(user_turns) > 1 else ""
        calculation_text = question.text if followup and followup.action == "allowance" else body.messages[-1].content
        calculations = plan_calculations(calculation_text, system_context, previous_user_turn=previous_user_turn)
        if calculations.results:
            execution.results.calculations = list(calculations.results)
            clock_only = all(result.operation == "date_time" for result in calculations.results)
            status = next((result.status for result in calculations.results if result.status != "success"), "success")
            execution.record("date_time" if clock_only else "calculation", status, started)
            if not calculations.remainder:
                yield PreparedText(body.stream, SearchMetadata(), ImageSearchMetadata(), ollama.settings.ollama_model,
                                   calculations.answer, ProductSearchMetadata(), "system_time" if clock_only else "calculation",
                                   tools=execution.results)
                return

    normalized = [normalize_query(turn) for turn in user_turns]
    continuing = bool(followup and followup.lighting)
    if continuing:
        normalized = [turn for turn in normalized[:-1] if reference_action(turn) is None] + normalized[-1:]
    lighting = (resume_reviewed_lighting(review_state, original_question) if review_state else
                lighting_facts(normalized, selection, continuing=continuing))
    if continuing and lighting is None:
        lighting = lighting_facts([question.text], None)
    if continuing and lighting and review_state is None:
        lighting = replace(lighting, conditions_confirmed=False)
    route = None
    if not lighting and not selection and body.clarification_answer is None and not followup:
        route = await classify_method(ollama, question, system_context)
        if route.method:
            question = replace(question, intent="repair")
    repair = (repair_context(body, question, selection, system_context, lighting, choice_scope=choice_scope)
              if is_repair_question(question, selection, lighting) else None)
    restricted = bool(repair.hazards if repair else question.risk)
    if restricted:
        clear_review_state(body.conversation_id, user_id)
    plan = plan_tools(question, system_context, repair=bool(repair), restricted=restricted)
    # A trade name can itself contain a risk keyword. Only route exact directory requests here.
    if selection is None and not followup and trade_lookup_only(question.text):
        plan = replace(plan, nearby=True)
        repair = None
    online = online_purchase_requested(question.text) and body.product_search != "off" and not local_only(question.text)
    private_answer = await context_answer(
        question.text, body.location, user, allow_local=plan.nearby and not repair and not plan.weather
        and not online and not tools.nearby.enabled and body.home_id is None and not requests_home(question.text), weather=plan.weather,
    )
    if private_answer is not None:
        text, reason = private_answer
        if reason == "location_context":
            execution.results.nearby = NearbyResult(status="unconfigured", errors=["kakao_unconfigured"])
        execution.record("user_context", reason, started)
        yield PreparedText(body.stream, SearchMetadata(), ImageSearchMetadata(), ollama.settings.ollama_model,
                           text, ProductSearchMetadata(), reason, tools=execution.results, supplement=calculations.answer)
        return

    procedure = (select_procedure(repair, analysis.guides, ollama.settings.ollama_model,
                                  previous_guide=review_state.guide_id if review_state else None,
                                  method=route if route and route.method else None) if repair else None)
    if continuing and procedure is None and not restricted and lighting and lighting.can_replace:
        # An expired or retired guide must go through the current confirmation flow.
        repair.lighting = replace(lighting, conditions_confirmed=False)
    if followup and followup.action == "photos" and repair and not continuing and not restricted and procedure is None:
        yield PreparedText(body.stream, SearchMetadata(), ImageSearchMetadata(), ollama.settings.ollama_model,
                           "연결할 검토 수리 절차를 확인하지 못했습니다. 제품 종류와 사진이 필요한 작업 단계를 알려 주세요.",
                           ProductSearchMetadata(), "context_required", tools=execution.results)
        return
    freshness = plan.freshness
    supplements = [calculations.answer] if calculations.results else []
    weather_advice = ""
    nearby_text = ""
    if plan.weather and not local_only(question.text):
        weather = await execution.run(
            "weather", lambda: tools.weather.report(question.text, body.location, system_context, user=user, home_id=body.home_id),
            lambda result: result.status,
        )
        execution.results.weather = weather
        other = fresh_search(question.text, system_context, include_weather=False)
        weather_day = freshness.context.today if freshness is not None else system_context.today
        needs_dated_forecast = (weather.requested_start_date != weather_day or weather.requested_end_date != weather_day
                                or "kma_invalid_date" in weather.errors)
        if not repair and _WEATHER_ADVICE.search(question.text):
            weather_advice = weather_work_advice(weather, question.text)
        weather_text = "\n\n".join(part for part in (weather_answer(weather), weather_advice) if part)
        if other is not None and other.topic == "news":
            freshness = other
            supplements.append(weather_text)
        elif weather_advice or weather.status in {"success", "partial", "location_required"} or needs_dated_forecast:
            if not plan.nearby and not repair:
                yield PreparedText(body.stream, SearchMetadata(), ImageSearchMetadata(), ollama.settings.ollama_model,
                                   weather_text, ProductSearchMetadata(), "weather", tools=execution.results,
                                   supplement="\n\n".join(supplements), display_override=weather_advice)
                return
            freshness = None
            supplements.append(weather_text)

    if plan.nearby:
        try:
            nearby = await execution.run("nearby", lambda: tools.nearby.search(
                NearbySearchRequest(query=question.text[:4000], location=body.location, home_id=body.home_id,
                                    radius_m=body.nearby_radius_m), user,
            ), lambda result: result.status)
        except ApiError as error:
            combined = repair or online or plan.weather or calculations.results or (freshness and freshness.topic == "news")
            if not combined:
                raise
            if error.status_code == 401:
                nearby = NearbyResult(status="location_required", location_source="home", errors=["auth_required"],
                                      notice="등록한 집 주변 구매처를 보려면 로그인해 주세요.")
            elif (repair or online) and error.status_code in {403, 502, 503, 504}:
                nearby = NearbyResult(status="unavailable", errors=[error.detail.code], notice="주변 업체를 확인하지 못했습니다.")
            else:
                raise
        execution.results.nearby = nearby
        nearby_text = "등록한 집 주변 구매처를 보려면 로그인해 주세요." if "auth_required" in nearby.errors else nearby_answer(nearby)
        if not repair and freshness is None:
            if online:
                listings = await execution.run(
                    "product_search", lambda: products.for_chat(
                        body.product_search, question.text, history=user_turns, nearby=True, search_images=body.image_search != "off",
                    ),
                    lambda result: result.product_search_status,
                )
                yield PreparedText(body.stream, SearchMetadata(), ImageSearchMetadata(), ollama.settings.ollama_model,
                                   purchase_answer(listings), listings, "product_search", tools=execution.results,
                                   supplement="\n\n".join([*supplements, nearby_text]), display_override=weather_advice or None)
                return
            yield PreparedText(body.stream, SearchMetadata(), ImageSearchMetadata(), ollama.settings.ollama_model,
                               nearby_text, ProductSearchMetadata(), "nearby_search", tools=execution.results,
                               supplement="\n\n".join(supplements), display_override=weather_advice or None)
            return
        if repair:
            repair_at, nearby_at = _REPAIR_SECTION.search(question.text), _NEARBY_SECTION.search(question.text)
            execution.results.section_order = (["nearby", "repair"] if repair_at and nearby_at and nearby_at.start() < repair_at.start()
                                               else ["repair", "nearby"])
        else:
            supplements.append(nearby_text)
    supplement = "\n\n".join(supplements)
    if freshness is not None:
        question = replace(question, web=True, needs_facts=True)
    purchasing = not repair and freshness is None and question.intent == "product"
    if purchasing and not explicit_web_search(question.text):
        question = replace(question, web=False)
    search_body = body
    if repair and repair.hazards:
        question = replace(question, web=False)
        search_body = body.model_copy(update={"web_search": "off", "image_search": "off"})
    elif repair and (question.web is None or repair.needs_issue_area):
        question = replace(question, web=False)
    if procedure is not None or continuing:
        search_body = search_body.model_copy(update={"image_search": "off"})
        if body.web_search == "auto" or continuing:
            question = replace(question, web=False)
    if followup is not None and followup.target and followup.action == "photos":
        search_body = search_body.model_copy(update={"web_search": "off"})
    web_task = asyncio.create_task(execution.run("web_search", lambda: prepare_web_search(
        search_body, question, search, ollama, system_context=system_context, freshness=freshness,
        repair=repair.facts if repair and not freshness else None,
    ), lambda result: result[0].search_status))
    image_task = asyncio.create_task(execution.run("image_search", lambda: prepare_image_search(search_body, question, search),
                                                 lambda result: result.image_search_status))
    try:
        (metadata, news), images = await asyncio.gather(web_task, image_task)
    finally:
        for task in (web_task, image_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(web_task, image_task, return_exceptions=True)

    execution.results.news = news
    evidence, excerpts = ("", {}) if restricted else search_evidence(metadata, ollama.settings.ollama_num_ctx, news=news)
    if metadata.search_used and not excerpts:
        metadata = metadata.model_copy(update={"search_used": False})
    if repair:
        token = None
        if (body.conversation_id is not None and procedure and procedure.guide.required_confirmation
                and repair.lighting and repair.lighting.can_replace and repair.lighting.fixture):
            facts = repair.lighting
            token = issue_review_state(body.conversation_id, user_id, user_turns, guide_id=procedure.guide.id,
                                       fixture=facts.fixture, scope=facts.scope, flicker=facts.flicker, previous=review_state)
        yield PreparedRepair(body.stream, metadata, images, analysis, repair, evidence, excerpts, products, search,
                             execution, procedure, nearby_text, followup.action if followup and followup.target else None,
                             nearby_search=tools.nearby, user=user, tools=execution.results,
                             supplement=supplement, repair_context_token=token)
        return
    if followup and followup.product and followup.action == "photos":
        answer = (f"{followup.product.kind.name} 참고 이미지입니다." if images.images
                  else f"{followup.product.kind.name}의 관련 이미지를 확인하지 못했습니다.")
        yield PreparedText(body.stream, metadata, images, ollama.settings.ollama_model,
                           answer, ProductSearchMetadata(), "product_images", tools=execution.results)
        return
    if news and news.articles:
        visible = "\n\n".join(part for part in (news_notice(news), weather_advice) if part)
        yield PreparedText(body.stream, metadata, images, ollama.settings.ollama_model,
                           news_answer(news), ProductSearchMetadata(), "news", tools=execution.results,
                           supplement=supplement, display_override=visible)
        return
    if freshness and freshness.topic == "weather" and excerpts:
        notice = freshness.evidence_notice()
        renderer = GroundedAnswer(question, body.messages, excerpts, check_references=True, image_count=0,
                                  web_attempted=True, freshness_notice=notice)
        quoted = renderer.feed("".join(f"[[{source_id}]]\n" for source_id in excerpts), final=True)
        weather = execution.results.weather
        answer = "\n\n".join(part for part in (weather_answer(weather) if weather else "", quoted) if part)
        yield PreparedText(body.stream, metadata, images, ollama.settings.ollama_model,
                           answer, ProductSearchMetadata(), "weather_search_summary", tools=execution.results,
                           supplement=supplement, display_override=notice)
        return
    if freshness is not None and not excerpts:
        weather = execution.results.weather
        answer = news.notice if news and news.notice else freshness.limitation()
        if freshness.topic == "weather" and weather and weather.status in {"unconfigured", "unavailable"}:
            answer = weather_answer(weather) + "\n\n" + answer
        yield PreparedText(body.stream, metadata, images, ollama.settings.ollama_model,
                           answer, ProductSearchMetadata(), "freshness_unverified",
                           tools=execution.results, supplement=supplement,
                           display_override="\n\n".join((answer, weather_advice)) if weather_advice else None)
        return

    if purchasing:
        listings = await execution.run("product_search", lambda: products.for_chat(
            body.product_search, question.text, history=user_turns, search_images=body.image_search != "off",
        ), lambda result: result.product_search_status)
        answer = purchase_answer(listings)
        yield PreparedText(body.stream, metadata, images, ollama.settings.ollama_model, answer, listings, "product_search",
                           tools=execution.results, supplement=supplement)
        return

    prompts = [WM_AI_SYSTEM_PROMPT]
    model_body = body.model_copy(update={"stream": True})
    if calculations.results:
        prompts.append(calculations.system_prompt())
        last = body.messages[-1].model_copy(update={"content": calculations.remainder})
        model_body = model_body.model_copy(update={"messages": [*body.messages[:-1], last]})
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
    settings = ollama.settings
    num_predict = min(settings.chat_max_tokens, _ANSWER_TOKEN_LIMITS.get(question.intent, settings.chat_max_tokens))
    if question.company:
        num_predict = min(240, num_predict)
    elif _LONG_ANSWER.search(question.text) and not question.work:
        num_predict = settings.chat_long_max_tokens

    system_prompt = "\n\n".join(prompts)
    latest = model_body.messages[-1]
    output_reserve = min(num_predict, settings.ollama_num_ctx // 3)
    extra_budget = max(0, settings.ollama_num_ctx - output_reserve - 64 - estimated_tokens(
        "\n\n".join((system_prompt, system_context.system_prompt(), latest.content, evidence)),
    ))
    history_budget = min(settings.chat_history_max_tokens, extra_budget)
    memory = None
    recalled = RecalledConversation()
    memory_started = monotonic()
    if (settings.chat_memory_enabled and user is not None and body.conversation_id is not None and body.memory == "auto"
            and question.intent in {"knowledge", "conversation"} and not question.company and not question.risk
            and freshness is None and metadata.search_status == "skipped" and images.image_search_status == "skipped"):
        memory = ChatMemory(user, body.conversation_id, body.messages[-1].content, settings.chat_memory_timeout)
        if extra_budget:
            recalled = await memory.recall(include_current=history_budget > 0 and len(body.messages) == 1)

    model_messages, history_used = recent_messages(
        [*recalled.current, latest] if recalled.current else model_body.messages, history_budget,
    )
    memory_prompt = recalled.related_prompt(min(settings.chat_memory_max_tokens, extra_budget - history_used))
    if memory_prompt:
        system_prompt += "\n\n" + memory_prompt
    if memory is not None and extra_budget:
        used = memory_prompt or (recalled.current and len(model_messages) > 1)
        execution.record("chat_memory", "used" if used else "not_used" if memory.available else "unavailable", memory_started)
    model_body = model_body.model_copy(update={"messages": model_messages})

    product_task = asyncio.create_task(execution.run("product_search", lambda: products.for_chat(
        "off" if question.company else body.product_search, question.text, history=user_turns,
        search_images=body.image_search != "off",
    ), lambda result: result.product_search_status))
    try:
        model_start = monotonic()
        async with ollama.open_chat(
            model_body, system_prompt=system_prompt, evidence=evidence,
            temperature=0.2 if excerpts or question.work or question.company or question.visual else None,
            num_predict=num_predict, repeat_penalty=settings.chat_repeat_penalty, system_context=system_context,
        ) as generation:
            yield PreparedChat(
                stream=body.stream, search=metadata, images=images, generation=generation,
                answer_filter=GroundedAnswer(
                    question, body.messages, excerpts, check_references=filter_links, image_count=len(images.images),
                    web_attempted=metadata.search_query is not None,
                    freshness_notice=freshness.evidence_notice() if freshness else "",
                    calculated_answer=calculations.answer,
                ),
                products=product_task, tools=execution.results, execution=execution, started=model_start, supplement=supplement,
            )
    finally:
        if not product_task.done():
            product_task.cancel()
        await asyncio.gather(product_task, return_exceptions=True)


def ndjson_line(data: dict[str, object]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"


def done_event(
    session: PreparedResponse, model: str, reason: str | None, answer: str, products: ProductSearchMetadata,
    repair_result: RepairResult | None = None, *, completion_status: CompletionStatus = "complete",
    display_answer: str | None = None,
) -> str:
    return ndjson_line({
        "type": "done", "model": model, "done_reason": reason, "answer": answer, **session.fields(),
        **session.presentation(answer, reason, completion_status, display_answer),
        "completion_status": completion_status,
        **products.model_dump(mode="json"),
        "repair_result": repair_result.model_dump(mode="json") if repair_result is not None else None,
    })


async def generated_chat(session: PreparedChat) -> AsyncIterator[str | CompletedChat]:
    answer_parts = []
    guard = RepetitionGuard()
    try:
        async with aclosing(session.generation.chunks()) as chunks:
            async for chunk in chunks:
                verified = guard.feed(chunk.message.content, final=chunk.done)
                ended = chunk.done or guard.stopped
                if ended:
                    await session.generation.aclose()
                content = session.answer_filter.feed(verified, final=ended)
                if content:
                    answer_parts.append(content)
                    yield content
                if ended:
                    reason = "repetition" if guard.stopped else chunk.done_reason
                    if reason == "max_tokens":
                        reason = "length"
                    session.execution.record("model", reason or "complete", session.started)
                    answer = "".join(answer_parts)
                    notice = _EARLY_END_NOTICE.get(reason or "")
                    combined = session.with_supplement(answer)
                    if notice:
                        combined = "\n\n".join(part for part in (combined, notice) if part)
                    if extra := combined[len(answer):]:
                        yield extra
                    display = session.answer_filter.display_answer
                    if notice:
                        display = "\n\n".join(part for part in (display, notice) if part)
                    yield CompletedChat(chunk.model, reason, "incomplete" if notice else "complete", combined, display)
                    return
    except ApiError as error:
        session.execution.record("model", error.detail.code, session.started)
        raise
    finally:
        await session.generation.aclose()


async def generated_chat_products(session: PreparedChat, completion: CompletedChat) -> ProductSearchMetadata:
    if completion.reason == "repetition":
        if not session.products.done():
            session.products.cancel()
        result, = await asyncio.gather(session.products, return_exceptions=True)
        return result if isinstance(result, ProductSearchMetadata) else ProductSearchMetadata()
    return await session.products


async def chat_events(session: PreparedChat) -> AsyncIterator[str]:
    try:
        async with aclosing(generated_chat(session)) as events:
            async for event in events:
                if isinstance(event, CompletedChat):
                    products = await generated_chat_products(session, event)
                    yield done_event(session, event.model, event.reason, event.answer, products,
                                     completion_status=event.status, display_answer=event.display_answer)
                else:
                    yield ndjson_line({"type": "delta", "content": event})
    except ApiError as exc:
        yield ndjson_line({"type": "error", "error": exc.detail.model_dump()})


async def repair_events(session: PreparedRepair) -> AsyncIterator[str]:
    notice = safety_prefix(session.context.safety_notice)
    if notice:
        yield ndjson_line({"type": "delta", "content": notice})
    try:
        completion = await session.complete()
        answer = session.complete_answer(completion)
        content = answer.removeprefix(notice) if notice else answer
        if content:
            yield ndjson_line({"type": "delta", "content": content})
        products = await session.find_products(completion.result)
        yield done_event(session, completion.model, completion.done_reason, answer, products, session.output_result(completion.result),
                         display_answer=session.display(completion))
    except ApiError as exc:
        yield ndjson_line({"type": "error", "error": exc.detail.model_dump()})


async def text_events(session: PreparedText) -> AsyncIterator[str]:
    answer = session.with_supplement(session.answer)
    yield ndjson_line({"type": "delta", "content": answer})
    yield done_event(session, session.model, session.done_reason, answer, session.products, display_answer=session.display())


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
    private = ("authorization" in request.headers or bool(session.tools and session.tools.nearby)
               or (isinstance(session, PreparedText) and session.done_reason != "product_search"))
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
    completion_status: CompletionStatus = "complete"
    if isinstance(session, PreparedRepair):
        completion = await session.complete()
        answer, repair_result = session.complete_answer(completion), session.output_result(completion.result)
        listings = await session.find_products(completion.result)
        model, reason = completion.model, completion.done_reason
        display = session.display(completion)
    elif isinstance(session, PreparedText):
        answer, listings = session.answer, session.products
        model, reason = session.model, session.done_reason
        display = session.display()
    else:
        async with aclosing(generated_chat(session)) as events:
            async for event in events:
                if isinstance(event, CompletedChat):
                    break
            else:
                raise ApiError(502, "ollama_invalid_response", "Ollama 응답이 완료되기 전에 종료됐습니다.")
        answer = event.answer
        listings = await generated_chat_products(session, event)
        model, reason, completion_status = event.model, event.reason, event.status
        display = event.display_answer
    if isinstance(session, PreparedText):
        answer = session.with_supplement(answer)
    return ChatResponse(
        model=model,
        message=AssistantMessage(role="assistant", content=answer),
        done_reason=reason,
        completion_status=completion_status,
        answer=answer,
        repair_result=repair_result,
        tools=session.tools,
        **session.presentation(answer, reason, completion_status, display),
        **session.search.model_dump(),
        **session.images.model_dump(),
        **listings.model_dump(),
    )
