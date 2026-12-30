"""Track leased jobs and deliver completion without holding the incoming request open."""

import asyncio
import logging
from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic
from uuid import UUID

from app.as_analysis.analysis_pipeline import AnalysisGenerationError, AnalysisPipeline
from app.as_analysis.analyzer import MediaAnalysis, analyze_media
from app.as_analysis.callback_client import CallbackClient
from app.as_analysis.diagnostics import AnalysisTrace
from app.as_analysis.market import MarketAnalysisRequest, MarketJobRequest, MarketProject, MediaStorage
from app.errors import ApiError

logger = logging.getLogger(__name__)
JobKey = tuple[UUID, UUID, UUID]
_JOB_TIMEOUT = 480
_FINALIZE_RESERVE_SECONDS = 1
_LEASE_HISTORY_SECONDS = 10 * 60
_LEASE_HISTORY_SIZE = 256


@dataclass(frozen=True, slots=True)
class PriorDelivery:
    expires_at: float
    retry_payload: dict | None


class AnalysisJobs:
    def __init__(
        self, pipeline: AnalysisPipeline, project: MarketProject, storage: MediaStorage | None,
        callback: CallbackClient | None, maximum: int,
    ) -> None:
        self.pipeline = pipeline
        self.project = project
        self.storage = storage
        self.callback = callback
        self.maximum = maximum
        self._active: dict[JobKey, asyncio.Task[None]] = {}
        self._finished: OrderedDict[JobKey, PriorDelivery] = OrderedDict()
        self._closing = False

    @property
    def active(self) -> bool:
        return bool(self._active)

    async def analyze(
        self, payload: MarketAnalysisRequest, *, queued: bool = False, manual_deadline: float | None = None,
        trace: AnalysisTrace | None = None,
    ) -> MediaAnalysis:
        photos, videos = [], []
        if payload.media:
            if not self.storage:
                raise ApiError(503, "as_storage_unconfigured", "분석 첨부파일을 읽을 Supabase 설정이 필요합니다.")
            photos, videos = await self.storage.download(payload.media)
        method_text = "" if payload.symptoms or payload.clarification_history else payload.description.strip()
        return await analyze_media(self.pipeline, payload.analysis_description(), photos, videos,
                                   procedure_text=method_text,
                                   clarification_answer=payload.selected_answer(), selection=payload.prior_selection(), queued=queued,
                                   analysis_id=payload.analysis_id, manual_deadline=manual_deadline, trace=trace)

    def submit(self, job: MarketJobRequest) -> None:
        if not self.callback or self._closing:
            raise ApiError(503, "as_worker_unavailable", "AI 분석 콜백을 사용할 수 없습니다.")
        key = (job.analysis_id, job.user_id, job.lease_id)
        if key in self._active:
            return
        previous = self._finished.get(key)
        if previous and previous.expires_at <= monotonic():
            del self._finished[key]
            previous = None
        if previous and previous.retry_payload is None:
            return
        if any(active[0] == job.analysis_id for active in self._active):
            raise ApiError(409, "as_job_active", "이미 이 분석의 작업이 진행 중입니다.")
        if len(self._active) >= self.maximum:
            raise ApiError(429, "as_queue_full", "AI 분석 요청이 많습니다. 잠시 후 다시 시도해 주세요.")
        self._active[key] = asyncio.create_task(self._run(key, job, self.callback, previous))

    async def _run(
        self, key: JobKey, job: MarketJobRequest, callback: CallbackClient, previous: PriorDelivery | None,
    ) -> None:
        started = monotonic()
        try:
            payload = previous.retry_payload if previous else None
            if payload is None:
                payload = await self._result(job)
                report = payload.get("raw_result", {})
                logger.info("A/S analysis_done analysis_id=%s status=%s action=%s elapsed_seconds=%.3f",
                            job.analysis_id, payload["status"], report.get("recommended_action"), monotonic() - started)
            else:
                logger.info("A/S callback_replay analysis_id=%s analysis_status=%s", job.analysis_id, payload["status"])
            callback_started = monotonic()
            delivery = await callback.send(payload)
            level = {"accepted": logging.INFO, "rejected": logging.WARNING, "retryable": logging.ERROR}[delivery]
            logger.log(level, "A/S callback_done analysis_id=%s analysis_status=%s delivery=%s elapsed_seconds=%.3f total_seconds=%.3f",
                       job.analysis_id, payload["status"], delivery, monotonic() - callback_started, monotonic() - started)
            self._finished[key] = PriorDelivery(monotonic() + _LEASE_HISTORY_SECONDS,
                                                payload if delivery == "retryable" else None)
            self._finished.move_to_end(key)
            if len(self._finished) > _LEASE_HISTORY_SIZE:
                self._finished.popitem(last=False)
        except asyncio.CancelledError:
            logger.warning("A/S job_cancelled analysis_id=%s elapsed_seconds=%.3f", job.analysis_id, monotonic() - started)
            raise
        finally:
            self._active.pop(key, None)

    async def _result(self, job: MarketJobRequest) -> dict:
        identifiers = {"analysis_id": str(job.analysis_id), "user_id": str(job.user_id), "lease_id": str(job.lease_id)}
        deadline = asyncio.get_running_loop().time() + _JOB_TIMEOUT
        try:
            async with asyncio.timeout_at(deadline):
                trace = AnalysisTrace(model=self.pipeline.ollama.settings.ollama_model)
                analysis = await self.analyze(job, queued=True, manual_deadline=deadline - _FINALIZE_RESERVE_SECONDS, trace=trace)
        except ApiError as error:
            code, message = error.detail.code, error.detail.message
        except AnalysisGenerationError as error:
            code, message = "diagnosis_unusable", str(error)
        except TimeoutError:
            code, message = "analysis_timeout", "AI 분석 시간이 너무 오래 걸렸습니다."
        except Exception as error:
            code, message = type(error).__name__, "AI 분석에 실패했습니다."
        else:
            # Edge consumes these separately from the versioned report. Do not send model traces.
            presentation = {"difficulty": trace.difficulty}
            if "manual_missing_information" not in trace.validation_failure_codes:
                presentation["manual_status"] = trace.manual_status
            if trace.information:
                presentation["information"] = trace.information
            return {**identifiers, "status": "completed", "raw_result": analysis.result,
                    "presentation": presentation, "model": trace.model}
        logger.warning("A/S analysis_failed analysis_id=%s code=%s", job.analysis_id, code)
        return {**identifiers, "status": "failed", "error_message": message[:500]}

    async def aclose(self) -> None:
        self._closing = True
        tasks = list(self._active.values())
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=30)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self._finished.clear()
