from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, StringConstraints, field_validator

from app.product_schema import ProductSearchMetadata
from app.repair_schema import ClarificationSelection, RepairResult
from app.tool_schema import ChatDiagnostics, SearchEngineFailure, ToolResults
from app.user_schema import LocationInput

WebSearchMode = Literal["auto", "on", "off"]
WebResultStatus = Literal["success", "partial", "no_results"]
SearchStatus = Literal[
    "skipped", "disabled", "blocked", "no_query", "success", "partial", "no_results",
    "unavailable", "timeout", "error",
]
ImageCategory = Literal["overview", "cause", "tool", "part", "repair_step", "interior_reference", "general"]


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


class OllamaHealth(BaseModel):
    status: Literal["ok", "unavailable"]
    version: str | None = None
    error: ErrorDetail | None = None


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    server: Literal["ok"] = "ok"
    ollama: OllamaHealth


class InstalledModel(BaseModel):
    name: str = Field(min_length=1)
    size: int | None = None
    modified_at: str | None = None


class ModelsResponse(BaseModel):
    default_model: str
    models: list[InstalledModel]


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)

    @field_validator("content")
    @classmethod
    def reject_blank_content(cls, content: str) -> str:
        if not content.strip():
            raise ValueError("message content must contain text")
        return content


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[ChatMessage] = Field(min_length=1)
    clarification_answer: ClarificationSelection | None = Field(
        default=None, description="앞선 A/S 추가 질문에서 발급한 question_id와 option_id를 전달합니다.",
    )
    conversation_id: UUID | None = None
    memory: Literal["auto", "off"] = Field(
        default="auto", description="off는 이 요청의 서버 기억 조회를 생략합니다.",
    )
    repair_context_token: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$", max_length=1200)] | None = Field(
        default=None, repr=False, description="현재 대화에서 Core가 발급한 검토 수리 상태입니다.",
    )
    stream: bool = False
    web_search: WebSearchMode = Field(
        default="auto",
        description="auto는 공개 정보 검색이 필요한지 판단하고, on은 검색을 요청하며, off는 검색을 생략합니다.",
    )
    image_search: WebSearchMode = Field(
        default="auto",
        description="auto는 시각 자료가 유용한 질문을 검색하고, on은 이미지 검색을 요청하며, off는 생략합니다.",
    )
    product_search: WebSearchMode = Field(
        default="auto", description="auto는 구매 요청이나 검증된 셀프 수리에서 검색하며 on은 가능한 경우 검색합니다. off는 생략합니다.",
    )
    location: LocationInput | None = Field(
        default=None, description="위치가 필요한 질문에서 사용할 선택 위치 한 개 또는 서로 다른 출처의 후보 최대 세 개",
    )
    home_id: UUID | None = Field(default=None, description="주변 검색에서 사용할 본인 소유의 집 ID")
    nearby_radius_m: int | None = Field(default=None, strict=True, ge=1, le=20_000, description="주변 업체 검색 반경(미터)")

    @field_validator("location")
    @classmethod
    def unique_location_sources(cls, value: LocationInput | None) -> LocationInput | None:
        if isinstance(value, list) and len({item.source for item in value}) != len(value):
            raise ValueError("location sources must be distinct")
        return value

    @field_validator("messages")
    @classmethod
    def require_user_turn(cls, messages: list[ChatMessage]) -> list[ChatMessage]:
        if messages[-1].role != "user":
            raise ValueError("the last message must have the user role")
        return messages


class AssistantMessage(BaseModel):
    role: Literal["assistant"]
    content: str


class ChatCompletion(BaseModel):
    model: str = Field(min_length=1)
    message: AssistantMessage
    done_reason: str | None = None


class SearchSource(BaseModel):
    id: int = Field(ge=1, description="답변의 [번호] 인용과 연결되는 서버 발급 번호")
    title: str
    content: str
    url: str
    engine: str | None = None
    score: float | None = None
    published_date: str | None = Field(default=None, serialization_alias="publishedDate")
    thumbnail: str | None = None


class WebSearchResponse(BaseModel):
    query: str
    status: WebResultStatus
    results: list[SearchSource]
    failed_engines: list[str]
    _engine_failures: list[SearchEngineFailure] = PrivateAttr(default_factory=list)


class SearchMetadata(BaseModel):
    search_used: bool = False
    search_status: SearchStatus = "skipped"
    search_query: str | None = None
    sources: list[SearchSource] = Field(default_factory=list)


class ImageResult(BaseModel):
    id: int = Field(ge=1)
    title: str | None = None
    image_url: str
    thumbnail_url: str | None = None
    source_url: str | None = None
    source_domain: str | None = None
    engine: str | None = None
    width: int | None = None
    height: int | None = None
    description: str | None = None
    origin: Literal["search_result", "reviewed_guide"] = "search_result"
    relevance_basis: Literal["search_metadata", "reviewed_step"] = "search_metadata"
    content_verification: Literal["not_checked", "reviewed"] = "not_checked"
    asset_availability: Literal["not_checked"] = "not_checked"
    usage_rights: Literal["verification_required"] = "verification_required"


class ImageGroup(BaseModel):
    type: ImageCategory
    title: str
    related_step_id: str | None = None
    image_ids: list[int]
    reference_only: Literal[True] = True


class ImageSearchResponse(BaseModel):
    query: str
    status: WebResultStatus
    results: list[ImageResult]
    failed_engines: list[str]
    cached: bool = False


class ImageSearchMetadata(BaseModel):
    image_search_used: bool = False
    image_search_status: SearchStatus = "skipped"
    image_queries: list[str] = Field(default_factory=list)
    image_search_checks: list[dict[str, str | int]] = Field(default_factory=list)
    images: list[ImageResult] = Field(default_factory=list)
    image_groups: list[ImageGroup] = Field(default_factory=list)


class ChatResponse(ChatCompletion, SearchMetadata, ImageSearchMetadata, ProductSearchMetadata):
    answer: str
    display_answer: str | None = None
    diagnostics: ChatDiagnostics | None = None
    completion_status: Literal["complete", "incomplete"] = "complete"
    repair_result: RepairResult | None = None
    tools: ToolResults | None = None
    repair_context_token: str | None = Field(default=None, repr=False)
