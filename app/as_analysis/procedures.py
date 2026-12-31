import logging
import re
from dataclasses import dataclass, replace
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from app.as_analysis.diagnostics import AnalysisTrace
from app.as_analysis.lighting import lighting_assessment
from app.as_analysis.repair_validation import ManualValidationError
from app.as_analysis.report import complete_diagnosis_report
from app.as_analysis.reviewed_guides import ReviewedGuide, ReviewedGuides, validate_guide_notes
from app.as_analysis.targets import TARGETS, TARGET_BY_ID, mentions_target, target_identity
from app.as_analysis.work_scope import inaccessible, invasive
from app.as_analysis.text import (
    MethodIntent, RepairCompletion, RepairContext, assessment_summary, classify_method, repair_context,
)
from app.as_analysis.visuals import build_visuals
from app.chat_intent import analyze_question, reports_symptom
from app.ollama import OllamaClient
from app.product_catalog import part_purchase_condition
from app.repair_schema import RepairResult, RepairSource, RepairStep
from app.schemas import ChatMessage, ChatRequest, ImageGroup, ImageResult, ImageSearchMetadata, ImageSearchResponse
from app.searxng import SearXNGClient
from app.system_context import SystemContext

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
    method: MethodIntent | None = None,
) -> ReviewedProcedure | None:
    question = context.question
    if context.hazards or inaccessible(context.facts.text) or _NONSTANDARD.search(question.text):
        return None
    assessment = None
    confirmation = None
    operation = "replace"
    if context.lighting is not None:
        if not context.lighting.can_replace:
            return None
        target = TARGET_BY_ID["replaceable_bulb"]
        confirmation = "lighting_bulb"
        summary = context.observations[0] if context.observations else "사용자 교체형 광원"
        assessment = lighting_assessment(context.lighting, summary, context.user_turns)
    else:
        if (question.intent != "repair" or context.selection is not None or question.risk
                or invasive(context.facts.text) or reports_symptom(question.text) or question.company):
            return None
        request = re.sub(r"(?:검색|사진|이미지)(?:은|는|을|를)?\s*없이", "", question.text)
        if re.search(r"말고|대신|아니|않|필요한지|하지\s*(?:마|말)|안\s*(?:바|갈|교|하)|없이|필요\s*없", request):
            return None
        matching = [target for target in TARGETS if mentions_target(question.text, target)]
        if len(matching) != 1:
            return None
        target = matching[0]
        # The routing model never grants permission. A match must also exist in the
        # server's published catalog, with a target quoted verbatim from the request.
        if method is not None:
            if (not method.method or not method.operation or not method.target or method.target not in question.text
                    or target_identity(method.target).id != target.id):
                return None
            operation = method.operation
        elif "교체" not in question.text:
            return None
    replacing = operation == "replace"
    work = "교체" if replacing else "수리"
    for guide in guides.guides:
        if ((previous_guide is not None and guide.id != previous_guide)
                or not guide.general_procedure or guide.required_confirmation != confirmation
                or guide.target_id != target.id or guide.operation != operation):
            continue
        scope = [{"target": target.name, "operation": guide.operation}]
        trace = AnalysisTrace(model=model, diagnosis_type="procedure_request", difficulty="easy", manual_status="reviewed_guide",
                              guide_id=guide.id, target_ids=[target.id], target_operations={target.id: [guide.operation]})
        try:
            validate_guide_notes(guide)
            report = complete_diagnosis_report({
                "report": {"issue_area": target.name, "problem_summary": f"{target.name} 일반 {work} 방법",
                           "recommended_action": "self_repair", "risk_level": "low", "safety_uncertain": False,
                           "reason": "제품 구조와 작업 조건이 아래 안내와 모두 일치할 때만 적용하는 일반 절차입니다.",
                           "repairability": "replacement_possible" if replacing else "repair_possible"},
                "allowed_scope": scope, "preconditions": guide.applicability,
            }, guide.manual.model_dump_json(), question.text, False, steps=trace.steps)
        except ManualValidationError as error:
            logger.info("reviewed_procedure_invalid guide_id=%s code=%s step=%s", guide.id, error.code, error.step)
            continue
        if report["recommended_action"] == "self_repair" and not report["hazards"] and trace.steps:
            return ReviewedProcedure(guide, report, trace, assessment, context.lighting.fixture if context.lighting else None)
    return None


# Only the entire, explicit instruction can take the same deterministic
# replacement path as chat. Extra clauses or uncertain wording require triage.
_DIRECT_REQUEST = re.compile(
    r"(?:을|를)?교체(?:하는)?(?:방법|순서|과정|법)(?:을|를)?"
    r"(?:(?:사진|이미지)(?:이랑|랑|과|와|도)?(?:함께|같이)?)?"
    r"(?:알려|보여|설명해)(?:줘요?|주세요|주실래요)[.!?。]*"
)


def _explicit_request(text: str, guides: ReviewedGuides) -> bool:
    value = "".join(text.split())
    for guide in guides.guides:
        if not guide.general_procedure or guide.required_confirmation or guide.operation != "replace":
            continue
        for alias in TARGET_BY_ID[guide.target_id].names:
            name = "".join(alias.split())
            if value.startswith(name) and _DIRECT_REQUEST.fullmatch(value[len(name):]):
                return True
    return False


