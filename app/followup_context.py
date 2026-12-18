import re
from dataclasses import dataclass
from typing import Literal

from app.as_analysis.rules import light_failure, lighting_subject, observed_electrical_danger, observed_lighting_warning
from app.as_analysis.targets import TARGETS, mentions_target
from app.calculation_math import revise_material_allowance
from app.chat_intent import analyze_question
from app.errors import ApiError
from app.product_catalog import ProductCriteria, direct_criteria, is_product_refinement, wants_purchase
from app.repair_safety import detect_hazards
from app.schemas import ChatMessage
from app.search_query import normalize_query
from app.weather_regions import named_weather_region

FollowupAction = Literal[
    "photos", "details", "tools", "purchase", "alternative", "product_filter", "weather_day", "allowance", "reference", "safety_update",
]
_REFERENCE_LEAD = re.compile(
    r"^(?:(?:그럼|그러면|그런데|이어서|계속|이것도?|이거(?:도|를)?|그거(?:도|를)?|아까\s*알려\s*준\s*(?:거|것|방법)|"
    r"방금\s*알려\s*준\s*(?:거|것|방법)|앞서\s*알려\s*준\s*(?:거|것|방법))\s*)+"
)
_NEEDED_ITEMS = re.compile(r"(?:필요한|쓸|교체할)\s*(?:부품|자재)(?:도|을|를|만)?\s*"
                           r"(?:찾아|검색해|추천해)\s*(?:줘|줘요|주세요|줄래(?:요)?)?")
_ACTIONS: tuple[tuple[FollowupAction, re.Pattern[str]], ...] = (
    ("photos", re.compile(r"(?:사진|이미지)(?:도|을|를|으로|이랑|와|과)?\s*(?:함께|같이)?\s*(?:보여|알려|설명해|찾아)\s*(?:줘|주세요|줘요|주실래요)?")),
    ("details", re.compile(r"(?:좀\s*)?더\s*(?:자세히|상세히)(?:\s*(?:알려|설명해)(?:\s*(?:줘|주세요|줘요))?)?")),
    ("tools", re.compile(r"(?:필요한|쓰는|사용할)?\s*(?:공구|준비물)(?:는|이|도)?\s*(?:뭐(?:야|예요)|무엇|(?:알려|찾아)\s*(?:줘|주세요))?")),
    ("purchase", re.compile(r"(?:필요한\s*(?:부품|공구|제품)(?:은|는|을|를)?\s*)?(?:어디(?:에서|서)?\s*(?:구매|구입|사)|구매처|살\s*수\s*있는\s*곳)(?:해|하지|나요|요|요\s*\?)?\s*(?:알려\s*줘|찾아\s*줘)?")),
    ("purchase", _NEEDED_ITEMS),
    ("alternative", re.compile(r"다른\s*(?:방법|절차)(?:은|는|도)?\s*(?:있어(?:요)?|알려\s*줘)?")),
    ("weather_day", re.compile(r"(?:오늘|내일|모레|글피)(?:은|는|도)?\s*(?:어때(?:요)?|알려\s*줘)?")),
    ("allowance", re.compile(r"(?:여유(?:분|율)?|손실률|로스)(?:을|를)?\s*\d{1,3}(?:\.\d{1,2})?\s*%\s*(?:포함해서|로|로\s*바꿔서)?\s*(?:다시\s*)?(?:계산해\s*(?:줘|주세요)|계산|바꿔\s*줘)?")),
)
_DAY = re.compile(r"오늘|내일|모레|글피")
_RECEIPT = re.compile(
    r"(?:위 조건을 모두 충족해요|정확히 모르겠어요|선택했어요|이거요|그거요|이전에 깜빡이거나 밝기가 달라졌어요|"
    r"다른 조명도 안 켜져요|최근에 전등을 교체했어요|안전한 접근이나 전원 차단을 확인할 수 없어요)[.?!]*"
)
_LIGHT_CHOICE = re.compile(r"(?:돌려\s*끼우는|일반)\s*(?:일반\s*)?교체형|사용자.{0,14}교체|일체형\s*LED")


@dataclass(frozen=True, slots=True)
class Followup:
    action: FollowupAction
    text: str | None = None
    target: str | None = None
    product: ProductCriteria | None = None
    lighting: bool = False


def reference_action(text: str) -> FollowupAction | None:
    plain = text.strip(" .?!,")
    text = _REFERENCE_LEAD.sub("", plain).strip()
    if not text and plain:
        return "reference"
    if is_product_refinement(text):
        return "product_filter"
    return next((action for action, pattern in _ACTIONS if pattern.fullmatch(text)), None)


def resolve_followup(question: str, history: list[str]) -> Followup | None:
    action = reference_action(question)
    if action is None and _REFERENCE_LEAD.match(question) and observed_lighting_warning("전등 " + question):
        action = "safety_update"
    if action is None:
        return None
    needs_repair_items = bool(_NEEDED_ITEMS.fullmatch(_REFERENCE_LEAD.sub("", question.strip(" .?!,"))))
    trail = []
    for turn in reversed(history[-12:]):
        text = normalize_query(turn)
        if reference_action(text):
            trail.append(text)
            continue
        interpretation = analyze_question([ChatMessage(role="user", content=text)])
        if action == "weather_day":
            if region := named_weather_region(text):
                return Followup(action, f"{_DAY.search(question)[0]} {region} 날씨 알려줘", region)
        elif action == "allowance":
            revised = revise_material_allowance(question, text)
            if revised:
                return Followup(action, revised, "자재 수량")
        else:
            if action in {"product_filter", "purchase", "photos"} and not interpretation.work and not needs_repair_items and wants_purchase(text):
                try:
                    _, terms = direct_criteria(text)
                except ApiError:
                    return Followup(action)
                if len(terms) == 1 and not detect_hazards(text):
                    product = terms[0]
                    for instruction in [*reversed(trail), question]:
                        if reference_action(instruction) == "product_filter":
                            product = product.refine(_REFERENCE_LEAD.sub("", instruction))
                    query = f"{product.kind.name} 사진 보여줘" if action == "photos" else None
                    return Followup(action, query, product.kind.name, product=product)
            if action in {"photos", "details", "tools", "purchase", "alternative", "safety_update"}:
                if lighting_subject(text) and (
                    light_failure(text) or interpretation.work or _LIGHT_CHOICE.search(text) or observed_electrical_danger(text)
                ):
                    report = f"전등 {question}" if action == "safety_update" else "전등이 안 켜져요"
                    return Followup(action, report, "조명", lighting=True)
                targets = [target for target in TARGETS if mentions_target(text, target)]
                if action != "safety_update" and len(targets) == 1 and interpretation.intent == "repair" and not detect_hazards(text):
                    target = targets[0]
                    return Followup(action, f"{target.name} 교체 방법", target.id)
        if not _RECEIPT.fullmatch(text):
            break
    return None if action == "safety_update" else Followup(action)
