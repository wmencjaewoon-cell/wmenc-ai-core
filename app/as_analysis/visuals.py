"""Attach reviewed assets and tightly matched public images to validated specialist steps."""

import asyncio
import re
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, Field

from app.as_analysis.diagnostics import AnalysisTrace, ValidatedStep
from app.as_analysis.repair_validation import HAZARDOUS_TARGET, contains_unsafe_work
from app.as_analysis.reviewed_guides import AssetKind, ReviewedGuide, ReviewedGuides, public_https
from app.as_analysis.targets import TARGET_BY_ID, compact, mentions_target
from app.errors import ApiError
from app.product_catalog import KINDS, ProductKind, product_kind
from app.repair_schema import ImageLinks, RepairItem, RepairResult, RepairStep
from app.schemas import ImageGroup, ImageResult, ImageSearchMetadata
from app.search_results import authoritative_domain, url_key
from app.searxng import SearXNGClient

_ACTIONS = {"adjust": ("조정", "조임"), "clean": ("청소", "세척"), "restore": ("보수", "복구"), "replace": ("교체", "장착")}
_GENERIC_TERMS = {"작업", "방법", "확인", "정상", "수리", "참고", "단계", "교체", "사용"}
_BULB_MANUFACTURERS = frozenset({"ikea.com", "philips.com", "philips-hue.com", "signify.com", "ledvance.com", "osram.com"})
_BULB_SUBJECT = re.compile(r"교체형\s*(?:전구|광원)|나사식\s*전구|전구\s*소켓|light\s*bulbs?|screw[- ](?:base|in)\s*bulbs?", re.I)
_OTHER_BULB_USE = re.compile(r"전기차|차량|자동차|바이크|번호판|헤드라이트|연예|배선|전선|차단기|스위치|car|vehicle|headlight|wiring", re.I)
_REVIEWED_PHASES = {
    "compatibility": ("규격", "치수", "소켓", "호환", "specification", "fitting", "socket"),
    "remove": ("분리", "탈거", "분해", "remove", "removal"),
    "repair": ("장착", "연결", "끼우", "설치", "install", "fit", "insert", "교체"),
}


class SpecialistStep(ValidatedStep, ImageLinks):
    step_id: str
    precautions: str | None = None
    completion_check: str | None = None


class RepairImage(BaseModel):
    id: int
    kind: AssetKind
    image_url: str
    source_url: str
    description: str
    related_step_ids: list[str]
    verification_status: Literal["reviewed", "metadata_matched"]


class RepairImageSearch(BaseModel):
    query: str
    result_count: int = 0
    linked_count: int = 0
    status: str


class RepairVisuals(BaseModel):
    steps: list[SpecialistStep] = Field(default_factory=list)
    tools: list[RepairItem] = Field(default_factory=list)
    parts: list[RepairItem] = Field(default_factory=list)
    images: list[RepairImage] = Field(default_factory=list)
    searches: list[RepairImageSearch] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ImagePlan:
    kind: AssetKind
    subject: str
    steps: tuple[str, ...]
    target_id: str | None = None
    action_words: tuple[str, ...] = ()
    step_words: frozenset[str] = field(default_factory=frozenset)
    product: ProductKind | None = None
    item: RepairItem | None = None
    manufacturer_domains: frozenset[str] = frozenset()

    @property
    def query(self) -> str:
        suffix = self.action_words[0] if self.action_words else "형태"
        return f"{self.subject} {suffix}"


def _step_plans(target_id: str, operation: str, steps: list[SpecialistStep] | list[RepairStep],
                product_name: str | None = None) -> list[ImagePlan]:
    """Only catalog nouns and phase verbs leave Core. Free-text titles stay local."""
    target = TARGET_BY_ID.get(target_id)
    product = None if target else next((p for p in KINDS if p.name == product_name), None)
    if not (target or product) or operation not in _ACTIONS:
        return []
    subject = target.name if target else product.name
    plans = []
    # When queries are capped, prioritise the actual repair over preparation.
    for phase in ("repair", "compatibility", "remove"):
        actions = _ACTIONS[operation] if phase == "repair" else _REVIEWED_PHASES[phase]
        for step in steps:
            if step.image_ids or step.phase != phase:
                continue
            words = frozenset(re.findall(r"[가-힣A-Za-z]{2,}", step.title)) - _GENERIC_TERMS
            if words:
                specific = words.difference(actions)
                plans.append(ImagePlan("repair_step", subject, (step.step_id,), target_id,
                                       actions, specific or words, product=product))
    return plans


def _plans(visuals: RepairVisuals, trace: AnalysisTrace) -> list[ImagePlan]:
    plans = []
    for target_id in trace.target_ids:
        target = TARGET_BY_ID.get(target_id)
        steps = [step for step in visuals.steps if step.target_id == target_id]
        if not steps:
            continue
        operations = set(trace.target_operations.get(target_id, ()))
        if len(operations) == 1:
            plans.extend(_step_plans(target_id, next(iter(operations)), steps, trace.product_names.get(target_id)))
        if target:
            plans.append(ImagePlan("target", target.name, tuple(step.step_id for step in steps), target_id))
    for kind, items in (("tool", visuals.tools), ("part", visuals.parts)):
        for item in items:
            product = product_kind(item.name)
            steps = tuple(step.step_id for step in visuals.steps if compact(item.name) in compact(step.detail))
            if steps and product and product.name != "나사":
                plans.append(ImagePlan(kind, product.name, steps, product=product, item=item))
    return plans


