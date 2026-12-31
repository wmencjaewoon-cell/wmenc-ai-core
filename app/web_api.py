"""JWT-gated web testing routes. Specialist analyses do not create Market jobs."""

from collections.abc import AsyncGenerator, AsyncIterator
from hashlib import sha256
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from app import api
from app.as_analysis.analysis_pipeline import AnalysisGenerationError
from app.as_analysis.analysis_schema import PurchaseSearch
from app.as_analysis.analyzer import MAX_IMAGES, MAX_IMAGE_BYTES, MAX_VIDEO_BYTES, analyze_media
from app.as_analysis.diagnostics import AnalysisTrace
from app.as_analysis.market import MIME_EXTENSIONS, AnalysisSymptoms
from app.as_analysis.visuals import RepairVisuals, build_visuals
from app.as_analysis.resources import ReportResources, report_resources
from app.user_schema import LocationInput
from app.config import Settings
from app.errors import ApiError
from app.repair_followup import read_selection, sign_choices
from app.repair_schema import ClarificationSelection, Difficulty, RiskLevel
from app.schemas import ChatResponse, ErrorDetail, ErrorResponse
from app.supabase import SupabaseSession
from app.user_api import AUTH_RESPONSES, require_session, user_context

_CACHE_HEADERS = {"Cache-Control": "no-store", "Vary": "Authorization"}
_MAX_MULTIPART_BYTES = MAX_IMAGE_BYTES * MAX_IMAGES + MAX_VIDEO_BYTES + 128 * 1024


