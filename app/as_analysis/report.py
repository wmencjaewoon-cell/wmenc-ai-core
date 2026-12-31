"""Validate model output and build the Market result contract."""

import json
import logging
import re
from typing import Any, get_args
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from app.as_analysis.analysis_schema import (
    MANUAL_ADAPTERS, MANUAL_MODELS, DiagnosisOutput, GuideKey, Hazard, ManualUnavailable, SelfRepairManual, get_manual_kind,
)
from app.as_analysis.clarification import (
    Observations, distinct_details, distinct_options, insufficient, repeated_question, requires_action,
)
from app.as_analysis.lighting import LightingFacts, lighting_assessment, lighting_facts
from app.as_analysis.diagnostics import ValidatedStep
from app.as_analysis.prompts import LIGHT_FAILURE_SCOPE_CARD
from app.as_analysis.repair_validation import (
    supply_matches, BARE_HANDS, HAZARDOUS_TARGET, INVASIVE_CHECK, MANIPULATION, PASSIVE_OBSERVATION_CHECK, REPAIR_ACTIONS, ManualValidationError,
    RepairMethodError, compact, contains_unsafe_work, filter_service_search, validate_professional_advice,
    purchase_item, valid_store_type, validate_self_repair, validate_specifications,
)
from app.as_analysis.decision import service_choices
from app.as_analysis.recovery import blocked_answer
from app.as_analysis.request_scope import unrelated_observation
from app.as_analysis.work_scope import SURFACE_CONDITION, SURFACE_STOP, assess_work, surface_violation
from app.as_analysis.rules import diagnosis_service_terms, light_failure, lighting_subject, observed_safety
from app.as_analysis.targets import TARGET_BY_ID, approved_targets, target_identity, target_reference
from app.chat_intent import reports_symptom
from app.product_catalog import RETAIL_TRADES, retail_trades, verified_item_store_types
from app.repair_followup import SelectedOption
from app.repair_schema import RepairResult
from app.repair_safety import public_text

logger = logging.getLogger(__name__)
_MANUAL_JSON = TypeAdapter(Any)


ALLOWED_HAZARDS = set(get_args(Hazard))


ALLOWED_RISK_LEVELS = {
    "low",
    "medium",
    "high",
    "unknown",
}


ALLOWED_ACTIONS = {
    "self_repair",
    "complex",
    "expert_required",
    "needs_more_info",
    "emergency",
}


ALLOWED_REPAIRABILITY = {
    "repair_possible",
    "replacement_possible",
    "unknown",
}


ALLOWED_GUIDE_KEYS = set(get_args(GuideKey))


def parse_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()

    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]

    if cleaned.startswith("```"):
        cleaned = cleaned[3:]

    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]

    cleaned = cleaned.strip()

    try:
        result = json.loads(cleaned)

        if isinstance(result, dict):
            return result

    except json.JSONDecodeError:
        pass

    return {
    "issue_area":
        "확인 필요",

    "problem_summary":
        "AI 분석 결과를 구조화하지 못했습니다.",

    "observations":
        [],

    "possible_causes":
        [],

    "hazards":
        [],

    "safety_uncertain":
        True,

    "risk_level":
        "unknown",

    "recommended_action":
        "needs_more_info",

    "repairability":
        "unknown",

    "reason":
        "분석 결과의 형식을 확인하지 못했습니다.",

    "follow_up_questions":
        [],

    "clarification":
        None,

    "limitations": [
        "AI 분석 결과를 정상적으로 구조화하지 못했습니다."
    ],

    "tools":
        [],

    "parts":
        [],

    "repair_steps":
        [],

    "stop_conditions":
        [],

    "safe_checks": [],
    "professional_checks": [],
    "likely_parts": [],

    "professional_tools": [],
    "repair_overview": [],
    "purchase_search": [],
    "service_search": [],

    "guide_key": None,
}


def clean_text(
    value: Any,
    default: str = "",
    max_length: int = 600,
) -> str:
    if not isinstance(value, str):
        return default

    value = value.strip()

    if not value:
        return default

    return value[:max_length]


def clean_list(
    value: Any,
    max_items: int = 8,
    max_length: int = 600,
) -> list[str]:

    # 모델이 배열 대신 문자열 하나를 반환한 경우도
    # 안전하게 배열로 변환
    if isinstance(value, str):
        value = [value]

    if not isinstance(value, list):
        return []

    result: list[str] = []
    seen: set[str] = set()

    for item in value:
        if not isinstance(item, str):
            continue

        cleaned = item.strip()

        if not cleaned:
            continue

        cleaned = cleaned[:max_length]

        key = cleaned.lower()

        if key in seen:
            continue

        seen.add(key)
        result.append(cleaned)

        if len(result) >= max_items:
            break

    return result


def normalize_search_terms(
    value: Any,
    max_items: int = 4,
) -> list[str]:
    # 검색어는 짧은 업종명/유통점 명칭만 사용합니다.
    # 물품별 판매점 매핑을 하드코딩하지 않습니다.
    if not isinstance(value, list):
        return []

    result: list[str] = []
    seen: set[str] = set()

    for term in value:
        if not isinstance(term, str):
            continue

        term = term.strip()

        if not re.fullmatch(
            r"[가-힣A-Za-z0-9][가-힣A-Za-z0-9 ·&()\-]{0,39}",
            term,
        ) or not re.search(r"[가-힣A-Za-z]", term):
            continue

        term = re.sub(r" +", " ", term)
        key = term.casefold()

        if key in seen:
            continue

        seen.add(key)
        result.append(term)

        if len(result) >= max_items:
            break

    return result


def normalize_purchase_search(
    value: Any,
) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []

    result: list[dict[str, Any]] = []
    seen: set[str] = set()

    for entry in value:
        if not isinstance(entry, dict):
            continue

        item = clean_text(
            entry.get("item"),
            max_length=160,
        )

        store_types = normalize_search_terms(
            entry.get("store_types"),
            max_items=4,
        )

        key = item.casefold()

        if not item or not store_types or key in seen:
            continue

        seen.add(key)
        result.append({
            "item": item,
            "store_types": store_types,
        })

        if len(result) >= 6:
            break

    return result


def clean_choice(
    value: Any,
    allowed: set[str],
    default: str,
) -> str:
    if not isinstance(value, str):
        return default

    value = value.strip()

    if value in allowed:
        return value

    return default


def clean_bool(
    value: Any,
    default: bool,
) -> bool:
    if isinstance(value, bool):
        return value

    return default


