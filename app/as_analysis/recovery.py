"""Bounded recovery shared by the Market worker and chat. No product-specific routes."""
from __future__ import annotations

import copy
import logging
import re

from pydantic import ValidationError

from app.as_analysis.clarification import Observations, focused_card_ok, repeated_question
from app.as_analysis.decision import Decision, QuestionCheck, checked_focus
from app.as_analysis.targets import compact
from app.as_analysis.request_scope import access_known, requested_goal
from app.as_analysis.work_scope import grounded_target, inaccessible, invasive

logger = logging.getLogger(__name__)


def focus_failure(error: Exception) -> str:
    # Never log the exception or its input. Both may contain private model output.
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, ValidationError):
        return "schema"
    if isinstance(error, ValueError):
        return "format"
    return "provider"


def decode_focus(raw: dict, *, channel: str, analysis_id=None) -> dict | None:
    card = checked_focus(raw)
    if card is None:
        check = QuestionCheck.model_validate(raw["question_check"])
        logger.info("A/S focus_veto channel=%s analysis_id=%s status=%s distinct_paths=%d",
                    channel, analysis_id, check.status, len(set(check.paths)))
    return card


# A verified branch distinguishes viable exterior work from a reason to stop.
# It cannot issue a repair permission. The next turn must run every check again.
_ACCESS = (
    "이미 보신 위치는 실내 바닥에 서서 무리 없이 손이 닿는 곳인가요?",
    "실내 바닥에 서서 편하게 손이 닿는 위치예요", "바닥에 서서는 손이 닿지 않아요",
)
_SERVICE = (
    "제품 설명이나 표시에서 이 부위의 사용자 교체 가능 여부를 보셨나요?",
    "사용자가 직접 교체할 수 있다고 표시돼 있어요", "전문가만 교체하도록 표시돼 있어요",
)
_CONDITION = (
    "이미 보신 부분에서 주변까지 손상이 이어졌나요?",
    "주변까지 손상된 흔적은 없었어요", "주변까지 깨지거나 크게 손상됐어요",
)


def observation_card(decision: Decision | None, purpose: str | None, facts: Observations,
                     history: tuple[str, ...], *, safety: bool, rejected: str = "", request: str = "") -> dict | None:
    if (not decision or decision.access == "unsafe" or decision.boundary == "professional"
            or purpose not in {"diagnose", "replace", "install", "maintain", "clean", "use"}
            or not grounded_target(decision.subject_quote, facts.text)
            or inaccessible(facts.text) or invasive(facts.text) or facts.replacement_blocked
            or any(q == card[0] for q in history[::2] for card in (_ACCESS, _SERVICE, _CONDITION))):
        return None
    # Never invent a fastener, diagnosis, component or material from a hypothesis.
    goal = requested_goal(request or facts.text.partition("\n")[0])
    if goal == "local_repair":
        row = _CONDITION if access_known(facts.text) else _ACCESS
    elif (purpose == "replace" or goal == "replacement") and decision.boundary != "surface":
        row = _SERVICE
    elif safety or decision.access == "unknown":
        row = _ACCESS
    else:
        row = _CONDITION
    question, first, second = row
    if repeated_question(question, rejected) or not facts.accepts_question(question):
        return None
    known = compact(facts.text + " " + " ".join(history[::2]))
    if row == _ACCESS and ((decision.access == "observed" and goal == "open")
                           or re.search("손이?닿|접근가능", known)):
        return None
    if row == _SERVICE and re.search("사용자(?:가)?(?:직접)?교체|전문가만교체", known):
        return None
    if row == _CONDITION and re.search("바탕|주변.{0,8}(?:손상|멀쩡|깨지)", known):
        return None
    options = [{"value": value, "label": label} for value, label in (
        ("observed_clear", first), ("observed_limit", second), ("unknown", "정확히 모르겠어요"))]
    if (all(facts.accepts_option(o["label"]) for o in options)
            and focused_card_ok(question, options, history[::2], history[1::2])):
        return {"question": question, "options": options}
    return None


def blocked_answer(answers) -> bool:
    return any(answer == row[2] for answer in answers for row in (_ACCESS, _SERVICE, _CONDITION))


def surface_anchor(decision: Decision | None, facts: Observations, target: str, operation: str) -> str | None:
    """Can a fresh proposal be requested? Never rename an existing procedure."""
    if (not decision or decision.boundary != "surface" or decision.access != "conditional"
            or operation not in {"clean", "restore"} or invasive(facts.text) or inaccessible(facts.text)
            or facts.replacement_blocked or facts.damaged_attachment or facts.unresolved_observation()
            or invasive(target) or inaccessible(target) or not facts.compatible(target)
            or not grounded_target(target, target)):
        return None
    subject = decision.subject_quote.strip()
    if not re.fullmatch(r"[가-힣A-Za-z0-9]+(?: [가-힣A-Za-z0-9]+)*", subject):
        return None
    key, proposed = compact(subject), compact(target)
    if (len(key) < 2 or subject not in facts.text or not grounded_target(subject, facts.text)
            or not facts.names_target(subject)
            or not facts.compatible(subject) or not proposed.startswith(key) or proposed == key
            or grounded_target(target, facts.text)):
        return None
    return subject


def anchored_schema(schema: dict, subject: str, operation: str) -> dict:
    """Constrain only the new draft. The model can still abstain or ask."""
    result = copy.deepcopy(schema)
    defs = result["$defs"]
    defs["Decision"]["properties"]["subject_quote"]["enum"] = [subject]
    fields = defs["GuideDraft" if "GuideDraft" in defs else "RepairPermission"]["properties"]
    fields["target"]["enum"] = [subject]
    fields["operation"]["enum"] = [operation]
    return result


ANCHOR_PROMPT = """
이전 초안에 사용자가 말하지 않은 세부 부위가 붙어 폐기했다. 원문에 있는 대상 자체의 겉면만 다시 판단한다.
구체적인 위치는 설명에만 쓴다. 부품, 도구, 재료를 대상으로 바꾸지 않는다.
분해 없는 표면 작업만으로 해결할 수 없거나 위험하면 직접 수리를 제안하지 않는다. 부족하면 관찰 질문을 한다.
"""
