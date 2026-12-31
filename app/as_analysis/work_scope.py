"""One work-scope policy for chat, specialist and Market. No fixture catalogue grants DIY."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from app.as_analysis.targets import compact, target_identity
from app.as_analysis.request_scope import requested_goal, tool_ownership
from app.work_guidance import observed_text

if TYPE_CHECKING:
    from app.as_analysis.decision import Decision

# Hazard and action constraints, independent of product names. Reject an instruction even
# if a generated warning elsewhere purports to make it safe.
_EXPOSURE = re.compile(
    r"사다리|고소작업|높은곳|추락위험|지붕위|발판위|난간(?:밖|위|너머)|창(?:문)?(?:밖|외부)으로"
    r"|(?:의자|책상|상자|발판|난간)(?:를|을|에|위에)?(?:딛|밟|올라|서서)"
    r"|(?:몸|상체)(?:을)?(?:밖으로)?(?:내밀|기울여|내미)|외벽(?:에서|작업|보수|수리)"
    r"|비계작업|달비계|로프작업|매달려|외부에서만(?:접근|작업)"
)
_NO_ACCESS = re.compile(
    r"손(?:이|은|도)?(?:잘|전혀)?(?:안닿|닿지않|못닿|닿을수없)|접근(?:이|은|하기)?(?:어렵|불가|위험|안되|힘들)"
    r"|(?:실외|외부|밖)에서만|(?:추락|낙하)위험"
)
_HIDDEN = re.compile(
    r"활선|배선|전선|전기단자|전원부|분전|배전반|가스(?:관|밸브|배관|호스|설비|연결)|냉매|가압|고압"
    r"|내력벽|하중지지|구조체|방화문|보일러내부|매립|석면|용접(?!착)|납땜|천공|(?<!기존)타공|절단|전동공구"
    r"|(?:벽|천장|바닥)(?:속|내부)|(?:내부|본체|배관|구동부|장치|기기|설비)(?:의|를|을)?(?:개방|해체|분해|탈거)"
    r"|(?:커버|외함|케이스)(?:를|을)?(?:열어|열고|벗겨|분해)|(?:압력|전압|전류)(?:을|를)?측정"
    r"|(?:내부|전기|고정)회로|기판|모터내부|중량물|강산|강알칼리|인화성|유독|화기|락스|염산|가성소다"
    r"|(?:약품|세제|세정제|용제).{0,12}(?:혼합|섞)|전동드릴|칼날|커터칼|절삭|그라인더"
)
_BLOCKED = re.compile(r"안쪽배관|배관내부|내부부품|내부장치|내부설비|내부기구|내부구조|내부배관|내부전원|전기설비|급수관|배관본체|내부$|구조부$|본체$")
_GENERIC = re.compile(r"(?:물건|작업|대상|부위|부분|문제|손상|표면|제품|부품|시설|설비|도구|장치|장비|이것|여기|수리|미확인|불명|전체|외부|내부|해당부품|생활설비)")
_NEGATIVE = re.compile(r"^(?:은|는|이|가|도|을|를)?(?:전혀|잘)?(?:없|아니|아닌|모르|불명|미확인|보이지않|안보)")
_STOP = re.compile(r"(?:중단|멈추|시작하지|하지마|사용하지|접근하지|쓰지않|금지)(?:하세요|합니다|세요|마세요|십시오|한다|할것)?$")

SURFACE_CONDITION = "실내 바닥에 선 채 손이 닿고 분해 없이 겉면만 작업할 수 있을 때로 한정합니다."
SURFACE_STOP = "높은 곳에 오르거나 몸을 밖으로 내밀어야 하면 작업을 시작하지 마세요."
_OPENING = re.compile(
    r"(?:분해|해체|탈거|절단|절개|배관연결|나사풀기|탈착|타공)(?!없이|하지않|금지|하지마)"
    r"|(?:나사|볼트|너트|뚜껑|덮개|본체|커버|외함|케이스)(?:를|을)?(?:열|해체|벗|분리|풀|떼|제거)"
)


def surface_violation(decision: Decision | None, steps, *, notes=()) -> bool:
    if not decision or decision.boundary != "surface":
        return False
    # The same boundary applies to every user-visible step field.
    fields = ("title", "detail", "description", "precautions", "completion_check")
    for step in steps:
        if step.phase == "remove" or any(_OPENING.search(compact(getattr(step, field, "") or ""))
                                         for field in fields):
            return True
    return any(_OPENING.search(compact(value)) for value in notes)


def inaccessible(text: str) -> bool:
    return exposed(text) or bool(_NO_ACCESS.search(compact(text)))


def review_scope(decision: Decision | None) -> dict:
    return decision.model_dump(include={"subject_quote", "boundary", "access", "access_quote"}) if decision else {}



def exposed(text: str) -> bool:
    """Explicit work at height. A denial must immediately follow the hazard."""
    value = compact(text)
    for match in _EXPOSURE.finditer(value):
        if not re.match(r"(?:을|를|가|이|는|은|도)?(?:없이|필요없|없어도|사용하지않고|쓰지않고)", value[match.end():]):
            return True
    return False


def invasive(text: str) -> bool:
    return any(_HIDDEN.search(compact(line)) or exposed(line) for line in text.splitlines())


def instruction_risk(text: str) -> bool:
    for clause in re.split(r"[.!?。;\n,]|(?<=말고)\s+|(?<=않고)\s+", text):
        value = compact(clause)
        if not invasive(value):
            continue
        if (stop := _STOP.search(value)) and not re.search(
            r"올라가|올라서|밟고|내밀어|내밀고|열어|열고|벗겨|뜯어|연결해|(?:연결|분해|절단|해체|조작|설치|사용|조정)(?:후|한|하고|하여|한뒤)|합니다|하세요",
            value[:stop.start()]
        ):
            continue
        return True
    return False


def grounded_target(target: str, facts: str) -> bool:
    """Aliases can confirm a subject, never widen the allowed actions."""
    key = compact(target)
    if (len(key) < 2 or _GENERIC.fullmatch(key) or _BLOCKED.search(key) or invasive(key)
            or not re.search(r"[가-힣A-Za-z]", key)):
        return False
    lines = [compact(observed_text(line)) for line in facts.splitlines()]
    for alias in target_identity(target).names:
        name = compact(alias)
        for line in reversed(lines):
            if name in line:
                return not _NEGATIVE.match(line.rsplit(name, 1)[1])
    return False


@dataclass(frozen=True)
class Assessment:
    route: Literal["candidate", "clarify", "professional"]
    code: str | None = None


def assess_work(facts: str, scope: list[dict], *, risk: str | None, information: str | None,
                hazards: bool, decision: Decision | None, unknown: bool = False, request: str = "") -> Assessment:
    """Only a candidate can reach independent procedure checks. Never authorize work here."""
    facts = facts.replace("이전 선택:", "")
    if hazards or risk not in {None, "low"} or invasive(observed_text(facts)) or _NO_ACCESS.search(compact(facts)):
        return Assessment("professional", "unsafe_environment")
    if unknown:
        return Assessment("professional", "scope_unconfirmed")
    if requested_goal(request) == "local_repair" and any(p["operation"] == "replace" for p in scope):
        return Assessment("clarify", "scope_observation_missing")
    if decision:
        if risk != "low" or information != "sufficient":
            return Assessment("clarify", "scope_observation_missing")
        if decision.boundary == "professional" or decision.access == "unsafe":
            return Assessment("professional", "unsafe_boundary")
        if decision.boundary == "unknown" or decision.access == "unknown":
            return Assessment("clarify", "scope_observation_missing")
        if decision.access == "conditional" and decision.boundary != "surface":
            return Assessment("clarify", "scope_observation_missing")
        if decision.access == "observed":
            quote = compact(decision.access_quote)
            if (len(quote) < 3 or tool_ownership(quote) or quote == compact(decision.subject_quote)
                    or not any(quote in compact(line) for line in facts.splitlines())):
                return Assessment("clarify", "scope_evidence_missing")
        # A quote about a second object in the same message proves nothing
        # about the one we would work on. Only the server can resolve aliases.
        subject = target_identity(decision.subject_quote)
        if (not grounded_target(decision.subject_quote, facts)
                or any(target_identity(item["target"]).id != subject.id for item in scope)):
            return Assessment("clarify", "scope_subject_missing")
    if information == "missing" or not scope:
        return Assessment("clarify", "scope_observation_missing")
    for permission in scope:
        if permission["operation"] not in {"restore", "clean", "adjust", "replace"}:
            return Assessment("professional", "scope_operation_unknown")
        target = permission["target"]
        if not grounded_target(target, facts):
            return Assessment("clarify", "scope_unapproved_target")
        if decision and decision.boundary == "surface" and permission["operation"] == "replace":
            return Assessment("clarify", "scope_observation_missing")
    return Assessment("candidate")