def sanitize_user_facing_text(
    value: str,
) -> str:
    if not isinstance(value, str):
        return value

    replacements = [
        ("이전 선택:", " "),
        # -------------------------------------------------
        # 긴 문장부터 먼저 치환
        # -------------------------------------------------
        (
            "self_repair로 판단함",
            "셀프 수리가 가능한 상태로 판단됩니다.",
        ),
        (
            "self_repair로 판단",
            "셀프 수리가 가능한 상태로 판단됩니다",
        ),
        (
            "expert_required로 판단함",
            "전문가의 점검이 필요한 상태로 판단됩니다.",
        ),
        (
            "expert_required로 판단",
            "전문가의 점검이 필요한 상태로 판단됩니다",
        ),
        (
            "needs_more_info로 판단함",
            "추가 확인이 필요한 상태로 판단됩니다.",
        ),
        (
            "needs_more_info로 판단",
            "추가 확인이 필요한 상태로 판단됩니다",
        ),
        (
            "complex로 판단함",
            "직접 작업하기에는 다소 복잡한 상태로 판단됩니다.",
        ),
        (
            "complex로 판단합니다",
            "직접 작업하기에는 다소 복잡한 상태로 판단됩니다",
        ),
        (
            "complex로 판단",
            "직접 작업하기에는 다소 복잡한 상태로 판단됩니다",
        ),
        (
            "emergency로 판단함",
            "즉시 안전 확보가 필요한 상태로 판단됩니다.",
        ),
        (
            "emergency로 판단",
            "즉시 안전 확보가 필요한 상태로 판단됩니다",
        ),

        # -------------------------------------------------
        # complex + 조사 조합
        # generic complex 치환보다 반드시 위에 있어야 함
        # -------------------------------------------------
        (
            "complex를 권장합니다.",
            "직접 수리보다는 전문가 점검이 필요한 상태입니다.",
        ),
        (
            "complex를",
            "복잡한 작업을",
        ),
        (
            "complex로",
            "복잡한 작업으로",
        ),
        (
            "complex가",
            "복잡한 작업이",
        ),
        (
            "complex은",
            "복잡한 작업은",
        ),
        (
            "complex는",
            "복잡한 작업은",
        ),

        # -------------------------------------------------
        # 코드명 자체 치환
        # -------------------------------------------------
        (
            "self_repair",
            "셀프 수리",
        ),
        (
            "expert_required",
            "전문가 점검",
        ),
        (
            "needs_more_info",
            "추가 확인 필요",
        ),
        (
            "complex",
            "복잡한 작업",
        ),
        (
            "emergency",
            "긴급 대응",
        ),
    ]

    result = value

    for source, target in replacements:
        result = result.replace(
            source,
            target,
        )

    while ".." in result:
        result = result.replace(
            "..",
            ".",
        )

    return result


def apply_user_facing_text_rules(
    report: dict[str, Any],
) -> dict[str, Any]:

    report["problem_summary"] = (
        sanitize_user_facing_text(
            report["problem_summary"]
        )
    )

    report["reason"] = (
        sanitize_user_facing_text(
            report["reason"]
        )
    )

    report["follow_up_questions"] = [
        sanitize_user_facing_text(item)
        for item in report["follow_up_questions"]
    ]

    clarification = report.get(
        "clarification"
    )

    if clarification is not None:

        clarification["question"] = (
            sanitize_user_facing_text(
                clarification["question"]
            )
        )

        clarification["options"] = [
            {
                "value": option["value"],
                "label":
                    sanitize_user_facing_text(
                        option["label"]
                    ),
            }
            for option
            in clarification["options"]
        ]

    report["limitations"] = distinct_details(
        [sanitize_user_facing_text(item) for item in report["limitations"]],
        previous=(report["reason"], report["problem_summary"]),
    )
    report["possible_causes"] = distinct_details(report["possible_causes"])

    report["safe_checks"] = [
        sanitize_user_facing_text(item)
        for item in report["safe_checks"]
    ]

    report["professional_checks"] = [
        sanitize_user_facing_text(item)
        for item in report["professional_checks"]
    ]

    report["likely_parts"] = [
        sanitize_user_facing_text(item)
        for item in report["likely_parts"]
    ]
    report["professional_tools"] = [
        sanitize_user_facing_text(item)
        for item in report["professional_tools"]
    ]

    report["repair_overview"] = [
        sanitize_user_facing_text(item)
        for item in report["repair_overview"]
    ]

    return report


def normalize_hazards(
    value: Any,
) -> list[str]:
    items = clean_list(
        value,
        max_items=7,
        max_length=40,
    )

    result: list[str] = []

    for item in items:
        if item in ALLOWED_HAZARDS:
            result.append(item)

    return result


def normalize_guide_key(
    value: Any,
) -> str | None:
    if value is None:
        return None

    if not isinstance(value, str):
        return None

    value = value.strip()

    if value in ALLOWED_GUIDE_KEYS:
        return value

    return None


def normalize_clarification(
    value: Any,
) -> dict[str, Any] | None:

    if value is None:
        return None

    if not isinstance(value, dict):
        return None

    question = clean_text(
        value.get("question"),
        default="",
        max_length=200,
    )

    if not question:
        return None

    raw_options = value.get("options")

    if not isinstance(raw_options, list):
        return None

    options: list[dict[str, str]] = []
    seen_values: set[str] = set()
    seen_labels: set[str] = set()

    for item in raw_options[:4]:

        if not isinstance(item, dict):
            continue

        option_value = clean_text(
            item.get("value"),
            default="",
            max_length=80,
        )

        label = clean_text(
            item.get("label"),
            default="",
            max_length=120,
        )

        if not option_value or not label:
            continue

        # value는 영문 snake_case 형태만 허용합니다.
        if not re.fullmatch(
            r"[a-z0-9]+(?:_[a-z0-9]+)*",
            option_value,
        ):
            continue

        label_key = compact(label)
        if option_value in seen_values or label_key in seen_labels:
            continue

        seen_values.add(option_value)
        seen_labels.add(label_key)

        options.append({
            "value": option_value,
            "label": label,
        })

    # 버튼은 최소 2개가 있어야 의미가 있습니다.
    options = distinct_options(question, options, 4)
    if len(options) < 2:
        return None

    return {
        "question": question,
        "options": options,
    }