def _reviewed_plans(visuals: RepairVisuals, guide: ReviewedGuide) -> list[ImagePlan]:
    target = TARGET_BY_ID[guide.target_id]
    host = urlsplit(guide.source_url or "").hostname
    manufacturer = frozenset({host}) if host else frozenset()
    if guide.required_confirmation == "lighting_bulb":
        manufacturer |= _BULB_MANUFACTURERS
    if not manufacturer:
        return []
    plans = []
    for step in visuals.steps:
        if step.image_ids or step.target_id != target.id or step.phase not in _REVIEWED_PHASES:
            continue
        if guide.required_confirmation and step.phase == "remove":
            continue
        phase = (_ACTIONS[guide.operation] if step.phase == "repair" and guide.operation != "replace"
                 else _REVIEWED_PHASES[step.phase])
        subject = f"{target.name} 소켓" if guide.required_confirmation and step.phase == "compatibility" else target.name
        detail = frozenset(re.findall(r"[가-힣A-Za-z]{2,}", step.title)) - _GENERIC_TERMS
        plans.append(ImagePlan("repair_step", subject, (step.step_id,), target.id, phase, detail,
                               manufacturer_domains=manufacturer))
    return plans


def _matches(plan: ImagePlan, image: ImageResult, trusted_domains: frozenset[str]) -> bool:
    if not image.source_url:
        return False
    text = f"{image.title or ''} {image.description or ''}"
    if contains_unsafe_work(text) or HAZARDOUS_TARGET.search(text):
        return False
    if plan.manufacturer_domains:
        host = urlsplit(image.source_url).hostname or ""
        if not any(host == domain or host.endswith("." + domain) for domain in plan.manufacturer_domains):
            return False
        title = text.casefold()
        if plan.target_id == "replaceable_bulb":
            return bool(_BULB_SUBJECT.search(text) and not _OTHER_BULB_USE.search(text)
                        and any(word in title for word in plan.action_words if word != "교체"))
        if target := TARGET_BY_ID.get(plan.target_id or ""):
            named = mentions_target(text, target)
            if target.id == "wood_door_handle":
                named = named or bool(re.search(r"passage\s*(?:door\s*)?lever|door\s*(?:handle|lever)|방문\s*(?:레버|손잡이)", text, re.I))
            return named and any(word in title for word in plan.action_words if word != "교체")
        return False
    if plan.product:
        if not plan.product.aliases.search(text):
            return False
    elif not (target := TARGET_BY_ID.get(plan.target_id or "")) or not mentions_target(text, target):
        return False
    if plan.kind != "repair_step":
        return True
    host = urlsplit(image.source_url).hostname or ""
    return (any(host == domain or host.endswith("." + domain) for domain in trusted_domains)
            and any(word in text for word in plan.action_words) and any(word in text for word in plan.step_words))


async def build_visuals(
    test_id: UUID, report: dict, trace: AnalysisTrace, guides: ReviewedGuides, searxng: SearXNGClient, *, include_images: bool,
    allow_search: bool = True, reviewed_step_search: bool = False,
) -> RepairVisuals:
    visuals = RepairVisuals(
        steps=[SpecialistStep(**step.model_dump(), step_id=f"{test_id.hex}-{index}")
               for index, step in enumerate(trace.steps, 1)],
        tools=[RepairItem(id=f"tool-{index}", name=name) for index, name in enumerate(report["tools"], 1)],
        parts=[RepairItem(id=f"part-{index}", name=name) for index, name in enumerate(report["parts"], 1)],
    )
    guide = next((entry for entry in guides.guides if entry.id == trace.guide_id), None)
    if guide and guide.step_notes and len(visuals.steps) == len(guide.step_notes) + 1:
        for step, note in zip(visuals.steps[1:], guide.step_notes, strict=True):
            step.precautions, step.completion_check = note.precautions, note.completion_check
    if (not include_images or not visuals.steps or report["recommended_action"] != "self_repair"
            or report["risk_level"] != "low" or report["safety_uncertain"] or report["hazards"]):
        return visuals
    used = set()

    def attach(kind, image_url, source_url, description, step_ids, status, item=None):
        key = url_key(image_url)
        if not step_ids or key in used or len(visuals.images) >= searxng.settings.image_search_max_total:
            return False
        used.add(key)
        image_id = len(visuals.images) + 1
        visuals.images.append(RepairImage(id=image_id, kind=kind, image_url=image_url, source_url=source_url,
                                          description=description, related_step_ids=list(step_ids), verification_status=status))
        for step in visuals.steps:
            if step.step_id in step_ids:
                step.image_ids.append(image_id)
        if item:
            item.image_ids.append(image_id)
        return True

    if guide:
        guide_steps = visuals.steps[1:]
        for asset in guide.images:
            steps = [step.step_id for index, step in enumerate(guide_steps, 1)
                     if step.phase == asset.phase and asset.step_number in {None, index}]
            items = visuals.tools if asset.kind == "tool" else visuals.parts if asset.kind == "part" else []
            item = next((candidate for candidate in items if candidate.name == asset.item), None)
            if len(steps) == 1 and (asset.kind not in {"tool", "part"} or item is not None):
                attach(asset.kind, asset.image_url, asset.source_url, asset.description, steps, "reviewed", item)
    if not allow_search or not searxng.image_enabled:
        return visuals

    candidates = _reviewed_plans(visuals, guide) if reviewed_step_search and guide else _plans(visuals, trace)
    plans = [plan for plan in candidates if not any(
        image.kind == plan.kind and set(image.related_step_ids).intersection(plan.steps) for image in visuals.images
    )]
    await _link_plans(plans, searxng, visuals.searches, attach, searxng.settings.image_search_max_queries)
    return visuals


