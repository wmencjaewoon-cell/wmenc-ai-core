"""The specialized A/S entry points share the Core model executor."""

import logging

from app.as_analysis.analysis_schema import MAX_VISUAL_INPUTS, DiagnosisOutput, get_manual_kind, manual_response_schema
from app.as_analysis.prompts import (
    DIAGNOSIS_SYSTEM_PROMPT, MANUAL_SYSTEM_PROMPTS, build_diagnosis_prompt, build_manual_prompt,
)
from app.as_analysis.repair_validation import ManualValidationError, RepairMethodError
from app.as_analysis.report import build_repair_referral_report, complete_diagnosis_report, normalize_report, process_diagnosis
from app.as_analysis.rules import observed_safety
from app.as_analysis.text import RepairCompletion, RepairContext, complete_repair
from app.errors import ApiError
from app.ollama import OllamaClient
from app.schemas import ChatMessage, ChatRequest, ImageSearchMetadata, SearchMetadata

logger = logging.getLogger(__name__)
_DIAGNOSIS_SCHEMA = DiagnosisOutput.model_json_schema()
_MANUAL_TOKENS = {"self_repair": 4096, "self_replace": 4096, "complex": 3072,
                  "expert_required": 2048, "restricted_expert": 1536}


class AnalysisGenerationError(ValueError):
    """A localized failure message that can be sent to the requester."""


class AnalysisOutputLimit(ManualValidationError):
    """Ollama stopped before the structured output was complete."""


class AnalysisPipeline:
    def __init__(self, ollama: OllamaClient) -> None:
        self.ollama = ollama

    async def for_chat(
        self, context: RepairContext, search: SearchMetadata, images: ImageSearchMetadata,
        evidence: str, excerpts: dict[int, str],
    ) -> RepairCompletion:
        return await complete_repair(self.ollama, context, search, images, evidence, excerpts)

    async def _generate(
        self, prompt: str, *, system: str, schema: dict, tokens: int, images: tuple[str, ...] = (),
        temperature: float = 0.0, queued: bool, num_ctx: int,
    ) -> str:
        response = await self.ollama.structured(
            ChatRequest(messages=[ChatMessage(role="user", content=prompt)]),
            system_prompt=system, output_format=schema, num_predict=tokens, images=images,
            temperature=temperature, think=False,
            queue_timeout=self.ollama.settings.ollama_chat_timeout if queued else None,
            num_ctx=num_ctx,
        )
        if response.done_reason in {"length", "max_tokens"}:
            raise AnalysisOutputLimit("분석 응답이 최대 출력 길이에 도달했습니다.")
        if not response.message.content.strip():
            raise ManualValidationError("모델이 비어 있는 분석을 반환했습니다.")
        return response.message.content

    async def for_market(
        self, description: str, images: tuple[str, ...] = (), *, clarification_answer: dict[str, str] | None = None,
        source_image_count: int = 0, video_frame_counts: list[int] | None = None, queued: bool = False,
    ) -> dict:
        safety = observed_safety(f"{description} {(clarification_answer or {}).get('label', '')}")
        if safety is not None:
            return normalize_report(safety)

        has_image = bool(images)
        if len(images) > MAX_VISUAL_INPUTS:
            raise ApiError(400, "as_visual_limit", "한 번에 분석할 시각 자료가 너무 많습니다.")
        context_floor = next(size for maximum, size in ((1, 4096), (4, 8192), (6, 12288), (MAX_VISUAL_INPUTS, 16384))
                             if len(images) <= maximum)
        num_ctx = max(self.ollama.settings.ollama_num_ctx, context_floor)
        try:
            raw_diagnosis = await self._generate(
                build_diagnosis_prompt(description, has_image, clarification_answer, source_image_count, video_frame_counts),
                system=DIAGNOSIS_SYSTEM_PROMPT, schema=_DIAGNOSIS_SCHEMA, tokens=1536, images=images, queued=queued,
                num_ctx=num_ctx,
            )
        except ManualValidationError as error:
            raise AnalysisGenerationError("1차 진단 결과를 확인할 수 없습니다.") from error
        diagnosis = process_diagnosis(raw_diagnosis, description, has_image, clarification_answer=clarification_answer)
        report = diagnosis["report"]
        if not diagnosis["manual_required"]:
            return report

        kind = get_manual_kind(report)
        schema = manual_response_schema(kind, diagnosis["allowed_scope"])
        tokens = _MANUAL_TOKENS[kind]
        feedback = None
        method_errors = []
        for attempt in range(2):
            try:
                raw_manual = await self._generate(
                    build_manual_prompt(diagnosis, description, clarification_answer, validation_feedback=feedback),
                    system=MANUAL_SYSTEM_PROMPTS[kind], schema=schema, tokens=tokens,
                    temperature=0.2 if attempt else 0.0, queued=queued, num_ctx=num_ctx,
                )
                return complete_diagnosis_report(
                    diagnosis, raw_manual, description, has_image, clarification_answer=clarification_answer,
                )
            except ManualValidationError as error:
                if isinstance(error, RepairMethodError):
                    method_errors.append(error)
                if isinstance(error, AnalysisOutputLimit):
                    tokens = min(6144, tokens * 3 // 2)
                    feedback = "필수 작업과 확인 방법을 유지하고 반복 설명을 줄여 길이 제한 안에서 작성하세요."
                else:
                    feedback = str(error)
                logger.info("A/S manual validation kind=%s attempt=%d result=%s", kind, attempt + 1, type(error).__name__)
            except ApiError as error:
                if error.detail.code != "ollama_invalid_response":
                    raise
                feedback = "필수 필드가 포함된 완전한 JSON으로 응답하세요."

        if len(method_errors) == 2:
            first, second = method_errors
            return build_repair_referral_report(diagnosis, second.service_search or first.service_search)
        if kind == "restricted_expert":
            return normalize_report({
                **report, "limitations": [*report["limitations"], "상세 점검 항목의 근거를 확인하지 못했습니다."],
            })
        if has_image:
            referral = build_repair_referral_report(diagnosis, []) if diagnosis["allowed_scope"] else report
            return normalize_report({
                **referral, "recommended_action": "expert_required", "repairability": "unknown",
                "guide_key": None, "limitations": [*report["limitations"], "상세 작업은 현장 확인이 필요합니다."],
            })
        message = "상세 수리 안내를 생성하거나 검증하지 못했습니다."
        if report["safety_uncertain"] or report["hazards"]:
            message += " 직접 작업을 시작하지 말고 전문가에게 점검을 요청해 주세요."
        raise AnalysisGenerationError(message)