def normalize_report(
    report: dict[str, Any],
) -> dict[str, Any]:
    normalized = {
        "issue_area":
            clean_text(
                report.get("issue_area"),
                default="확인 필요",
                max_length=150,
            ),

        "problem_summary":
            clean_text(
                report.get("problem_summary"),
                default="증상에 대한 추가 확인이 필요합니다.",
            ),

        "observations":
            clean_list(
                report.get("observations"),
                max_items=8,
            ),

        "possible_causes":
            clean_list(
                report.get("possible_causes"),
                max_items=8,
            ),

        "hazards":
            normalize_hazards(
                report.get("hazards")
            ),

        "safety_uncertain":
            clean_bool(
                report.get("safety_uncertain"),
                default=True,
            ),

        "risk_level":
            clean_choice(
                report.get("risk_level"),
                ALLOWED_RISK_LEVELS,
                "unknown",
            ),

        "recommended_action":
            clean_choice(
                report.get("recommended_action"),
                ALLOWED_ACTIONS,
                "needs_more_info",
            ),

        "repairability":
            clean_choice(
                report.get("repairability"),
                ALLOWED_REPAIRABILITY,
                "unknown",
            ),

        "reason":
            clean_text(
                report.get("reason"),
                default="현재 정보만으로는 추가 확인이 필요합니다.",
            ),

        "follow_up_questions":
            clean_list(
                report.get("follow_up_questions"),
                max_items=5,
            ),

        "clarification":
            normalize_clarification(
                report.get("clarification")
            ),

        "limitations":
    clean_list(
        report.get("limitations"),
        max_items=8,
    ),

"tools":
    clean_list(
        report.get("tools"),
        max_items=10,
        max_length=120,
    ),

"parts":
    clean_list(
        report.get("parts"),
        max_items=10,
        max_length=160,
    ),

"repair_steps":
    clean_list(
        report.get("repair_steps"),
        max_items=10,
        max_length=600,
    ),

"stop_conditions":
    clean_list(
        report.get("stop_conditions"),
        max_items=8,
        max_length=600,
    ),

"safe_checks":
    clean_list(
        report.get("safe_checks"),
        max_items=6,
        max_length=300,
    ),

"professional_checks":
    clean_list(
        report.get("professional_checks"),
        max_items=8,
        max_length=300,
    ),

"likely_parts":
    clean_list(
        report.get("likely_parts"),
        max_items=8,
        max_length=160,
    ),

"professional_tools":
    clean_list(
        report.get("professional_tools"),
        max_items=8,
        max_length=160,
    ),

"repair_overview":
    clean_list(
        report.get("repair_overview"),
        max_items=5,
        max_length=500,
    ),

    "purchase_search":
        normalize_purchase_search(
            report.get("purchase_search")
        ),

    "service_search":
        normalize_search_terms(
            report.get("service_search"),
            max_items=4,
        ),

"guide_key":
    normalize_guide_key(
        report.get("guide_key")
    ),
    }
        # 화면에서 번호를 붙이므로 AI가 생성한 번호는 제거
    for field, max_items in (("repair_steps", 10), ("safe_checks", 6), ("repair_overview", 5)):
        normalized[field] = clean_list([
            re.sub(
                r"^\s*(?:\d{1,2}[.)]\s+)+",
                "",
                step,
            ).strip()
            for step in normalized[field]
        ], max_items=max_items)

    return normalized


def apply_no_image_rules(
    report: dict[str, Any],
    has_image: bool,
) -> dict[str, Any]:

    if has_image:
        no_image_phrases = (
            "사진/영상이 없어",
            "사진·영상이 없어",
            "사진이 없어",
            "영상이 없어",
            "사진/영상 없이",
            "사진·영상 없이",
        )

        report["limitations"] = [
            item
            for item in report["limitations"]
            if not any(
                phrase in item
                for phrase in no_image_phrases
            )
        ]

        return report


    # 사진이 없는데 모델이 실제로 보았다고
    # 표현하지 못하도록 관찰 항목은 비웁니다.
    report["observations"] = []


    limitation = "사진·영상 없이 알려주신 내용을 바탕으로 판단했습니다. 실제 상태가 다르면 작업을 시작하지 마세요."


    filtered_limitations: list[str] = []

    for item in report["limitations"]:
        normalized_item = item.replace(" ", "")

        is_no_image_limitation = (
            "사진없이" in normalized_item
            or "사진/영상없이" in normalized_item
            or "사진·영상없이" in normalized_item
            or "사진이없어" in normalized_item
            or "영상없이" in normalized_item
            or "이미지없이" in normalized_item
        )

        if is_no_image_limitation:
            continue
        if re.fullmatch(r"(?:사진|영상|시각자료|이미지)(?:이|가|의)?(?:없음|부재|미첨부|미제공|없습니다)[.!]?", normalized_item):
            continue

        filtered_limitations.append(item)

    report["limitations"] = [
        limitation,
        *filtered_limitations,
]


    # 사진이 없어도 설명만으로 명확한 저위험 문제라면
    # self_repair / low / safety_uncertain=false를 유지합니다.
    #
    # 예:
    # - 일반 방문 경첩 고정 나사 풀림
    # - 가구 손잡이 흔들림
    # - 일반 교체형 전구 문제
    # - 수도꼭지 에어레이터 표면 막힘
    #
    # 원인이 불명확하면 모델이 needs_more_info를
    # 반환하도록 프롬프트에서 제한합니다.

    return report


def apply_hazard_rules(
    report: dict[str, Any],
) -> dict[str, Any]:
    hazards = report["hazards"]

    if not hazards:
        return report

    report["safety_uncertain"] = True

    if report["risk_level"] != "high":
        report["risk_level"] = "high"

    if report["recommended_action"] not in {
        "emergency",
        "expert_required",
    }:
        report["recommended_action"] = "expert_required"

    report["guide_key"] = None

    return report


def apply_guide_rules(
    report: dict[str, Any],
) -> dict[str, Any]:
    guide_key = report["guide_key"]

    if guide_key is None:
        return report

    # 현재 검수 가이드는 두 종류뿐
    if guide_key not in ALLOWED_GUIDE_KEYS:
        report["guide_key"] = None
        return report

    # 가이드는 저위험 셀프수리일 때만 허용
    if (
        report["recommended_action"] != "self_repair"
        or report["risk_level"] != "low"
        or report["safety_uncertain"]
    ):
        report["guide_key"] = None

    return report


DIAGNOSIS_ASSESSMENTS = {
    "self_repair": ("self_repair", "low", False, "repair_possible"),
    "self_replace": ("self_repair", "low", False, "replacement_possible"),
    "complex": ("complex", "medium", False, "unknown"),
    "expert_required": ("expert_required", "medium", False, "unknown"),
    "safety_uncertain": ("expert_required", "unknown", True, "unknown"),
    "clarify_diagnosis": ("needs_more_info", "low", False, "unknown"),
    "clarify_safety": ("needs_more_info", "unknown", True, "unknown"),
    "emergency": ("emergency", "high", True, "unknown"),
}


MANUAL_ACTIONS = {"self_repair", "complex", "expert_required"}


ELECTRICAL_SAFETY_QUERY = re.compile(r"스파크|불꽃|연기|과열|탄냄새|타는냄새|반복차단")
REPEATED_MODEL_WORD = re.compile(r"\b([가-힣A-Za-z]{2,})(?:\s+\1){4,}\b", re.IGNORECASE)


def _safe_clarification(raw: dict | None, *, safety_question: bool) -> dict | None:
    card = normalize_clarification(raw)
    if card is None:
        return None
    question = card["question"]
    prohibited_action = MANIPULATION if safety_question else INVASIVE_CHECK
    if question.count("?") > 1 or prohibited_action.search(question):
        return None
    if any(contains_unsafe_work(text) for text in [question, *(option["label"] for option in card["options"])]):
        return None
    return card


