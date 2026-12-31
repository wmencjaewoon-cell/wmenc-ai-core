"""Safety signals and product domains for the Market format."""

import re
from typing import get_args

from app.as_analysis.analysis_schema import Hazard
from app.as_analysis.work_scope import exposed
from app.as_analysis.targets import TARGETS, mentions_target
from app.repair_safety import HAZARD_NOTICES, detect_hazards
from app.search_query import normalize_query
from app.work_guidance import observed_text

# Bind a panel to its parent. A room door near a cabinet is a different asset.
_CABINET_PANEL = re.compile(
    r"(?:싱크대|씽크대|주방\s*가구|가구|수납장|상부장|하부장|붙박이장|옷장|신발장|책장|장롱|캐비닛)"
    r"(?:의)?\s*(?:(?:왼쪽|오른쪽|한쪽|위쪽|아래쪽|상부|하부)\s*)?(?:문짝|문(?!제|의|화)|도어)"
)
_KITCHEN = re.compile(r"싱크대|씽크대|주방|상부장|하부장")
PANEL_SERVICE = "싱크대 문짝 수리"
FURNITURE_SERVICE = "가구 수리"
SERVICE_ALTERNATIVES = {
    PANEL_SERVICE: (FURNITURE_SERVICE,),
    "가구 경첩 수리": (FURNITURE_SERVICE,),
    "가구 손잡이 수리": (FURNITURE_SERVICE,),
    "가구 부속 수리": (FURNITURE_SERVICE,),
}

_DOMAIN_PATTERNS = tuple((name, re.compile(pattern)) for name, pattern in (
    ("shower", r"샤워\s*(?:기|헤드|호스|수전)"),
    ("toilet", r"변기|물\s*내림"),
    ("drain", r"배수(?:구|망|관)?|거름망|물\s*빠짐"),
    ("washbasin", r"세면(?:대|기)"),
    ("cabinet", _CABINET_PANEL.pattern),
    ("cabinet", r"(?:가구|수납장|서랍|싱크대).{0,14}(?:손잡이|경첩|힌지)"),
    ("door", r"(?<![가-힣])문(?:이|을|에|에서|은|는)|문\s*손잡이|방문|경첩|문짝|문틀|현관문|중문|미닫이|여닫이"),
    ("wallpaper", r"벽지|도배"),
    ("light", r"전등|조명|전구|등기구"),
    ("faucet", r"수전|수도꼭지"),
))
_ELECTRICAL_DANGER = re.compile(
    r"분전반|배전반|배선|전선|감전|스파크|합선|누전|전기.{0,8}내부|"
    r"(?:차단기|콘센트).{0,12}(?:내부|탄|연기|불꽃|과열|반복)|반복.{0,6}차단|"
    r"소켓.{0,10}(?:파손|손상|깨졌|깨져)|"
    r"(?:조명|등기구|스위치|소켓|콘센트|LED\s*컨버터|안정기).{0,12}(?:분해|뜯|열어|벗기|탈거)|wiring|sparks?", re.I,
)
_LIGHT_SUBJECT = re.compile(r"전등|조명|전구|등기구|형광등|광원|(?:일체형\s*LED|LED\s*등(?!록))", re.I)
LIGHT_OUTAGE = r"(?:나갔|나간(?!\s*(?:게|것이)\s*아니)|나감|나가(?:서|요|버|네|는데|고)|꺼졌|꺼진|먹통)"
LIGHT_NOT_TURNING_ON = re.compile(
    r"안(?:켜|들어[와오옵옴])|(?:켜지지|들어오지|점등되지)않|점등(?:안됨|불량)|고장|불이안와|작동(?:이)?안|작동하지않|안돼|안되"
    rf"|(?:{_LIGHT_SUBJECT.pattern}|불|전원)(?:이|가|은|는|도|만)?"
    rf"(?:갑자기|아예|완전히|자꾸|계속|또|다|전부|한꺼번에|같이|함께){{0,3}}{LIGHT_OUTAGE}", re.I,
)
_LIGHT_WATER = r"누수|물.{0,5}(?:닿|떨어|들어|새)|물기|젖었"
_LIGHT_SIGN = (
    rf"(?:탄|타는)\s*냄새|스파크|불꽃|연기|과열|{_LIGHT_WATER}|감전"
    r"|(?:소켓|등기구|전구).{0,10}(?:파손|손상|깨졌|깨져|갈라졌)|(?:전선|배선).{0,6}(?:노출|보여)"
)
_LIGHT_DANGER_SIGNS = re.compile(_LIGHT_SIGN)
_EMERGENCY = re.compile(
    r"가스.{0,12}(?:냄새|새|누출)|연기|불꽃|(?:탄|타는)\s*냄새|감전|붕괴|"
    r"천장.{0,12}(?:처지|무너)|대량\s*누수|침수|gas.{0,10}(?:smell|leak)|smoke|sparks", re.I,
)
_MARKET_HAZARDS = frozenset(get_args(Hazard))
_DOMAIN_TRADES = {
    "shower": "욕실 수전 수리", "toilet": "변기 수리", "drain": "배수구 막힘 수리", "washbasin": "세면대 설비 수리",
    "cabinet": "가구 부속 수리", "door": "방문 수리", "wallpaper": "벽지 부분 보수", "light": "조명 수리", "faucet": "수전 점검",
}
_HAZARD_TRADES = {
    "electrical": "전기 안전 점검", "electrical_leak": "누전 안전 점검", "hidden_pipe": "누수 탐지 설비", "major_leak": "누수 탐지 설비",
    "gas": "가스 설비 안전 점검", "structural": "건축 구조 안전 점검", "heating": "보일러 안전 점검",
}


