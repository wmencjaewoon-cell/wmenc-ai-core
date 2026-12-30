"""Normalize media before the shared A/S pipeline sees it."""

import base64
from dataclasses import dataclass
from io import BytesIO
from uuid import UUID

from anyio import to_thread
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.analysis_schema import MAX_VISUAL_INPUTS
from app.as_analysis.diagnostics import AnalysisTrace
from app.as_analysis.video import MAX_IMAGE_PIXELS, extract_video_frames
from app.repair_followup import SelectedOption
from app.errors import ApiError
from app.search_query import normalize_query

MAX_IMAGES = 5
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_VIDEO_BYTES = 30 * 1024 * 1024
MAX_DESCRIPTION_LENGTH = 2000
register_heif_opener(thumbnails=False)


@dataclass(frozen=True, slots=True)
class MediaAnalysis:
    description: str
    result: dict
    photo_count: int
    video_frame_count: int

    @property
    def image_count(self) -> int:
        return self.photo_count + self.video_frame_count


def checked_description(description: str, *, limit: int = MAX_DESCRIPTION_LENGTH) -> str:
    description = normalize_query(description)
    if len(description) < 2:
        raise ApiError(400, "as_description_required", "증상을 조금 더 자세히 입력해 주세요.")
    if len(description) > limit:
        raise ApiError(400, "as_description_too_long", "증상 설명이 허용 길이를 초과했습니다.")
    return description


def _encode_image(content: bytes, edge: int) -> str:
    try:
        with Image.open(BytesIO(content), formats=("JPEG", "PNG", "WEBP", "HEIF")) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError("Image dimensions exceed the analysis limit")
            image = ImageOps.exif_transpose(image)
            image.thumbnail((edge, edge))
            with BytesIO() as encoded:
                image.convert("RGB").save(encoded, format="JPEG", quality=88)
                return base64.b64encode(encoded.getvalue()).decode("ascii")
    except (OSError, RuntimeError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
        raise ApiError(400, "as_image_invalid", "첨부 사진의 형식 또는 크기를 확인해 주세요.") from error


def _encode_media(photos: list[bytes], videos: list[bytes]) -> tuple[tuple[str, ...], list[int]]:
    if len(photos) > MAX_IMAGES or len(videos) > 1:
        raise ApiError(400, "as_media_count", "사진 최대 5장과 영상 최대 1개까지 분석할 수 있습니다.")
    if any(not 0 < len(photo) <= MAX_IMAGE_BYTES for photo in photos) or any(
        not 0 < len(video) <= MAX_VIDEO_BYTES for video in videos
    ):
        raise ApiError(400, "as_media_size", "사진은 10MB, 영상은 30MB 이하로 첨부해 주세요.")
    edge = 448 if len(photos) > 2 or videos else 640
    encoded = [_encode_image(photo, edge) for photo in photos]
    frame_counts = []
    for video in videos:
        frames = extract_video_frames(video, max_frames=MAX_VISUAL_INPUTS - len(photos))
        frame_counts.append(len(frames))
        encoded.extend(base64.b64encode(frame).decode("ascii") for frame in frames)
    return tuple(encoded), frame_counts


async def analyze_media(
    pipeline: AnalysisPipeline, description: str, photos: list[bytes], videos: list[bytes], *,
    clarification_answer: dict[str, str] | None = None, queued: bool = False,
    analysis_id: UUID | None = None, manual_deadline: float | None = None,
    trace: AnalysisTrace | None = None, selection: SelectedOption | None = None,
    procedure_text: str | None = None,
) -> MediaAnalysis:
    context_limit = MAX_DESCRIPTION_LENGTH + 15 * 82 + 10 * 102 + 100
    description = checked_description(description, limit=context_limit)
    images, frame_counts = await to_thread.run_sync(_encode_media, photos, videos)
    report = await pipeline.for_market(
        description, images, clarification_answer=clarification_answer, procedure_text=procedure_text,
        source_image_count=len(photos), video_frame_counts=frame_counts, queued=queued,
        analysis_id=analysis_id, manual_deadline=manual_deadline, trace=trace, selection=selection,
    )
    return MediaAnalysis(description, report, len(photos), sum(frame_counts))