def _lighting_decision(
    description: str, answer: dict | None, selection: SelectedOption | None,
) -> tuple[LightingFacts | None, RepairResult | None, dict | None]:
    # Only a signed, server-issued lighting question can attest to replacement conditions.
    primary = description.split("사용자 설명:", 1)[-1]
    turns = [primary]
    if answer:
        turns.append(answer["label"])
        if selection is None:
            selection = SelectedOption(answer.get("question", ""), answer.get("value", ""), answer["label"])
    facts = lighting_facts(turns, selection, continuing=bool(answer))
    if not facts:
        return None, None, None
    summary = "조명 증상에 대한 점검 요청" if contains_unsafe_work(primary) else primary
    result = lighting_assessment(facts, summary, turns)
    card = result.clarification
    if not card:
        return facts, result, None
    if facts.scope is None and facts.fixture is None:
        return facts, result, LIGHT_FAILURE_SCOPE_CARD
    # The Market contract permits at most four options. Keep the uncertainty exit.
    choices = [item.model_dump(exclude={"id"}) for item in card.options if item.value != "other_light"]
    return facts, result, normalize_clarification({"question": card.question, "options": choices})


def process_diagnosis(
    raw_text: str,
    description: str,
    has_image: bool,
    *,
    final_answer: bool = False,
    selection: SelectedOption | None = None,
    clarification_answer: dict[str, str] | None = None,
) -> dict[str, Any]:
    raw = parse_json(raw_text)
    hazards = normalize_hazards(raw.get("hazards"))
    emergency = raw.get("assessment") == "emergency" or raw.get("recommended_action") == "emergency"

    try:
        output = DiagnosisOutput.model_validate(raw)
    except ValidationError:
        output = None

    grounded_safety_evidence = False
    unsafe_basis = False
    if output is None:
        assessment = "safety_uncertain"
        safety_basis = "AI의 안전 판단 응답을 검증하지 못했습니다."
        seed = {"limitations": [safety_basis]}
        allowed_scope = []
        preconditions = []
    else:
        assessment = output.assessment
        safety_basis = output.safety_basis
        seed = output.model_dump(exclude={"decision", "assessment", "safety_basis", "safety_evidence", "allowed_scope", "preconditions"})
        allowed_scope = [permission.model_dump() for permission in output.allowed_scope]
        preconditions = output.preconditions
        for field in ("observations", "possible_causes", "limitations"):
            seed[field] = [text for text in seed[field] if not contains_unsafe_work(text) and not REPEATED_MODEL_WORD.search(text)]
        for field in ("issue_area", "problem_summary", "reason"):
            if contains_unsafe_work(seed[field]):
                seed.pop(field)
        unsafe_basis = contains_unsafe_work(safety_basis)
        if unsafe_basis:
            safety_basis = "안전하게 작업할 수 있는 조건을 확인하지 못했습니다."

        sources = [description.split("사용자 설명:", 1)[-1], (clarification_answer or {}).get("label", "")]
        if has_image:
            sources.extend(seed["observations"])
        sources = [compact(source) for source in sources]
        for quote in output.safety_evidence:
            excerpt = compact(quote.strip('\"\'“”‘’'))
            if len(excerpt) >= 4 and any(excerpt in source for source in sources):
                grounded_safety_evidence = True
                break

    unsafe_scope = any(HAZARDOUS_TARGET.search(item["target"]) for item in allowed_scope) or any(
        INVASIVE_CHECK.search(condition) or contains_unsafe_work(condition) for condition in preconditions
    )
    clarification = None
    lighting = None
    lighting_result = None
    scope_missing = False
    lighting_flow = False
    answer = clarification_answer or {}
    prior = selection.prior_values if selection and selection.flow == "repair" else ()
    information = output.information if output else None
    purpose = output.purpose if output else None
    declared_risk = output.risk_level if output else None
    requesting_method = purpose in {"replace", "install", "clean", "maintain", "use"}
    facts = Observations("\n".join([description, *prior[1::2], answer.get("label", ""),
                                    *(seed.get("observations", []) if has_image else [])]),
                         (*prior[::2], answer["question"]) if answer.get("question") else ())
    conflicting_target = any(not facts.compatible(item["target"]) for item in allowed_scope)
    unnamed_target = information is not None and any(not facts.names_target(item["target"]) for item in allowed_scope)
    unsupported_condition = any(not facts.supports_parts(condition) for condition in preconditions)
    unconfirmed = conflicting_target or unnamed_target or unsupported_condition
    gap = ("target_conflict" if conflicting_target else "condition_unsupported" if unsupported_condition
           else "target_unmatched" if unnamed_target else None)
    if output and not (emergency or hazards):
        if re.fullmatch(r"[a-z][a-z0-9_]+", output.issue_area):
            target = TARGET_BY_ID.get(output.issue_area)
            seed["issue_area"] = target.name if target else (allowed_scope[0]["target"] if allowed_scope else "문의하신 설비")
        for field in ("possible_causes", "limitations"):
            seed[field] = [item for item in seed[field] if facts.supports_inspection(item)]
        for field in ("issue_area", "problem_summary", "reason"):
            if not facts.supports_inspection(seed.get(field, "")):
                seed.pop(field, None)
    has_replacement_scope = any(item["operation"] == "replace" for item in allowed_scope)
    incomplete_scope = assessment in {"self_repair", "self_replace"} and (
        not allowed_scope or not preconditions or (not seed.get("possible_causes") and not requesting_method)
        or any(re.fullmatch(r"[a-z0-9]+(?:_[a-z0-9]+)+", item["target"]) for item in allowed_scope)
        or (assessment == "self_replace" and not has_replacement_scope)
    )
    unresolved = (
        not has_image
        and facts.unresolved_observation() is not None
        and bool(
            answer
            or purpose == "diagnose"
            or assessment in {
                "expert_required",
                "complex",
                "self_repair",
                "self_replace",
            }
        )
    )

    proposed_diy = assessment in {
        "self_repair",
        "self_replace",
    }
    work = assess_work(facts.text, allowed_scope, risk=declared_risk, information=information,
                       hazards=bool(hazards or emergency), decision=output.decision if output else None,
                       unknown=answer.get("value") == "unknown" and not has_image, request=description)
    if (proposed_diy and work.route == "candidate" and output and output.decision
            and output.decision.access == "conditional"):
        preconditions = [SURFACE_CONDITION, SURFACE_STOP, *preconditions]
    if proposed_diy and work.code in {"unsafe_environment", "unsafe_boundary"} and not lighting_subject(description):
        unsafe_scope = True
    # A verbatim symptom in safety_evidence can still leave the affected area unknown.
    # Only allow an observation question here, never use this exception to approve work.
    scope_only = (grounded_safety_evidence and not has_image and not answer
                  and light_failure(description) and observed_safety(description) is None)
    if (output and not final_answer and not (hazards or emergency or declared_risk == "high")
            and (not grounded_safety_evidence or scope_only)):
        card = _safe_clarification(seed.get("clarification"), safety_question=assessment in {"clarify_safety", "safety_uncertain"})
        if (card and not (grounded_safety_evidence or lighting_subject(description)) and
                unrelated_observation(description, card, safety=assessment in {"clarify_safety", "safety_uncertain"},
                                      facts=facts.text)):
            card = None
        if (card and output.decision and assessment not in {"clarify_safety", "safety_uncertain"}
                and not output.decision.question_check.useful):
            card = None
        if card:
            choices = [item for item in card["options"] if facts.accepts_option(item["label"])]
            card = normalize_clarification({**card, "options": choices}) if facts.accepts_question(card["question"]) else None
        if answer.get("value") != "unknown" and len(prior) < 4:
            clarification = card
            if assessment not in {"clarify_safety", "safety_uncertain"} and not grounded_safety_evidence:
                needs_detail = assessment in {"complex", "expert_required"}
                missing = unconfirmed or incomplete_scope or assessment == "clarify_diagnosis" or information == "missing"
                sparse = (
                    not answer
                    and not has_image
                    and insufficient(description)
                    and not (proposed_diy and declared_risk == "low" and information == "sufficient"
                             and output.decision and work.route == "candidate" and not missing
                             and not facts.contact and not facts.drainage and not facts.panel_alignment)
                    and (
                        information is None
                        or purpose == "diagnose"
                    )
                )

                if (
                    missing
                    or unresolved
                    or (needs_detail and information is None)
                    or sparse
                ):
                    fallback = facts.next_card(general=missing or sparse)
                    if not card or (information is None and (
                        (unresolved and facts.damaged_attachment)
                        or (not answer and (facts.contact or facts.drainage) and (unconfirmed or sparse))
                    )):
                        clarification = fallback or card
                elif proposed_diy and information == "sufficient" and declared_risk == "low":
                    clarification = None
        if lighting_subject(description) and not (card and (assessment == "clarify_safety"
                or ELECTRICAL_SAFETY_QUERY.search(compact(card["question"])))):
            lighting, lighting_result, next_card = _lighting_decision(description, clarification_answer, selection)
            if lighting and lighting_result:
                lighting_flow = True
                clarification = next_card
                if (
                    answer.get("value") == "unknown"
                    or len(prior) >= 4
                    or (
                        next_card
                        and any(
                            repeated_question(
                                next_card["question"], old
                            )
                            for old in facts.questions
                        )
                    )
                ):
                    clarification = None
                seed["possible_causes"] = [cause.name + " — " + cause.reason for cause in lighting_result.possible_causes]
                seed["problem_summary"] = lighting_result.problem_summary
                seed["issue_area"] = lighting_result.issue_area
    if emergency:
        assessment = "emergency"
        reason = seed.get("reason", "") if output is not None else ""
        if not re.search(r"대피|119|긴급\s*(?:대응|신고|연락)|안전한\s*곳", reason) or any(
            pattern.search(reason) for pattern in REPAIR_ACTIONS.values()
        ):
            seed["reason"] = "즉시 안전한 곳으로 이동하고 긴급 대응을 요청해 주세요."
    elif hazards:
        assessment = "safety_uncertain"
        seed["reason"] = "확인된 위험 징후가 있어 직접 작업을 중단하고 전문가에게 점검을 요청해 주세요."
    elif declared_risk == "high":
        assessment = "safety_uncertain"
        seed["reason"] = "위험도가 높아 직접 작업하지 마세요. " + safety_basis
    elif blocked_answer((*prior[1::2], answer.get("label", ""))) and not lighting:
        assessment = "safety_uncertain"
        clarification = None
        seed["reason"] = "알려주신 작업 조건에서는 직접 수리를 진행하기 어렵습니다. 전문가에게 점검을 요청해 주세요."
    elif lighting and lighting.warning:
        assessment = "safety_uncertain"
        hazards = ["electrical"]
        seed["reason"] = "위험 징후가 있어 조명 사용을 중단하고 전기 안전 점검을 요청하세요."
    elif (assessment == "clarify_diagnosis" and clarification and (unsafe_scope or unsafe_basis)
          and not (lighting or grounded_safety_evidence or has_image or output.safety_evidence)
          and observed_safety(facts.text) is None):
        # Discard a model-proposed task. Only the already screened observation card can leave this branch.
        seed["reason"] = "직접 작업하지 말고 이미 보신 상태만 알려 주세요."
        seed["guide_key"] = None
        safety_basis = seed["reason"]
        information = "missing"
    elif (unsafe_scope or unsafe_basis) and not (lighting and clarification):
        assessment = "safety_uncertain"
        seed["reason"] = "제안된 작업 범위의 안전을 확인하지 못했습니다. 전문가 점검을 권장합니다."
    elif scope_only and lighting and clarification == LIGHT_FAILURE_SCOPE_CARD:
        assessment = "clarify_safety"
        seed["reason"] = "새로 조작하지 말고 이미 관찰한 범위만 알려 주세요."
    elif grounded_safety_evidence and assessment != "clarify_safety":
        assessment = "safety_uncertain"
        seed["reason"] = "안전하게 작업할 수 있는 조건을 확인하지 못했습니다. 전문가 점검을 권장합니다."
    elif clarification is not None:
        if unconfirmed:
            seed["reason"] = "작업할 부위와 원인을 구분하려면 이미 보신 상태를 한 가지 더 확인해야 합니다."
        if assessment == "safety_uncertain":
            assessment = "clarify_safety"
            seed["reason"] = "안내 가능한 작업 범위를 정하려면 현재 보이는 상태를 한 가지 확인해야 합니다."
        elif assessment not in {"clarify_safety", "clarify_diagnosis"}:
            assessment = "clarify_diagnosis"
            seed["reason"] = "상태에 맞는 점검과 수리 방법을 안내하려면 한 가지 확인이 필요합니다."
        if clarification == LIGHT_FAILURE_SCOPE_CARD:
            seed["reason"] = "해당 전등에만 문제가 있는지 확인하면 점검 범위를 좁힐 수 있습니다."
    elif facts.replacement_blocked:
        assessment = "expert_required"
        seed["reason"] = ("고정 자리도 손상돼 새 부품만 끼워도 단단히 고정되지 않을 수 있습니다. "
                          "전문가가 고정면의 손상 범위와 보수 필요성을 먼저 확인해야 합니다."
                          if facts.mount_damaged else "전문가 교체가 필요한 제품입니다. 고정 상태와 호환 부품을 점검받으세요.")
    elif proposed_diy and facts.damaged_attachment and any(
        item["operation"] in {"adjust", "restore"}
        for item in allowed_scope
    ):
        assessment = "expert_required"
        seed["reason"] = (
            "현재 설명으로는 작업 범위를 정하기 어렵습니다. 손상된 부품을 다시 고정하지 마세요. "
            "고정 자리의 상태와 부품 단독 교체 가능 여부를 확인해야 합니다."
        )

    elif (
        information == "missing"
        or (unresolved and proposed_diy)
    ) and not lighting:
        assessment = "expert_required"
        seed["reason"] = (
            "알려주신 내용으로는 작업 범위를 정하기 어렵습니다. "
            "직접 작업은 보류해 주세요."
        )

    elif (
        lighting
        and lighting.can_replace
        and declared_risk in {None, "low"}
        and information != "missing"
        and assessment not in {
            "safety_uncertain",
            "clarify_safety",
            "expert_required",
        }
    ):
        assessment = "self_replace"
        allowed_scope = [{"target": "교체형 전구", "operation": "replace"}]
        seed["reason"] = "확인된 조건에서 제조사가 허용한 외부 광원만 교체할 수 있습니다."
    elif lighting and lighting_result:
        assessment = "safety_uncertain"
        seed["reason"] = (lighting_result.professional_checks or ["조명의 종류와 전원 차단 조건을 확인하지 못했습니다."])[0]
        seed["professional_checks"] = [seed["reason"]]
        seed["service_search"] = diagnosis_service_terms(description, clarification_answer, [])
    elif assessment in {"safety_uncertain", "clarify_safety"}:
        assessment = "safety_uncertain"
        seed["reason"] = "안전하게 작업할 수 있는 조건을 확인하지 못했습니다. 전문가 점검을 권장합니다."
    elif assessment == "clarify_diagnosis":
        assessment = "expert_required"
        seed["reason"] = "현재 정보로는 정확한 수리 방법을 정하기 어려워 외부 상태 확인과 전문가 점검을 권장합니다."
    elif unconfirmed and assessment in {"self_repair", "self_replace"}:
        scope_missing = declared_risk == "low"
        assessment = "expert_required"
        seed["reason"] = ("말씀하신 부위와 수리할 부위가 같은 곳인지 확인되지 않았습니다. "
                          "증상이 보인 위치와 주변 상태를 알려 주세요." if gap == "target_unmatched" else
                          "말씀하신 상태에서 제안된 작업을 할 수 있는지 확인되지 않았습니다. "
                          "전문가에게 해당 부위의 상태와 작업 범위를 확인해 주세요.")
    elif assessment in {"self_repair", "self_replace"}:
        if declared_risk in {"medium", "unknown"}:
            assessment = "safety_uncertain"
            seed["reason"] = "안전한 작업 범위를 확인하지 못했습니다. 전문가 점검을 요청해 주세요."
        elif not has_image and (clarification_answer or {}).get("value") == "unknown":
            assessment = "expert_required"
            seed["reason"] = "추가 확인에서 작업 조건을 확정하기 어려워 전문가 점검을 권장합니다."
        elif incomplete_scope or work.route != "candidate":
            scope_missing = True
            information = "missing"
            assessment = "expert_required"
            seed["problem_summary"] = "알려주신 내용만으로는 작업할 부위나 필요한 조치를 정하기 어렵습니다."
            seed["reason"] = ("직접 작업할 대상이나 방법이 확인되지 않았습니다." if not allowed_scope
                              else "작업 전 확인할 조건이 명확하지 않습니다." if not preconditions
                              else "관찰한 상태와 제안된 조치의 관련성을 확인하기 어렵습니다.")
            if advice := facts.expert_context():
                seed["reason"] = advice[0]
            else:
                seed["reason"] += " 점검을 통해 작업 범위를 먼저 확인해 주세요."
        elif has_replacement_scope:
            assessment = "self_replace"

    action, risk, uncertain, repairability = DIAGNOSIS_ASSESSMENTS[assessment]
    if declared_risk == "high":
        risk = "high"
    elif declared_risk and not uncertain and action in {"complex", "expert_required"}:
        risk = declared_risk
    if action in {"expert_required", "complex"} and not uncertain and (advice := facts.expert_context()):
        seed.setdefault("reason", advice[0])
    if clarification and action == "needs_more_info":
        risk = "unknown"
    if lighting_result and action == "expert_required":
        if not hazards and declared_risk != "high":
            risk = lighting_result.risk_level
            if lighting_result.professional_checks and lighting_result.difficulty != "unknown":
                reason, _, check = lighting_result.professional_checks[0].partition(". ")
                if check:
                    seed["reason"] = reason + "."
                    seed["professional_checks"] = [check, *lighting_result.professional_checks[1:]]
        seed.setdefault("service_search", diagnosis_service_terms(description, clarification_answer, hazards))
        seed.setdefault("professional_checks", ["전기 전문가가 광원 교체 가능 여부와 공급 경로의 손상 범위를 확인합니다."])
    if action != "self_repair":
        allowed_scope = []
        preconditions = []
    elif not seed.get("reason"):
        work = "교체" if assessment == "self_replace" else "수리"
        seed["reason"] = f"작업 전 조건이 모두 맞으면 {allowed_scope[0]['target']} {work}를 직접 진행할 수 있습니다."
    if output and purpose and not (lighting or hazards or emergency):
        original = description.split("사용자 설명:", 1)[-1].split("\n이전 선택:", 1)[0].strip()
        if (original and len(original) <= 220 and public_text(original, passive=True)
                and not contains_unsafe_work(original) and not requires_action(original)):
            selected = [label for label in (*prior[1::2], answer.get("label", ""))
                        if label and len(label) <= 100 and public_text(label, passive=True)
                        and not contains_unsafe_work(label) and not requires_action(label)]
            labels = " · ".join(dict.fromkeys(selected))
            seed["problem_summary"] = original + (f" (답변 — {labels})" if labels else "")
        if requesting_method and not has_image and not answer and not reports_symptom(facts.text):
            seed["possible_causes"] = []
    report = normalize_report({
        **seed,
        "hazards": hazards,
        "recommended_action": action,
        "risk_level": risk,
        "safety_uncertain": uncertain,
        "repairability": repairability,
        "clarification": clarification if action == "needs_more_info" else None,
    })
    report = apply_no_image_rules(report, has_image)
    report = apply_hazard_rules(report)
    report = apply_guide_rules(report)
    report = apply_user_facing_text_rules(report)
    if clarification or (not uncertain and not facts.replacement_blocked and action == "expert_required"
                         and (unconfirmed or unresolved or proposed_diy)):
        information = "missing"
    return {
        "model_assessment": output.assessment if output is not None else "invalid",
        "assessment": assessment,
        "information": information,
        "purpose": purpose,
        "difficulty": ("unknown" if action == "needs_more_info" or information == "missing"
                       else "unknown" if hazards or risk == "high" or action == "emergency"
                       else lighting_result.difficulty if lighting_result and action == "expert_required"
                       else "unknown" if uncertain or (facts.panel_alignment and action in {"complex", "expert_required"}
                                                       and output and output.difficulty == "easy")
                       else output.difficulty if output else None),
        "decision": output.decision if output else None,
        "previous_clarifications": [{"question": q, "label": label}
                                    for q, label in zip(prior[::2], prior[1::2])],
        "safety_basis": safety_basis,
        "allowed_scope": allowed_scope,
        "preconditions": preconditions,
        "scope_missing": scope_missing,
        "scope_gap": gap,
        "review_name": bool(scope_missing and gap == "target_unmatched" and not (incomplete_scope or unresolved)
                            and output and output.information == "sufficient" and len(output.allowed_scope) == 1
                            and output.assessment == "self_repair" and output.allowed_scope[0].operation != "replace"
                            and not any(compact(alias) in compact(facts.text)
                                        for alias in target_identity(output.allowed_scope[0].target).names)
                            and not (output.safety_evidence or unsafe_scope or unsafe_basis or lighting or has_image)
                            and not (hazards or emergency or grounded_safety_evidence or final_answer)),
        "scope_retry": bool(scope_missing and incomplete_scope and not (unconfirmed or unresolved)
                            and output and output.information == "sufficient" and declared_risk == "low"
                            and not (lighting or output.safety_evidence or unsafe_scope or unsafe_basis)),
        "unsafe_proposal": bool(unsafe_scope or unsafe_basis),
        "lighting_flow": lighting_flow,
        "reviewed_only": bool(lighting and action == "self_repair"),
        "manual_required": action in MANUAL_ACTIONS and not (lighting and action == "expert_required"),
        "report": report,
    }