async def request_procedure(
    text: str, description: str, guides: ReviewedGuides, ollama: OllamaClient, system_context: SystemContext,
) -> ReviewedProcedure | None:
    """A category alone cannot supply a target. Symptoms and prior answers require diagnosis."""
    if (not text or not guides.guides or len(text.splitlines()) != 1
            or inaccessible(description) or _NONSTANDARD.search(description) or reports_symptom(description)):
        return None
    if not any(guide.general_procedure and not guide.required_confirmation
               and mentions_target(text, TARGET_BY_ID[guide.target_id]) for guide in guides.guides):
        return None
    if text != description and analyze_question([ChatMessage(role="user", content=description)]).risk:
        return None
    body = ChatRequest(messages=[ChatMessage(role="user", content=text)])
    question = analyze_question(body.messages)
    if question.intent == "repair" and _explicit_request(question.text, guides):
        context = repair_context(body, question, None, system_context)
        return select_procedure(context, guides, ollama.settings.ollama_model)
    method = await classify_method(ollama, question, system_context, standalone=True)
    if not method.method or not method.target or not method.operation:
        return None
    question = replace(question, intent="repair")
    context = repair_context(body, question, None, system_context)
    return select_procedure(context, guides, ollama.settings.ollama_model, method=method)


def add_step_notes(report: dict, guide: ReviewedGuide) -> None:
    """The Market contract uses a condition row followed by at most seven text rows."""
    rows = report["repair_steps"]
    if not guide.general_procedure or len(rows) != len(guide.step_notes) + 1:
        return
    for i, note in enumerate(guide.step_notes, 1):
        expanded = f"{rows[i]}\n주의 · {note.precautions}\n완료 확인 · {note.completion_check}"
        if len(expanded.encode("utf-16-le")) <= 1200:  # Edge counts UTF-16 code units
            rows[i] = expanded


def reviewed_step_image(query: str, guides: ReviewedGuides) -> ImageSearchResponse | None:
    """Resolve the public Market step heading only when it identifies one published step."""
    matches = []
    for guide in guides.guides:
        if not guide.general_procedure:
            continue
        name = TARGET_BY_ID[guide.target_id].name
        for index, step in enumerate(guide.manual.repair_steps, 1):
            title = " ".join(step.title.split())
            if query == (title if name in title else f"{name} {title}"):
                matches.append((guide, index, step.phase))
    if len(matches) != 1:
        return None
    guide, index, phase = matches[0]
    if guide.required_confirmation or guide.source != "manufacturer":
        return None
    try:
        validate_guide_notes(guide)
    except ManualValidationError:
        return None
    for asset in guide.images:
        if (asset.kind == "repair_step" and asset.step_number == index and asset.phase == phase
                and asset.source_url == guide.source_url):
            image = ImageResult(
                id=1, title=query, description=asset.description, image_url=asset.image_url,
                source_url=asset.source_url, source_domain=urlsplit(asset.source_url).hostname,
                origin="reviewed_guide", relevance_basis="reviewed_step", content_verification="reviewed",
            )
            return ImageSearchResponse(query=query, status="success", results=[image], failed_engines=[])
    return None


async def complete_procedure(
    procedure: ReviewedProcedure, guides: ReviewedGuides, searxng: SearXNGClient, *, include_images: bool,
) -> RepairCompletion:
    guide, report, trace = procedure.guide, procedure.report, procedure.trace
    picture_scope = not guide.required_confirmation or procedure.fixture == "screw_bulb"
    visuals = await build_visuals(
        uuid5(NAMESPACE_URL, guide.id), report, trace, guides, searxng, include_images=include_images and picture_scope,
        reviewed_step_search=True,
    )
    target = TARGET_BY_ID[guide.target_id]
    work = "교체" if guide.operation == "replace" else "수리"
    origin = "제조사 안내" if guide.source == "manufacturer" else "검토된 안내"
    sources = [RepairSource(id=1, title=f"{target.name} {origin}", url=guide.source_url)] if guide.source_url else []
    steps = [RepairStep(
        step_id=step.step_id, phase=step.phase, title=step.title, description=step.detail, image_ids=step.image_ids,
        precautions=note.precautions, completion_check=note.completion_check, source_ids=[source.id for source in sources],
    ) for step, note in zip(visuals.steps[1:], guide.step_notes, strict=True)]
    result = RepairResult(
        issue_area=target.name, problem_summary=f"{target.name}의 일반적인 {work} 절차입니다.",
        risk_level="low", difficulty="easy", recommended_action="self_repair", procedure_status="reviewed",
        service_search=report["service_search"], applicability=guide.applicability, tools=visuals.tools, parts=visuals.parts, repair_steps=steps,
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
    sections = [f"### {target.name} {work} 방법", assessment_summary(result), "다음 조건에 해당할 때 적용할 수 있습니다.\n"
                + "\n".join(f"- {condition}" for condition in result.applicability)]
    if result.possible_causes:
        sections.append("### 가능한 원인\n" + "\n".join(f"- {cause.name} — {cause.reason}" for cause in result.possible_causes))
    for label, items in (("준비물과 공구", result.tools), ("부품", result.parts)):
        if items:
            sections.append(f"**{label}** · " + ", ".join(
                f"{item.name} ({item.purchase_condition})" if item.purchase_condition else item.name for item in items
            ))
    sections.append("\n".join(f"{index}. **{step.title}** · {step.description}\n   주의: {step.precautions}\n   완료 확인: {step.completion_check}" for index, step in enumerate(steps, 1)))
    sections.append("### 작업 중단 조건\n" + "\n".join(f"- {condition}" for condition in result.stop_conditions))
    sections.extend(result.limitations)
    if sources:
        sections.append(f"[1] {sources[0].title}")
    return RepairCompletion(trace.model, "reviewed_guide", result, "\n\n".join(sections), images)
