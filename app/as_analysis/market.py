"""Market job input and private Supabase Storage transport."""

import asyncio
import re
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator

from app.repair_followup import SelectedOption

from app.as_analysis.analyzer import MAX_DESCRIPTION_LENGTH, MAX_IMAGE_BYTES, MAX_IMAGES, MAX_VIDEO_BYTES
from app.as_analysis.video import MAX_VIDEO_SECONDS
from app.config import Settings
from app.errors import ApiError

CALLBACK_PATH = "/functions/v1/complete-as-ai-analysis"
MEDIA_PREFIX = "/storage/v1/object/sign/as-analysis-media/"
MIME_EXTENSIONS = {
    "image/jpeg": {"jpg", "jpeg"}, "image/png": {"png"}, "image/webp": {"webp"},
    "image/heic": {"heic"}, "image/heif": {"heif"}, "video/mp4": {"mp4"},
    "video/quicktime": {"mov"}, "video/webm": {"webm"}, "video/x-m4v": {"m4v"},
}
_FILENAME = re.compile(r"[0-5]\.(?P<extension>[a-z0-9]+)")


class MediaItem(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    url: SecretStr = Field(min_length=1, max_length=8192)
    mime_type: str = Field(max_length=80)
    bytes: int = Field(strict=True, gt=0, le=MAX_VIDEO_BYTES)
    duration_seconds: float | None = Field(default=None, gt=0, le=MAX_VIDEO_SECONDS, allow_inf_nan=False)


class ClarificationAnswer(BaseModel):
    question: str = Field(min_length=1, max_length=200)
    value: str = Field(pattern=r"^[a-z0-9]+(?:_[a-z0-9]+)*$", max_length=80)
    label: str = Field(min_length=1, max_length=120)


class AnalysisSymptoms(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    description: str = Field(max_length=MAX_DESCRIPTION_LENGTH)
    categories: list[Annotated[str, StringConstraints(max_length=80)]] = Field(default_factory=list, max_length=15)
    symptoms: list[Annotated[str, StringConstraints(max_length=100)]] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def require_symptoms(self) -> "AnalysisSymptoms":
        if not (self.description.strip() or any(symptom.strip() for symptom in self.symptoms)):
            raise ValueError("Enter a description or select symptoms")
        return self

    def analysis_description(self) -> str:
        return "\n".join(f"{label}: {text}" for label, text in (
            ("선택한 수리 분야", ", ".join(self.categories)),
            ("선택한 증상", ", ".join(self.symptoms)),
            ("사용자 설명", self.description.strip()),
        ) if text)


class MarketAnalysisRequest(AnalysisSymptoms):
    # Model selection and home_context belong to the deployment and the Edge Function respectively.
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)

    analysis_id: UUID
    media: list[MediaItem] = Field(default_factory=list, max_length=MAX_IMAGES + 1)
    clarification_answer: ClarificationAnswer | None = None
    clarification_history: list[ClarificationAnswer] = Field(default_factory=list, max_length=2)

    def selected_answer(self) -> dict[str, str] | None:
        return self.clarification_answer.model_dump() if self.clarification_answer else None

    def prior_selection(self) -> SelectedOption | None:
        # Plain Market answers are observations only, never a signed lighting permission.
        current = self.clarification_answer
        if not current or not self.clarification_history:
            return None
        prior = tuple(text for answer in self.clarification_history for text in (answer.question, answer.label))
        return SelectedOption(current.question, current.value, current.label, prior, "repair")


class MarketJobRequest(MarketAnalysisRequest):
    user_id: UUID
    lease_id: UUID


def _safe_origin(url: str, path: str) -> str | None:
    parsed = urlsplit(url)
    secure = parsed.scheme == "https" or parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    if secure and parsed.hostname and parsed.path in ({"", "/"} if not path else {path}) and not (
        parsed.username is not None or parsed.query or parsed.fragment
    ):
        return f"{parsed.scheme}://{parsed.netloc.lower()}"
    return None


@dataclass(frozen=True, slots=True)
class MarketProject:
    origin: str | None
    callback_url: str | None

    @classmethod
    def from_settings(cls, settings: Settings) -> "MarketProject":
        origin = _safe_origin(str(settings.supabase_url), "") if settings.supabase_url else None
        callback = str(settings.as_callback_url) if settings.as_callback_url else None
        callback_origin = _safe_origin(callback, CALLBACK_PATH) if callback else None
        if not callback_origin or (settings.supabase_url and callback_origin != origin):
            callback = None
        return cls(origin or (callback_origin if callback else None), callback)

    def validate_media(self, payload: MarketAnalysisRequest, user_id: UUID | None = None) -> None:
        if payload.media and not self.origin:
            raise ApiError(503, "as_storage_unconfigured", "분석 첨부파일을 읽을 Supabase 설정이 필요합니다.")
        video_count = sum(item.mime_type.startswith("video/") for item in payload.media)
        if video_count > 1 or len(payload.media) - video_count > MAX_IMAGES:
            raise ApiError(400, "as_media_count", "사진 최대 5장과 영상 최대 1개까지 첨부할 수 있습니다.")
        seen = set()
        for item in payload.media:
            if item.mime_type not in MIME_EXTENSIONS:
                raise ApiError(400, "as_media_type", "지원하지 않는 첨부파일 형식입니다.")
            if item.mime_type.startswith("image/") and item.bytes > MAX_IMAGE_BYTES:
                raise ApiError(400, "as_media_size", "사진은 10MB 이하로 첨부해 주세요.")
            try:
                url = urlsplit(item.url.get_secret_value())
                query = parse_qs(url.query, strict_parsing=True, max_num_fields=1)
                path = unquote(url.path, errors="strict")
                prefix, separator, media_path = path.partition(MEDIA_PREFIX)
                owner, analysis, filename = media_path.split("/")
                owner_id = UUID(owner)
                filename_match = _FILENAME.fullmatch(filename)
                if (prefix or not separator or f"{url.scheme}://{url.netloc.lower()}" != self.origin
                        or url.username is not None or url.fragment or set(query) != {"token"}
                        or UUID(analysis) != payload.analysis_id or (user_id and owner_id != user_id)
                        or not filename_match or filename_match["extension"] not in MIME_EXTENSIONS[item.mime_type]
                        or path in seen):
                    raise ValueError("Invalid signed media")
            except ValueError as error:
                raise ApiError(400, "as_media_url", "분석에 속한 Supabase 서명 첨부 주소가 필요합니다.") from error
            user_id = owner_id
            seen.add(path)


class MediaStorage:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http

    async def _download(self, item: MediaItem) -> bytes:
        buffer = bytearray()
        try:
            async with asyncio.timeout(60), self.http.stream(
                "GET", item.url.get_secret_value(), headers={"Accept-Encoding": "identity"},
            ) as response:
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity").strip().casefold() != "identity":
                    raise ApiError(400, "as_media_encoding", "첨부파일 전송 형식을 확인할 수 없습니다.")
                async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                    if len(buffer) + len(chunk) > item.bytes:
                        raise ApiError(400, "as_media_size", "첨부파일 크기가 업로드 정보와 다릅니다.")
                    buffer.extend(chunk)
        except (TimeoutError, httpx.TimeoutException) as error:
            raise ApiError(504, "as_media_timeout", "Supabase 첨부파일 다운로드 시간이 초과됐습니다.") from error
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            raise ApiError(502, "as_media_download", "Supabase 첨부파일을 불러오지 못했습니다.") from error
        if len(buffer) != item.bytes:
            raise ApiError(400, "as_media_size", "첨부파일 크기가 업로드 정보와 다릅니다.")
        return bytes(buffer)

    async def download(self, media: list[MediaItem]) -> tuple[list[bytes], list[bytes]]:
        tasks = [asyncio.create_task(self._download(item)) for item in media]
        try:
            data = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        photos, videos = [], []
        for item, content in zip(media, data, strict=True):
            (videos if item.mime_type.startswith("video/") else photos).append(content)
        return photos, videos