async def _link_plans(plans: list[ImagePlan], searxng: SearXNGClient,
                      audits: list[RepairImageSearch], attach, budget: int) -> None:
    # Fetch identical queries once. Match in step order, independent of network latency.
    queries = list(dict.fromkeys(plan.query for plan in plans))[:max(0, budget)]

    async def lookup(query: str) -> tuple[RepairImageSearch, list[ImageResult]]:
        audit = RepairImageSearch(query=query, status="no_results")
        try:
            response = await searxng.search_images(query)
        except TimeoutError:
            audit.status = "searxng_timeout"
            return audit, []
        except ApiError as error:
            audit.status = error.detail.code
            return audit, []
        audit.result_count, audit.status = len(response.results), response.status
        return audit, sorted(response.results, key=lambda image: not authoritative_domain(image.source_domain or ""))

    batches = await asyncio.gather(*(lookup(query) for query in queries))
    found = dict(zip(queries, batches, strict=True))
    audits.extend(audit for audit, _ in batches)
    for plan in plans:
        if plan.query not in found:
            continue
        audit, images = found[plan.query]
        for image in images:
            try:
                source_url = public_https(image.source_url or "")
                image_url = public_https(image.image_url)
            except ValueError:
                continue
            if _matches(plan, image, searxng.settings.as_image_trusted_domains) and attach(
                plan.kind, image_url, source_url, f"{plan.subject} 참고 이미지", plan.steps, "metadata_matched", plan.item,
            ):
                audit.linked_count += 1
                break


async def link_chat_steps(result: RepairResult, scope: tuple[str, str] | None,
                          images: ImageSearchMetadata, searxng: SearXNGClient,
                          product_name: str | None = None) -> None:
    """Supplement validated chat steps within the original search and asset limits."""
    if (scope is None or result.procedure_status != "validated" or result.recommended_action != "self_repair"
            or result.hazards or result.clarification or result.risk_level != "low" or not result.repair_steps
            or not searxng.image_enabled or not searxng.settings.as_image_trusted_domains):
        return
    plans = [plan for plan in _step_plans(*scope, result.repair_steps, product_name) if plan.query not in images.image_queries]
    budget = searxng.settings.image_search_max_queries - len(images.image_queries)
    if not plans or budget <= 0 or len(images.images) >= searxng.settings.image_search_max_total:
        return
    used = {url_key(image.image_url) for image in images.images}
    steps = {step.step_id: step for step in result.repair_steps}
    audits: list[RepairImageSearch] = []

    def attach(kind, url, source, description, step_ids, status, item):
        if url_key(url) in used or len(images.images) >= searxng.settings.image_search_max_total:
            return False
        step = steps[step_ids[0]]
        image_id = max((image.id for image in images.images), default=0) + 1
        used.add(url_key(url))
        images.images.append(ImageResult(id=image_id, title=description, image_url=url, source_url=source,
                                         source_domain=urlsplit(source).hostname, content_verification="not_checked"))
        images.image_groups.append(ImageGroup(type="repair_step", title=step.title,
                                              related_step_id=step.step_id, image_ids=[image_id]))
        step.image_ids.append(image_id)
        return True

    await _link_plans(plans, searxng, audits, attach, budget)
    images.image_queries.extend(audit.query for audit in audits)
    images.image_search_checks.extend(audit.model_dump() for audit in audits)
    if any(audit.linked_count for audit in audits):
        images.image_search_used = True
        images.image_search_status = ("success" if all(a.linked_count for a in audits)
                                      and images.image_search_status in {"skipped", "success"} else "partial")
    elif not images.images and images.image_search_status == "skipped":
        if any(a.status in {"success", "no_results"} for a in audits):
            images.image_search_status = "no_results"
        elif all(a.status == "searxng_timeout" for a in audits):
            images.image_search_status = "timeout"
        else:
            images.image_search_status = "unavailable"