# Only these server-owned terms can become automatic public service queries.
SERVICE_TRADES = tuple(dict.fromkeys([
    *(t.trade for t in TARGETS if t.trade), *_DOMAIN_TRADES.values(), PANEL_SERVICE, FURNITURE_SERVICE,
]))


def detect_domain(description: str, clarification_answer: dict[str, str] | None = None) -> str:
    primary = description.split("사용자 설명:", 1)[-1]
    answer = " ".join((clarification_answer or {}).values())
    for evidence in (primary, description, answer):
        for domain, pattern in _DOMAIN_PATTERNS:
            if pattern.search(evidence):
                return domain
    return "general"


def diagnosis_service_terms(description: str, answer: dict[str, str] | None, hazards: list[str]) -> list[str]:
    if hazards:
        return list(dict.fromkeys(_HAZARD_TRADES[hazard] for hazard in hazards if hazard in _HAZARD_TRADES))[:4]
    primary = description.split("사용자 설명:", 1)[-1]
    specific = [target.trade for target in TARGETS if target.trade and mentions_target(primary, target)]
    if _CABINET_PANEL.search(primary) and detect_domain(primary) == "cabinet":
        # A generic "문 경첩" match must not turn a cabinet into a room door.
        furniture = [trade for trade in specific if trade.startswith("가구 ")]
        if furniture:
            return list(dict.fromkeys(furniture))[:4]
        return [PANEL_SERVICE if _KITCHEN.search(primary) else FURNITURE_SERVICE]
    if specific:
        return list(dict.fromkeys(specific))[:4]
    domain = detect_domain(primary)
    if domain == "general":
        domain = detect_domain(description, answer)
    trade = _DOMAIN_TRADES.get(domain)
    return [trade] if trade else []


def light_failure(description: str) -> bool:
    return lighting_subject(description) and bool(LIGHT_NOT_TURNING_ON.search(re.sub(r"\s+", "", description)))


def lighting_subject(text: str) -> bool:
    return bool(_LIGHT_SUBJECT.search(text))


def observed_electrical_danger(text: str) -> bool:
    lighting = lighting_subject(text)
    observed = observed_text(text)
    return bool(_ELECTRICAL_DANGER.search(observed) or (lighting and _LIGHT_DANGER_SIGNS.search(observed)))


def observed_lighting_warning(text: str) -> bool:
    return lighting_subject(text) and bool(_LIGHT_DANGER_SIGNS.search(observed_text(text)))


def observed_lighting_water(text: str) -> bool:
    return any(lighting_subject(clause) and re.search(_LIGHT_WATER, observed_text(clause))
               for clause in re.split(r"[.!?;\n]|\s+(?:그리고|또한)\s+", text))


def observed_safety(text: str) -> dict | None:
    text = observed_text(normalize_query(text))
    flags = list(detect_hazards(text))
    electrical_danger = observed_electrical_danger(text)
    # A light that is already off can be clarified using observations only.
    if "electrical" in flags and lighting_subject(text) and not electrical_danger and not re.search(r"계속\s*(?:깜빡|점멸)", text):
        flags.remove("electrical")
    if electrical_danger and "electrical" not in flags:
        flags.append("electrical")
    emergency = bool(_EMERGENCY.search(text))
    if not flags and not emergency and exposed(text):
        return {"issue_area": "작업 위치", "problem_summary": "추락 위험이 있는 작업입니다.",
                "risk_level": "high", "safety_uncertain": True, "recommended_action": "expert_required",
                "reason": "높은 곳에 올라가거나 몸을 밖으로 내밀지 말고 전문가에게 점검을 요청하세요.",
                "professional_checks": ["전문가가 현장 접근 방법과 안전 장비를 확인합니다."]}
    if not flags and not emergency:
        return None
    notices = [HAZARD_NOTICES[flag] for flag in flags]
    reason = ("즉시 안전한 곳으로 이동하고 긴급 대응을 요청해 주세요." if emergency
              else "직접 작업을 중단하고 전문가에게 안전 점검을 요청해 주세요.")
    terms = diagnosis_service_terms(text, None, flags)
    return {
        "issue_area": "안전 점검", "problem_summary": "설명 또는 확인 내용에 안전상 주의가 필요한 징후가 있습니다.",
        "hazards": [flag for flag in flags if flag in _MARKET_HAZARDS],
        "risk_level": "high", "safety_uncertain": True,
        "recommended_action": "emergency" if emergency else "expert_required",
        "service_search": terms,
        "professional_checks": [f"{term} 담당자가 위험 징후의 발생 지점과 주변 설비의 손상 범위를 확인합니다."
                                for term in terms],
        "reason": " ".join([reason, *notices]), "limitations": ["실제 위험 상태는 현장에서 확인해야 합니다."],
    }