def _search_terms(value: Any) -> list[str]:
    terms = [value] if isinstance(value, str) else value
    return [term for term in normalize_search_terms(terms, max_items=32) if len(term) >= 2]


def _service_suggestions(
    raw: Any, scope: list[dict], hazards: list[str], description: str, answer: dict | None, facts: Observations,
) -> list[str]:
    targets = approved_targets(scope)
    trades = [target.trade for target in targets.values() if target.trade]
    known = diagnosis_service_terms(description, answer, hazards)
    preferred = known if hazards else trades or known
    if preferred or hazards:
        return filter_service_search(_search_terms(preferred))[:4]
    return [term for term in filter_service_search(_search_terms(raw)) if facts.compatible(term)][:4]


def _purchase_suggestions(
    raw: Any, report: dict, analysis_id: UUID | None,
) -> list[dict[str, Any]]:
    """Use only validated items. A failed lookup cannot authorize a new item or invalidate work."""
    direct = report["recommended_action"] == "self_repair"
    allowed = report["parts"] + report["tools"] if direct else report["likely_parts"]
    stores: dict[str, list[str]] = {}
    unmatched = invalid_stores = mapped = supplemented = 0
    entries = [raw] if isinstance(raw, dict) else raw if isinstance(raw, list) else []
    for entry in entries[:32]:
        name = entry.get("item") if isinstance(entry, dict) else None
        item = purchase_item(name, allowed) if isinstance(name, str) and 0 < len(name.strip()) <= 80 else None
        if item is None:
            unmatched += 1
            continue
        mapped += item != name
        original = entry.get("store_types")
        terms = [term for term in _search_terms(original) if valid_store_type(term)]
        invalid_stores += (len(original) if isinstance(original, list) else 1) - len(terms)
        if terms:
            stores.setdefault(item, []).extend(terms)
    if direct:
        for item in allowed:
            known = [term for term in _search_terms(list(verified_item_store_types(item))) if valid_store_type(term)]
            if known and set(known).isdisjoint(stores.get(item, ())):
                # A generic but unrelated retail trade can pass the text filter.
                stores[item] = known
                supplemented += 1
            # Fill unused slots from the same retail taxonomy as Web. Never guess for unknown items.
            if known and set(stores.get(item, ())).issubset(known):
                labels = [RETAIL_TRADES[key].label for key in retail_trades(item)]
                extra = [term for term in _search_terms(labels) if valid_store_type(term)]
                stores[item] = list(dict.fromkeys([*stores.get(item, ()), *extra]))[:4]
    # Give actual parts priority over optional tools when the API's six slots fill up.
    suggestions = normalize_purchase_search([
        {"item": item, "store_types": stores[item]} for item in allowed if item in stores
    ])
    if raw != suggestions:
        logger.info("A/S purchase_metadata analysis_id=%s unmapped=%d mapped=%d filtered_stores=%d catalog=%d kept=%d",
                    analysis_id, unmatched, mapped, invalid_stores, supplemented, len(suggestions))
    return suggestions


