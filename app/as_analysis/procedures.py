import logging
import re
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from app.as_analysis.diagnostics import AnalysisTrace
from app.as_analysis.lighting import lighting_assessment
from app.as_analysis.repair_validation import ManualValidationError, contains_unsafe_work, validate_specifications
from app.as_analysis.report import complete_diagnosis_report
from app.as_analysis.reviewed_guides import ReviewedGuide, ReviewedGuides
from app.as_analysis.targets import TARGETS, TARGET_BY_ID, mentions_target
from app.as_analysis.text import RepairCompletion, RepairContext
from app.as_analysis.visuals import build_visuals
from app.chat_intent import reports_symptom
from app.product_catalog import part_purchase_condition
from app.repair_schema import RepairResult, RepairSource, RepairStep
from app.schemas import ImageGroup, ImageResult, ImageSearchMetadata
from app.searxng import SearXNGClient

logger = logging.getLogger(__name__)
_NONSTANDARD = re.compile(r"현관문|방화문|전자\s*(?:잠금|도어록)|잠긴\s*문|매립|나사산\s*(?:파손|손상)|교체\s*(?:없이|하지\s*않)")


@dataclass(slots=True)
class ReviewedProcedure:
    guide: ReviewedGuide
    report: dict
    trace: AnalysisTrace
    assessment: RepairResult | None = None
    fixture: str | None = None


def select_procedure(
    context: RepairContext, guides: ReviewedGuides, model: str, *, previous_guide: str | None = None,
) -> ReviewedProcedure | None:
    question = context.question
    if context.hazards or _NONSTANDARD.search(question.text):
        return None
    assessment = None
    confirmation = None
    if context.lighting is not None:
        if not context.lighting.can_replace:
            return None
        target = TARGET_BY_ID["replaceable_bulb"]
        confirmation = "lighting_bulb"
        summary = context.observations[0] if context.observations else "사용자 교체형 광원"
        assessment = lighting_assessment(context.lighting, summary, context.user_turns)
    else:
        if (question.intent != "repair" or context.selection is not None or question.risk
                or reports_symptom(question.text) or "교체" not in question.text):
            return None
        matching = [target for target in TARGETS if mentions_target(question.text, target)]
        if len(matching) != 1:
            return None
        target = matching[0]
    for guide in guides.guides:
        if ((previous_guide is not None and guide.id != previous_guide)
                or not guide.general_procedure or guide.required_confirmation != confirmation
                or guide.target_id != target.id or guide.operation != "replace"):
            continue
        scope = [{"target": target.name, "operation": guide.operation}]
        trace = AnalysisTrace(model=model, diagnosis_type="procedure_request", difficulty="easy", manual_status="reviewed_guide",
                              guide_id=guide.id, target_ids=[target.id], target_operations={target.id: [guide.operation]})
        try:
            notes = [*guide.applicability, *(note.precautions for note in guide.step_notes),
                     *(note.completion_check for note in guide.step_notes)]
            if any(contains_unsafe_work(note) for note in notes):
                raise ManualValidationError("가이드 조건이나 주의사항을 검증해 주세요.", code="unsafe_procedure_notes")
            validate_specifications("\n".join(notes), "")
            report = complete_diagnosis_report({
                "report": {"issue_area": target.name, "problem_summary": f"{target.name} 일반 교체 방법",
                           "recommended_action": "self_repair", "risk_level": "low", "safety_uncertain": False,
                           "repairability": "replacement_possible"},
                "allowed_scope": scope, "preconditions": guide.applicability,
            }, guide.manual.model_dump_json(), question.text, False, steps=trace.steps)
        except ManualValidationError as error:
            logger.info("reviewed_procedure_invalid guide_id=%s code=%s step=%s", guide.id, error.code, error.step)
            continue
        if report["recommended_action"] == "self_repair" and not report["hazards"] and trace.steps:
            return ReviewedProcedure(guide, report, trace, assessment, context.lighting.fixture if context.lighting else None)
    return None


