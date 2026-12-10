"""Edge-compatible analysis routes and local analysis uploads."""

import hmac
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Security, UploadFile
from fastapi.security import APIKeyHeader

from app.as_analysis.analysis_job import AnalysisJobs
from app.as_analysis.analysis_pipeline import AnalysisGenerationError
from app.as_analysis.analyzer import MAX_IMAGE_BYTES, MAX_IMAGES, analyze_media, checked_description
from app.as_analysis.callback_client import SECRET_HEADER
from app.as_analysis.market import MIME_EXTENSIONS, MarketAnalysisRequest, MarketJobRequest
from app.errors import ApiError

router = APIRouter()
logger = logging.getLogger(__name__)
_secret_header = APIKeyHeader(name=SECRET_HEADER, scheme_name="MarketWorkerSecret", auto_error=False)
WORKER_START_PATH = "/analyze-supabase/start"
WORKER_ID_HEADER = "X-WM-AI-Backend"
WORKER_ID = "wmenc-ai-core"
WORKER_AUTH_ERROR = "AI 서버 인증에 실패했습니다."


async def authenticated_worker(request: Request, provided: Annotated[str | None, Security(_secret_header)]) -> AnalysisJobs:
    jobs: AnalysisJobs = request.app.state.analysis_jobs
    expected = jobs.pipeline.ollama.settings.as_backend_secret
    if (not expected or not provided or len(request.headers.getlist(SECRET_HEADER)) != 1
            or not hmac.compare_digest(provided.encode(), expected.get_secret_value().encode())):
        raise HTTPException(401, WORKER_AUTH_ERROR, headers={WORKER_ID_HEADER: WORKER_ID, "Cache-Control": "no-store"})
    return jobs


async def loopback_worker(request: Request) -> AnalysisJobs:
    if request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(403, "로컬 개발 서버에서만 직접 분석을 요청할 수 있습니다.")
    return request.app.state.analysis_jobs


Worker = Annotated[AnalysisJobs, Depends(authenticated_worker)]
LocalWorker = Annotated[AnalysisJobs, Depends(loopback_worker)]


@contextmanager
def legacy_errors() -> Iterator[None]:
    try:
        yield
    except ApiError as error:
        raise HTTPException(error.status_code, error.detail.message) from None
    except AnalysisGenerationError as error:
        raise HTTPException(502, str(error)) from None


@router.post(WORKER_START_PATH, status_code=202, summary="인테리어마켓 A/S 분석 접수")
async def analyze_supabase_start(payload: MarketJobRequest, worker: Worker) -> dict:
    with legacy_errors():
        worker.project.validate_media(payload, payload.user_id)
        worker.submit(payload)
    logger.info("A/S accepted analysis_id=%s clarification_received=%s attachments=%d",
                payload.analysis_id, payload.clarification_answer is not None, len(payload.media))
    return {"accepted": True, "analysis_id": str(payload.analysis_id), "status": "processing"}


@router.post("/analyze-supabase", summary="서버 간 동기 A/S 분석")
async def analyze_supabase(payload: MarketAnalysisRequest, worker: Worker) -> dict:
    with legacy_errors():
        worker.project.validate_media(payload)
        analysis = await worker.analyze(payload)
    return {"success": True, "analysis_id": str(payload.analysis_id), "result": analysis.result,
            "analysis_image_count": analysis.image_count}


async def _analyze_local(description: str, images: list[UploadFile], worker: AnalysisJobs) -> dict:
    with legacy_errors():
        description = checked_description(description)
        if len(images) > MAX_IMAGES:
            raise HTTPException(400, "사진은 최대 5장까지 첨부할 수 있습니다.")
        photos = []
        for image in images:
            if image.content_type not in MIME_EXTENSIONS or not image.content_type.startswith("image/"):
                raise HTTPException(400, "지원하지 않는 사진 형식입니다.")
            photos.append(await image.read(MAX_IMAGE_BYTES + 1))
        analysis = await analyze_media(worker.pipeline, description, photos, [])
    return {
        "success": True,
        "input": {"description": analysis.description, "has_image": bool(images), "image_count": analysis.image_count},
        "report": analysis.result,
    }


@router.post("/analyze-text", summary="로컬 텍스트 A/S 분석")
async def analyze_text(description: Annotated[str, Form()], worker: LocalWorker) -> dict:
    return await _analyze_local(description, [], worker)


@router.post("/analyze-image", summary="로컬 사진 한 장 분석")
async def analyze_image(description: Annotated[str, Form()], image: Annotated[UploadFile, File()], worker: LocalWorker) -> dict:
    return await _analyze_local(description, [image], worker)


@router.post("/analyze", summary="로컬 사진 여러 장 분석")
async def analyze_photos(description: Annotated[str, Form()], images: Annotated[list[UploadFile], File()], worker: LocalWorker) -> dict:
    return await _analyze_local(description, images, worker)
