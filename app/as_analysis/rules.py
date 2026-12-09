"""Safety signals and product domains for the Market format."""

import re
from typing import get_args

from app.as_analysis.analysis_schema import Hazard
from app.repair_safety import HAZARD_NOTICES, detect_hazards
from app.search_query import normalize_query

_DOMAIN_PATTERNS = tuple((name, re.compile(pattern)) for name, pattern in (
    ("shower", r"샤워\s*(?:기|헤드|호스|수전)"),
    ("toilet", r"변기|물\s*내림"),
    ("washbasin", r"세면(?:대|기)"),
    ("door", r"(?<![가-힣])문(?:이|을|에|에서|은|는)|경첩|문짝|문틀|현관문|중문|미닫이|여닫이"),
    ("light", r"전등|조명|전구"),
    ("faucet", r"수전|수도꼭지"),
))
_ELECTRICAL_DANGER = re.compile(
    r"분전반|배전반|배선|전선|감전|스파크|합선|누전|전기.{0,8}내부|"
    r"(?:차단기|콘센트).{0,12}(?:내부|탄|연기|불꽃|과열)|반복.{0,6}차단|wiring|sparks?", re.I,
)
_EMERGENCY = re.compile(
    r"가스.{0,12}(?:냄새|새|누출)|연기|불꽃|(?:탄|타는)\s*냄새|감전|붕괴|"
    r"천장.{0,12}(?:처지|무너)|대량\s*누수|침수|gas.{0,10}(?:smell|leak)|smoke|sparks", re.I,
)
_MARKET_HAZARDS = frozenset(get_args(Hazard))


def detect_domain(description: str, clarification_answer: dict[str, str] | None = None) -> str:
    primary = description.split("사용자 설명:", 1)[-1]
    answer = " ".join((clarification_answer or {}).values())
    for evidence in (primary, description, answer):
        for domain, pattern in _DOMAIN_PATTERNS:
            if pattern.search(evidence):
                return domain
    return "general"


def observed_safety(text: str) -> dict | None:
    text = normalize_query(text)
    flags = list(detect_hazards(text))
    electrical_danger = bool(_ELECTRICAL_DANGER.search(text))
    # A light that is already off can be clarified using observations only.
    if "electrical" in flags and not electrical_danger:
        flags.remove("electrical")
    if electrical_danger and "electrical" not in flags:
        flags.append("electrical")
    emergency = bool(_EMERGENCY.search(text))
    if not flags and not emergency:
        return None
    notices = [HAZARD_NOTICES[flag] for flag in flags]
    reason = ("즉시 안전한 곳으로 이동하고 긴급 대응을 요청해 주세요." if emergency
              else "직접 작업을 중단하고 전문가에게 안전 점검을 요청해 주세요.")
    return {
        "issue_area": "안전 점검", "problem_summary": "설명 또는 확인 내용에 안전상 주의가 필요한 징후가 있습니다.",
        "hazards": [flag for flag in flags if flag in _MARKET_HAZARDS],
        "risk_level": "high", "safety_uncertain": True,
        "recommended_action": "emergency" if emergency else "expert_required",
        "reason": " ".join([reason, *notices]), "limitations": ["실제 위험 상태는 현장에서 확인해야 합니다."],
    }