def _enabled(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    if not settings.web_test_enabled:
        raise ApiError(404, "web_test_disabled", "웹 테스트 API가 비활성화되어 있습니다.")
    return settings


async def _web_user(
    request: Request, response: Response, settings: Annotated[Settings, Depends(_enabled)],
    session: Annotated[SupabaseSession, Depends(require_session)],
) -> AsyncIterator[SupabaseSession]:
    if not settings.web_allow_all_users and session.user_id not in settings.web_test_user_ids:
        raise ApiError(403, "web_test_forbidden", "승인된 테스트 계정으로 로그인해 주세요.")
    with request.app.state.web_limits.reserve(session.user_id):
        response.headers.update(_CACHE_HEADERS)
        yield session


_web_access = Depends(_web_user, scope="request")
WebUser = Annotated[SupabaseSession, _web_access]
router = APIRouter(
    prefix="/api/v1/web", tags=["웹 테스트"], dependencies=[_web_access],
    responses={**AUTH_RESPONSES, 429: {"model": ErrorResponse, "description": "계정별 웹 요청 한도 또는 모델 실행 한도 초과"}},
)
router.add_api_route("/chat", api.chat, methods=["POST"], response_model=ChatResponse, summary="웹 테스트 채팅 및 NDJSON",
                     responses={200: {"content": {api.NDJSON: {"schema": {"type": "string"}}}},
                                **api.OLLAMA_ERROR_RESPONSES})
router.add_api_route("/search/web", api.search_web, methods=["GET"], responses=api.SEARCH_ERROR_RESPONSES)
router.add_api_route("/search/images", api.search_images, methods=["GET"], responses=api.SEARCH_ERROR_RESPONSES)
router.add_api_route("/search/products", api.search_products, methods=["GET"], responses=api.SEARCH_ERROR_RESPONSES)
router.add_api_route("/search/nearby", api.search_nearby, methods=["POST"], summary="웹 채팅의 주변 판매점·수리업체 검색")
router.add_api_route("/user/context", user_context, methods=["GET"], summary="웹 테스트의 본인 사용자 정보")


class WebAnalysisRequest(AnalysisSymptoms):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    clarification_answer: ClarificationSelection | None = None
    include_images: bool = True
    include_purchase_links: bool = True
    location: LocationInput | None = None
    home_id: UUID | None = None


class WebChoice(BaseModel):
    id: str
    value: str
    label: str


class WebClarification(BaseModel):
    id: str
    question: str
    options: list[WebChoice]


class SpecialistReport(BaseModel):
    issue_area: str
    problem_summary: str
    observations: list[str]
    possible_causes: list[str]
    hazards: list[str]
    safety_uncertain: bool
    risk_level: RiskLevel
    difficulty: Difficulty
    can_self_repair: bool | None
    recommended_action: Literal["self_repair", "complex", "expert_required", "needs_more_info", "emergency"]
    repairability: Literal["repair_possible", "replacement_possible", "unknown"]
    reason: str
    follow_up_questions: list[str]
    limitations: list[str]
    stop_conditions: list[str]
    safe_checks: list[str]
    professional_checks: list[str]
    likely_parts: list[str]
    professional_tools: list[str]
    repair_overview: list[str]
    purchase_search: list[PurchaseSearch]
    service_search: list[str]
    guide_key: str | None


class WebAnalysisResult(RepairVisuals):
    test_id: UUID
    mode: Literal["web_test"] = "web_test"
    status: Literal["completed", "needs_more_info", "limited", "emergency", "failed"]
    elapsed_seconds: float
    report: SpecialistReport | None = None
    resources: ReportResources | None = None
    clarification: WebClarification | None = None
    diagnostics: AnalysisTrace
    error: ErrorDetail | None = None


_ANALYSIS_RESPONSES = {
    status: {"model": WebAnalysisResult | ErrorResponse, "description": description}
    for status, description in (
        (400, "첨부 또는 분석 입력 오류"), (429, "계정별 웹 요청 한도 또는 모델 실행 한도 초과"), (502, "진단 결과 또는 연결 오류"),
        (503, "인증 서버 또는 모델 사용 불가"), (504, "응답 제한 시간 초과"),
    )
}


async def _analyze(
    payload: WebAnalysisRequest, photos: list[bytes], videos: list[bytes], response: Response,
    analysis: api.SpecializedAnalysis, search: api.Search, session: SupabaseSession, tools: api.Tools,
) -> WebAnalysisResult:
    test_id, started = uuid4(), monotonic()
    if payload.location is not None and payload.home_id is not None:
        raise ApiError(422, "as_location_conflict", "집과 검색 위치 중 하나만 선택해 주세요.")
    description = payload.analysis_description()
    context = ["web-specialist", str(session.user_id), description,
               *("photo:" + sha256(photo).hexdigest() for photo in photos),
               *("video:" + sha256(video).hexdigest() for video in videos)]
    answer = selected = None
    if payload.clarification_answer:
        selected = read_selection(payload.clarification_answer, context)
        answer = {"question": selected.question, "value": selected.value, "label": selected.label}
    trace = AnalysisTrace(model=analysis.ollama.settings.ollama_model)
    try:
        outcome = await analyze_media(analysis, description, photos, videos, clarification_answer=answer,
                                      analysis_id=test_id, trace=trace, selection=selected)
    except (ApiError, AnalysisGenerationError) as error:
        failure = error if isinstance(error, ApiError) else ApiError(502, "diagnosis_unusable", str(error))
        response.status_code = failure.status_code
        return WebAnalysisResult(test_id=test_id, status="failed", elapsed_seconds=monotonic() - started,
                                 diagnostics=trace, error=failure.detail)

    report = outcome.result
    visuals = await build_visuals(test_id, report, trace, analysis.guides, search, include_images=payload.include_images)
    resources = await report_resources(
        report, visuals, validated=trace.manual_status in {"reviewed_guide", "validated"},
        include_images=payload.include_images,
        online=payload.include_purchase_links and analysis.ollama.settings.product_search_enabled,
        location=payload.location, home_id=payload.home_id, nearby=tools.nearby, session=session,
    )
    card = None
    if report["clarification"]:
        question = report["clarification"]["question"]
        flow = "lighting" if trace.lighting_flow else "repair"
        prior = ()
        if selected and selected.flow == flow:
            entry = (selected.value,) if flow == "lighting" else (selected.question[:80], selected.label[:80])
            prior = (*selected.prior_values, *entry)
        question_id, choices = sign_choices(question, report["clarification"]["options"], context,
                                            prior_values=prior, flow=flow)
        card = WebClarification(id=question_id, question=question, options=[WebChoice(**choice) for choice in choices])
    status = "completed"
    if report["recommended_action"] == "emergency":
        status = "emergency"
    elif card:
        status = "needs_more_info"
    elif trace.manual_status == "unavailable":
        status = "limited"
    report["difficulty"] = "unknown" if trace.manual_status == "unavailable" else trace.difficulty
    unverified_diy = trace.manual_status == "unavailable" and trace.diagnosis_type in {"self_repair", "self_replace"}
    report["can_self_repair"] = None if card or unverified_diy else report["recommended_action"] == "self_repair"
    return WebAnalysisResult(test_id=test_id, status=status, elapsed_seconds=monotonic() - started,
                             report=SpecialistReport.model_validate(report), clarification=card,
                             diagnostics=trace, resources=resources, **visuals.model_dump())


@router.post("/as/analyze", summary="텍스트 전문 A/S 테스트", response_model=WebAnalysisResult,
             responses=_ANALYSIS_RESPONSES)
async def analyze_text(
    payload: WebAnalysisRequest, response: Response, analysis: api.SpecializedAnalysis, search: api.Search, session: WebUser,
    tools: api.Tools,
) -> WebAnalysisResult:
    return await _analyze(payload, [], [], response, analysis, search, session, tools)


async def _upload_stream(request: Request) -> AsyncGenerator[bytes, None]:
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > _MAX_MULTIPART_BYTES:
            raise ApiError(413, "as_media_size", "첨부 요청의 전체 크기가 허용 범위를 초과했습니다.")
        yield chunk


async def _read_media(request: Request) -> tuple[WebAnalysisRequest, list[bytes], list[bytes]]:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise ApiError(415, "as_multipart_required", "multipart/form-data로 요청해 주세요.")
    try:
        form = await MultiPartParser(request.headers, _upload_stream(request), max_fields=1,
                                     max_files=MAX_IMAGES + 1, max_part_size=24_000).parse()
    except (MultiPartException, ClientDisconnect):
        raise ApiError(400, "as_multipart_invalid", "첨부 요청 형식을 확인해 주세요.") from None
    try:
        payload = form.get("payload")
        if not isinstance(payload, str) or set(form.keys()) != {"payload", "files"}:
            raise ApiError(422, "as_media_fields_required", "payload와 files를 함께 입력해 주세요.")
        try:
            parsed = WebAnalysisRequest.model_validate_json(payload)
        except ValidationError:
            raise ApiError(422, "as_payload_invalid", "첨부 분석의 JSON payload 형식을 확인해 주세요.") from None
        photos, videos = [], []
        for file in form.getlist("files"):
            if not isinstance(file, UploadFile) or file.content_type not in MIME_EXTENSIONS:
                raise ApiError(400, "as_media_type", "지원하지 않는 사진 또는 영상 형식입니다.")
            is_video = file.content_type.startswith("video/")
            group = videos if is_video else photos
            limit, maximum = (MAX_VIDEO_BYTES, 1) if is_video else (MAX_IMAGE_BYTES, MAX_IMAGES)
            if len(group) >= maximum:
                raise ApiError(400, "as_media_count", "사진 최대 5장과 영상 최대 1개를 첨부할 수 있습니다.")
            content = await file.read(limit + 1)
            if not 0 < len(content) <= limit:
                raise ApiError(400, "as_media_size", "사진은 10MB, 영상은 30MB 이하로 첨부해 주세요.")
            group.append(content)
        return parsed, photos, videos
    finally:
        await form.close()


@router.post(
    "/as/analyze-media", summary="사진·동영상 전문 A/S 테스트", response_model=WebAnalysisResult,
    openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object", "required": ["payload", "files"], "properties": {
            "payload": {"type": "string", "description": "텍스트 분석 요청을 JSON 문자열로 보냅니다."},
            "files": {"type": "array", "minItems": 1, "maxItems": 6, "items": {"type": "string", "format": "binary"}},
        },
    }}}}}, responses={**_ANALYSIS_RESPONSES, 413: {"model": ErrorResponse}, 415: {"model": ErrorResponse}},
)
async def analyze_media_files(
    request: Request, response: Response, analysis: api.SpecializedAnalysis, search: api.Search, session: WebUser,
    tools: api.Tools,
) -> WebAnalysisResult:
    payload, photos, videos = await _read_media(request)
    return await _analyze(payload, photos, videos, response, analysis, search, session, tools)


class NearbyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    analysis_id: UUID
    home_id: UUID


class NearbyPlace(BaseModel):
    id: str | None = None
    name: str
    distance_m: float
    category: str
    address: str
    phone: str | None = None
    latitude: float
    longitude: float
    features: list[str] = Field(default_factory=list)
    kind: Literal["supplies", "service"]
    matched_items: list[str] = Field(default_factory=list)
    matched_queries: list[str] = Field(default_factory=list)
    intro: str | None = None
    verified: bool | None = None
    accepts_inquiries: bool | None = None
    place_url: str | None = None


class NearbyPlaces(BaseModel):
    internal: list[NearbyPlace]
    external: list[NearbyPlace]
    warning: str | None = None


@router.post("/as/nearby", summary="완료된 본인 Market 분석의 주변 업체 조회")
async def nearby(payload: NearbyRequest, session: WebUser) -> NearbyPlaces:
    result = await session.nearby_as_places(payload.analysis_id, payload.home_id)
    try:
        return NearbyPlaces.model_validate(result)
    except ValidationError:
        raise ApiError(502, "nearby_invalid_response", "주변 업체 검색 응답 형식을 확인할 수 없습니다.") from None