def complete_diagnosis_report(
    diagnosis: dict[str, Any],
    raw_manual_text: str | None,
    description: str,
    has_image: bool,
    *,
    clarification_answer: dict[str, str] | None = None,
    steps: list[ValidatedStep] | None = None,
    reconcile_field: str | None = None,
    analysis_id: UUID | None = None,
) -> dict[str, Any]:
    """검증된 안내만 기존 report에 합친다. 실패하면 호출자가 한 번 재생성할 수 있다."""
    report = normalize_report(diagnosis["report"])
    action = report["recommended_action"]
    if action not in MANUAL_ACTIONS:
        return report
    if action == "self_repair" and (
        report["risk_level"] != "low" or report["safety_uncertain"] or report["hazards"]
        or report["repairability"] not in {"repair_possible", "replacement_possible"}
    ):
        raise ManualValidationError("1차 진단에서 안전한 직접 수리 범위를 확인해야 합니다.", code="unsafe_self_repair_scope")

    kind = get_manual_kind(report)
    evidence = "\n".join([description, (clarification_answer or {}).get("label", ""), *report["observations"]])
    facts = Observations(evidence)
    purchases = None
    try:
        payload = _MANUAL_JSON.validate_json(raw_manual_text or "")
        if isinstance(payload, dict) and payload.get("status") == "ok":
            # Only detach auxiliary fields permitted by this schema. Restricted experts
            # still reject any purchase field, and unknown fields remain forbidden.
            if "purchase_search" in MANUAL_MODELS[kind].model_fields:
                purchases = payload.get("purchase_search", [])
                payload["purchase_search"] = []
            raw_service = payload.get("service_search")
            service = _service_suggestions(
                raw_service, diagnosis["allowed_scope"], report["hazards"], description, clarification_answer, facts,
            )
            if not report["hazards"] and not report["safety_uncertain"] and report["risk_level"] != "high":
                service = filter_service_search(service_choices(diagnosis.get("decision"), description, service))
            payload["service_search"] = service
            if raw_service != service:
                logger.info("A/S service_metadata analysis_id=%s kept=%d", analysis_id, len(service))
        manual = MANUAL_ADAPTERS[kind].validate_python(payload)
    except ValidationError as error:
        issue = error.errors(include_input=False, include_context=False, include_url=False)[0]
        schema_issue = issue["type"]
        known_fields = MANUAL_MODELS[kind].model_fields
        field = next((name for name in issue["loc"] if name in known_fields), None)
        raise ManualValidationError(
            "판정에 해당하는 JSON의 필수 필드와 배열의 최소 개수 및 문자열 길이를 지키세요.",
            code="manual_json_invalid" if schema_issue == "json_invalid" else "manual_schema_invalid",
            field=field, schema_issue=schema_issue,
        ) from error
    if isinstance(manual, ManualUnavailable):
        message = "허용 범위에서 근거 있는 안내를 작성할 수 있는지 다시 판단하세요."
        if action == "self_repair":
            raise RepairMethodError(message, [], code="manual_unavailable")
        raise ManualValidationError(message, code="manual_unavailable")
    if isinstance(manual, SelfRepairManual):
        tools = [tool for tool in manual.tools if compact(tool) not in BARE_HANDS]
        if kind == "self_replace" and facts.part_replacement_confirmed and len(diagnosis["allowed_scope"]) == 1:
            target = diagnosis["allowed_scope"][0]["target"]
            for step in manual.repair_steps:
                if step.phase == "repair":
                    detail = facts.replacement_detail(step.detail, target)
                    if len(detail) >= 24:
                        step.detail = detail
        manual = manual.model_copy(update={"tools": tools})
        fields = manual.model_dump(exclude={"status"})
    else:
        fields = validate_professional_advice(manual)

    manual_limits = fields.pop("limitations")
    instructions = list(manual_limits)
    for field, items in fields.items():
        if field not in {"repair_steps", "purchase_search", "service_search"}:
            instructions.extend(items)
    if isinstance(manual, SelfRepairManual):
        instructions += [f"{step.title}. {step.detail}" for step in manual.repair_steps]
    if any(contains_unsafe_work(item) for item in instructions):
        raise ManualValidationError("사용자에게 위험 설비의 조작·분해·수리 방법을 제공하지 마세요.", code="unsafe_procedure")
    contextual_fields = ("professional_checks", "likely_parts", "repair_overview", "parts")
    if not report["hazards"] and (
        any(not facts.compatible(item) for field in contextual_fields for item in fields.get(field, []))
        or any(not facts.supports_inspection(item) for item in fields.get("safe_checks", []))
        or isinstance(manual, SelfRepairManual) and (
            not facts.supports_parts("\n".join(instructions))
            or any(not facts.supports_parts(step.detail) for step in manual.repair_steps)
        )
    ):
        raise ManualValidationError("확인되지 않은 부품이나 다른 증상을 전제로 안내하지 마세요.", code="unconfirmed_detail")
    validate_specifications("\n".join(instructions), evidence)

    if isinstance(manual, SelfRepairManual):
        if reconcile_field in {"tools", "parts"}:
            # Only reconcile a targeted retry, never hide a safety or categorization error.
            listed = fields[reconcile_field]
            matched = supply_matches(reconcile_field, listed, fields["repair_steps"])
            if (matched and matched != listed
                    and not any(HAZARDOUS_TARGET.search(x) for x in [*manual.tools, *manual.parts])
                    and not {compact(x) for x in manual.tools}.intersection(compact(x) for x in manual.parts)):
                fields[reconcile_field] = matched
                manual = manual.model_copy(update={reconcile_field: matched})
                logger.info("A/S supply_reconciled analysis_id=%s field=%s kept=%d removed=%d",
                            analysis_id, reconcile_field, len(matched), len(listed) - len(matched))
        if surface_violation(diagnosis.get("decision"), manual.repair_steps,
                             notes=[*diagnosis["preconditions"], *manual.stop_conditions]):
            raise ManualValidationError("겉면 작업에 분해를 포함할 수 없습니다.", code="scope_disassembly")
        validate_self_repair(manual, diagnosis["allowed_scope"], replacement=kind == "self_replace")
        conditions = " / ".join(diagnosis["preconditions"])
        fields["repair_steps"] = [
            f"작업 가능 조건 확인: {conditions} 조건을 확인할 수 없으면 작업을 시작하지 마세요.",
            *(f"{step.title}: {step.detail}" for step in manual.repair_steps),
        ]

    result = normalize_report({
        **report,
        **fields,
        "limitations": [*report["limitations"], *manual_limits],
    })
    for field, items in fields.items():
        if field in {"safe_checks", "professional_tools", "purchase_search", "service_search"}:
            continue
        if len(result[field]) != len(items):
            raise ManualValidationError("필수 목록의 빈 문구와 중복을 없애고 각 단계를 구분하세요.",
                                        code="manual_list_invalid", field=field)
    if "purchase_search" in fields:
        result["purchase_search"] = _purchase_suggestions(purchases, result, analysis_id)

    result = apply_no_image_rules(result, has_image)
    if steps is not None and isinstance(manual, SelfRepairManual):
        targets = approved_targets(diagnosis["allowed_scope"])
        steps.append(ValidatedStep(phase="prepare", title="작업 가능 조건 확인", detail=conditions))
        for step in manual.repair_steps:
            target = target_reference(step.target, targets)
            steps.append(ValidatedStep(phase=step.phase, target_id=target.id if target else None,
                                       title=step.title, detail=step.detail))
    return apply_user_facing_text_rules(result)