async def complete_procedure(
    procedure: ReviewedProcedure, guides: ReviewedGuides, searxng: SearXNGClient, *, include_images: bool,
) -> RepairCompletion:
    guide, report, trace = procedure.guide, procedure.report, procedure.trace
    picture_scope = not guide.required_confirmation or procedure.fixture == "screw_bulb"
    visuals = await build_visuals(
        uuid5(NAMESPACE_URL, guide.id), report, trace, guides, searxng, include_images=include_images and picture_scope,
        allow_search=not guide.images or bool(guide.required_confirmation), reviewed_step_search=True,
    )
    target = TARGET_BY_ID[guide.target_id]
    sources = [RepairSource(id=1, title=f"{target.name} 제조사 안내", url=guide.source_url)] if guide.source_url else []
    steps = [RepairStep(
        step_id=step.step_id, phase=step.phase, title=step.title, description=step.detail, image_ids=step.image_ids,
        precautions=note.precautions, completion_check=note.completion_check, source_ids=[source.id for source in sources],
    ) for step, note in zip(visuals.steps[1:], guide.step_notes, strict=True)]
    result = RepairResult(
        issue_area=target.name, problem_summary=f"{target.name}의 일반적인 교체 절차입니다.",
        risk_level="low", difficulty="easy", recommended_action="self_repair", procedure_status="reviewed",
        applicability=guide.applicability, tools=visuals.tools, parts=visuals.parts, repair_steps=steps,
        sources=sources, stop_conditions=report["stop_conditions"], limitations=guide.manual.limitations,
        possible_causes=procedure.assessment.possible_causes if procedure.assessment else [],
        observations=procedure.assessment.observations if procedure.assessment else [],
    )
    part_names = [item.name for item in result.parts]
    for part in result.parts:
        part.purchase_condition = part_purchase_condition(part.name, part_names)
    has_matches = any(asset.verification_status == "metadata_matched" for asset in visuals.images)
    unsuccessful = [query.status for query in visuals.searches if query.status != "success"]
    if not visuals.searches:
        status = "skipped"
    elif visuals.images:
        status = "partial" if unsuccessful or any(not query.linked_count for query in visuals.searches) else "success"
    elif all(query.status == "searxng_timeout" for query in visuals.searches):
        status = "timeout"
    elif all(query.status == "searxng_unavailable" for query in visuals.searches):
        status = "unavailable"
    else:
        status = "no_results"
    images = ImageSearchMetadata(
        image_search_used=has_matches, image_search_status=status,
        image_queries=[query.query for query in visuals.searches],
        image_search_checks=[query.model_dump() for query in visuals.searches],
        images=[ImageResult(
            id=asset.id, title=asset.description, description=asset.description, image_url=asset.image_url,
            source_url=asset.source_url, source_domain=urlsplit(asset.source_url).hostname,
            origin="reviewed_guide" if asset.verification_status == "reviewed" else "search_result",
            relevance_basis="reviewed_step" if asset.verification_status == "reviewed" else "search_metadata",
            content_verification="reviewed" if asset.verification_status == "reviewed" else "not_checked",
        ) for asset in visuals.images],
        image_groups=[ImageGroup(type="repair_step", title=step.title, related_step_id=step.step_id, image_ids=step.image_ids)
                      for step in steps if step.image_ids],
    )
    sections = [f"### {target.name} 교체 방법", "다음 조건에 해당할 때 적용할 수 있습니다.\n"
                + "\n".join(f"- {condition}" for condition in result.applicability)]
    if result.possible_causes:
        sections.append("### 가능한 원인\n" + "\n".join(f"- {cause.name} — {cause.reason}" for cause in result.possible_causes))
    for label, items in (("준비물과 공구", result.tools), ("부품", result.parts)):
        if items:
            sections.append(f"**{label}** · " + ", ".join(
                f"{item.name} ({item.purchase_condition})" if item.purchase_condition else item.name for item in items
            ))
    sections.append("\n".join(f"{index}. **{step.title}** · {step.description}" for index, step in enumerate(steps, 1)))
    sections.append("### 작업 중단 조건\n" + "\n".join(f"- {condition}" for condition in result.stop_conditions))
    sections.extend(result.limitations)
    if sources:
        sections.append(f"[1] {sources[0].title}")
    return RepairCompletion(trace.model, "reviewed_guide", result, "\n\n".join(sections), images)