def build_repair_referral_report(
    diagnosis: dict[str, Any], service_search: list[str], *, missing: bool = False,
) -> dict[str, Any]:
    """Preserve the diagnosis and use observation-only guidance after manual failure."""
    report = diagnosis["report"]
    restricted = bool(report["hazards"] or report["safety_uncertain"] or report["risk_level"] in {"high", "unknown"})
    reason = report["reason"]
    if missing and not restricted:
        reason = ("현재 설명으로는 작업 범위를 정하기 어렵습니다. 직접 작업은 보류하고, "
                  "이미 보신 상태와 제품의 연결·고정 방식을 추가로 알려 주세요.")
    elif not restricted and report["recommended_action"] == "self_repair":
        # The Market contract requires a non-DIY action whenever no procedure is available.
        reason = ("상세 안내를 검증하지 못했습니다. 작업 난이도와 자가 수리 가능 여부는 아직 판단하기 어렵습니다. "
                  "직접 작업은 보류하고 전문가에게 확인해 주세요.")
    result = normalize_report({
        **report,
        "recommended_action": "expert_required",
        "repairability": "unknown",
        "guide_key": None,
        "reason": reason,
        "limitations": [*report["limitations"], "상세 작업은 현장 확인이 필요합니다."],
        "safe_checks": [] if restricted else [PASSIVE_OBSERVATION_CHECK],
        "professional_checks": report["professional_checks"] or [
            f"{report['issue_area']} 관련 증상이 나타난 위치와 손상 범위를 확인합니다.",
            "보수와 교체 중 적합한 방법을 정하고 조치 후 같은 증상이 남아 있는지 확인합니다.",
        ],
        "service_search": filter_service_search(normalize_search_terms(service_search)),
        "repair_steps": [], "stop_conditions": [], "repair_overview": [], "purchase_search": [],
        "tools": [], "parts": [], "likely_parts": [], "professional_tools": [],
    })
    return apply_user_facing_text_rules(result)
