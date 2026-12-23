import re
from dataclasses import dataclass
from typing import Literal

from app.as_analysis.clarification import active_repair_turns
from app.as_analysis.rules import LIGHT_OUTAGE, detect_domain, light_failure, lighting_subject, observed_electrical_danger
from app.product_catalog import wants_purchase
from app.repair_followup import ReviewedState, SelectedOption, issue_clarification
from app.repair_safety import public_text
from app.repair_schema import ChoiceDraft, ClarificationDraft, PossibleCause, RepairResult

Fixture = Literal["screw_bulb", "user_replaceable", "integrated_led", "other_light", "fixture_unknown"]
_SCOPES = (
    ("single_light_failure", "이전 변화나 교체 없이 해당 전등만 안 켜져요"),
    ("multiple_power_failure", "다른 조명도 함께 안 켜져요"),
    ("previous_flicker", "이전에 깜빡이거나 밝기가 달라졌어요"),
    ("recent_replacement", "전구를 바꾼 뒤에도 안 켜져요"),
    ("electrical_warning", "탄 냄새, 스파크, 과열, 누수 중 하나를 이미 확인했어요"),
    ("unknown", "정확히 모르겠어요"),
)
_FIXTURES: tuple[tuple[Fixture, str], ...] = (
    ("screw_bulb", "돌려 끼우는 일반 교체형 전구예요"),
    ("user_replaceable", "설명서에서 사용자 교체가 가능한 다른 방식의 광원이라고 확인했어요"),
    ("integrated_led", "천장에 고정된 일체형 LED 등기구예요"),
    ("other_light", "위 유형에 해당하지 않는 다른 종류의 조명이에요"),
    ("fixture_unknown", "조명 종류를 정확히 모르겠어요"),
)
_SAFETY = (
    ("bulb_conditions_confirmed", "위 조건을 모두 충족해요"),
    ("electrical_warning", "위험 징후나 파손, 노출된 배선이 있어요"),
    ("bulb_access_blocked", "안전한 접근이나 전원 차단을 확인할 수 없어요"),
    ("bulb_conditions_unknown", "제품 설명서나 안전 조건을 아직 확인하지 못했어요"),
)
LIGHTING_LABELS = frozenset(label for _, label in (*_SCOPES, *_FIXTURES, *_SAFETY))
_CONDITIONS_QUESTION = (
    "다음 조건을 이미 확인하셨나요? 제조사 설명서가 광원 교체를 허용하고, 탄 냄새·스파크·과열·물기·파손이나 노출된 배선이 없으며, "
    "안전하게 전원 차단을 확인한 상태에서 무리 없이 접근할 수 있어야 합니다."
)
_FIXTURE_MATCHES: tuple[tuple[Fixture, re.Pattern[str]], ...] = (
    ("integrated_led", re.compile(r"일체형|LED\s*(?:모듈|판)|전구가?\s*분리되지\s*않", re.I)),
    ("other_light", re.compile(r"형광등|기타\s*조명|다른\s*종류의?\s*조명")),
    ("screw_bulb", re.compile(r"(?:돌려|나사식|돌리는).{0,16}(?:끼우|전구)|(?:일반\s*)?교체형\s*전구|일반\s*전구")),
    ("user_replaceable", re.compile(r"(?:제조사|설명서|사용자).{0,24}교체.{0,14}(?:허용|가능|수\s*있)|사용자\s*교체형\s*광원")),
    ("fixture_unknown", re.compile(r"(?:등|조명|전구)\s*(?:종류|유형|모델).{0,14}(?:모르|미확인)")),
)
_ONE = re.compile(
    rf"(?:전등|등기구|조명|전구)\s*(?:한\s*개)?\s*만\s*(?:불이\s*)?(?:안|켜지지|{LIGHT_OUTAGE}|고장)"
    r"|한\s*(?:곳|개|등)만|(?:다른|나머지)\s*(?:방\s*)?(?:전등|조명|전구).{0,8}(?:정상|잘\s*켜)"
)
_MANY = re.compile(
    r"(?:다른|여러|모든)\s*(?:방\s*(?:의|에\s*있는)?\s*)?(?:전등|조명|방|곳).{0,12}"
    rf"(?:안\s*(?:켜|들어)|켜지지\s*않|작동하지\s*않|{LIGHT_OUTAGE}|정전)"
)
_REPLACED = re.compile(r"(?:전구|광원).{0,16}(?:교체|갈았|바꿨).{0,18}(?:안\s*켜|켜지지|같은\s*증상)|교체(?:했는데|\s*후에도)\s*(?:여전히\s*)?안\s*켜")
_FLICKER = re.compile(r"깜빡|점멸|밝기가?\s*달라|밝기\s*변화")
_BULB_REQUEST = re.compile(r"(?:전구|교체형\s*광원).{0,15}(?:교체|갈아|바꾸).{0,12}(?:방법|법|하려|어떻게|가능|해도)")
_UNSAFE_ACCESS = re.compile(
    r"(?:높|발판|사다리).{0,14}(?:위험|어렵|불안|닿지)|(?:전원|차단).{0,22}"
    r"(?:확인할\s*수\s*없|확인하지\s*못|차단하지\s*못|차단할\s*수\s*없|차단(?:이)?\s*안\s*됐|차단되지\s*않)"
)
_NO_DANGER = re.compile(r"(?:위험\s*징후|손상이나\s*물기|파손이나\s*누수)(?:도|는|가|이)?\s*(?:전혀\s*)?없")
_MANUFACTURER_PERMISSION = re.compile(r"(?:제조사|설명서).{0,28}(?:사용자|직접).{0,12}교체.{0,12}(?:허용|가능|수\s*있)")
_POWER_OFF_CONFIRMED = re.compile(r"(?:전원|전기).{0,20}차단.{0,16}확인(?:했|함|됐|돼|되었|되었습니다)")
_ACCESS_CONFIRMED = re.compile(r"(?:안전하게\s*(?:접근|손이\s*닿)|바닥에서\s*(?:쉽게|안전하게)\s*손이\s*닿)")
_CONDITIONS_UNCONFIRMED = re.compile(
    r"(?:설명서|안전\s*조건|위험\s*징후).{0,24}(?:모르|확인하지\s*못|확인할\s*수\s*없|확인하지\s*않)"
    r"|(?:설명서|제조사).{0,24}(?:교체\s*금지|교체를?\s*허용하지\s*않)"
)
_UNCERTAIN = re.compile(r"아닌|아니에요|허용하지\s*않|어렵|미확인|모르|확인하지\s*못|확인할\s*수\s*없")
_RECEIPT = re.compile(r"(?:선택했어요|이거예요|이거요|그거요)[.?!\s]*")
_PHOTO_NOTE = "종류를 구분하기 어렵다면 바닥에서 안전하게 찍은 조명 외관이나 설명서 사진을 전문 A/S 분석에 첨부해 주세요."
_STOP = "탄 냄새, 스파크, 과열, 물기, 파손이나 노출된 배선을 발견하면 조명에 접근하지 말고 전기 점검을 요청하세요."


@dataclass(frozen=True, slots=True)
class LightingFacts:
    scope: str | None
    fixture: Fixture | None
    bulb_replaced: bool
    flicker: bool
    warning: bool
    access_blocked: bool
    conditions_confirmed: bool
    conditions_unknown: bool
    observed_symptom: bool
    turns: tuple[str, ...]
    selected_values: tuple[str, ...]

    @property
    def can_replace(self) -> bool:
        return (self.fixture in {"screw_bulb", "user_replaceable"} and self.conditions_confirmed
                and self.scope not in {"multiple_power_failure", "unknown"}
                and not (self.bulb_replaced or self.warning or self.access_blocked or self.conditions_unknown))


def _fixture(text: str) -> Fixture | None:
    if _UNCERTAIN.search(text) and not _FIXTURE_MATCHES[-1][1].search(text):
        return None
    return next((fixture for fixture, pattern in _FIXTURE_MATCHES if pattern.search(text)), None)


def _related(text: str) -> bool:
    return bool(_REPLACED.search(text) or lighting_subject(text) and
                (light_failure(text) or _ONE.search(text) or _MANY.search(text) or _fixture(text) or _BULB_REQUEST.search(text)))


def lighting_facts(turns: list[str], selection: SelectedOption | None, *, continuing: bool = False) -> LightingFacts | None:
    trusted = selection is not None and selection.flow == "lighting"
    value = selection.value if trusted else ""
    latest = turns[-1]
    if not continuing and selection is None and wants_purchase(latest) and not (light_failure(latest) or _BULB_REQUEST.search(latest)):
        return None
    labels = dict((*_SCOPES, *_FIXTURES, *_SAFETY))
    selected_values = tuple(dict.fromkeys(
        key for key in (*selection.prior_values, value) if key in labels
    )) if trusted else ()
    facts = [latest]
    if selection is not None:
        facts = [*(labels[key] for key in selected_values if key != value), selection.label, latest]
    turns = active_repair_turns(turns, selection, LIGHTING_LABELS)
    for turn in reversed(turns[-8:-1]):
        if _RECEIPT.fullmatch(turn):
            continue
        if not (_related(turn) or turn in LIGHTING_LABELS or detect_domain(turn) in {"light", "general"}
                and observed_electrical_danger("전등 " + turn)):
            break
        facts.insert(0, turn)
    previous_lighting = any(_related(turn) for turn in facts[:-1])
    relevant = _related(latest) or (previous_lighting and (continuing or latest in LIGHTING_LABELS or bool(selected_values)
                or observed_electrical_danger("전등 " + latest) or _UNSAFE_ACCESS.search(latest)
                or _POWER_OFF_CONFIRMED.search(latest) or _NO_DANGER.search(latest)
                or _CONDITIONS_UNCONFIRMED.search(latest)))
    if not relevant:
        return None
    fixture = next((item for turn in reversed(facts) if (item := _fixture(turn)) is not None), None)
    if _fixture(latest) is None or latest in LIGHTING_LABELS:
        fixture = next((item for item, _ in _FIXTURES if value == item), fixture)
    multiple = any(_MANY.search(turn) for turn in facts) or "multiple_power_failure" in selected_values
    single = any(_ONE.search(turn) for turn in facts) or "single_light_failure" in selected_values
    scope = ("multiple_power_failure" if multiple else "single_light_failure" if single else
             value if value in {"previous_flicker", "recent_replacement", "unknown"} else None)
    symptoms = any(light_failure(turn) or _REPLACED.search(turn) for turn in facts) or multiple or single
    conditions = all(any(pattern.search(clause) and (pattern is _NO_DANGER or not _UNCERTAIN.search(clause))
                         for turn in facts for clause in re.split(r"[,.;\n]", turn))
                     for pattern in (_NO_DANGER, _MANUFACTURER_PERMISSION, _POWER_OFF_CONFIRMED, _ACCESS_CONFIRMED))
    warning = "electrical_warning" in selected_values or any(observed_electrical_danger("전등 " + turn) for turn in facts)
    if value == "bulb_conditions_confirmed" and selection.question == _CONDITIONS_QUESTION:
        conditions = True
    return LightingFacts(
        scope, fixture, "recent_replacement" in selected_values or any(_REPLACED.search(turn) for turn in facts),
        any(_FLICKER.search(turn) for turn in facts), warning,
        value == "bulb_access_blocked" or any(_UNSAFE_ACCESS.search(turn) for turn in facts),
        conditions, value == "bulb_conditions_unknown" or bool(_CONDITIONS_UNCONFIRMED.search(latest)),
        symptoms, tuple(dict.fromkeys(facts)), selected_values,
    )


def resume_reviewed_lighting(state: ReviewedState, question: str) -> LightingFacts | None:
    if state.fixture not in {"screw_bulb", "user_replaceable"}:
        return None
    warning = observed_electrical_danger("전등 " + question)
    return LightingFacts(
        state.scope, state.fixture, bool(_REPLACED.search(question)), state.flicker, warning,
        bool(_UNSAFE_ACCESS.search(question)), True, bool(_CONDITIONS_UNCONFIRMED.search(question)), True, (), (),
    )


def _causes(facts: LightingFacts) -> list[PossibleCause]:
    if facts.scope == "multiple_power_failure":
        values = [("공통 전원 또는 공급 구역 이상", "여러 방의 조명이 함께 꺼지면 공통 전원에 영향이 있을 수 있습니다.",
                   "건물의 전원 공급과 실내 회로 중 어느 쪽이 문제인지 확인되지 않았습니다.")]
    elif facts.bulb_replaced:
        values = [("교체 광원의 호환 또는 광원 불량", "교체품이 제조사 허용 규격과 다르거나 광원 자체에 이상이 있을 수 있습니다.",
                   "교체한 광원의 규격과 상태를 확인하지 못했습니다."),
                  ("소켓·스위치 또는 해당 조명의 전원 이상", "교체 후 같은 증상이면 광원 이외의 부분도 후보입니다.",
                   "설비 내부의 상태나 전원 공급 상태는 확인되지 않았습니다.")]
    elif facts.fixture == "integrated_led":
        values = [("LED 모듈·컨버터 또는 등기구 이상",
                   "꺼지기 전 깜빡임이나 밝기 변화는 일체형 조명의 구동부 이상으로도 나타날 수 있습니다." if facts.flicker
                   else "광원과 구동부가 결합된 제품에서 안 켜지는 증상을 만들 수 있습니다.",
                   "LED 모듈과 컨버터 중 어느 쪽에 문제가 있는지 확인되지 않았습니다."),
                  ("스위치 또는 조명 전원 공급 이상", "다른 조명이 정상이어도 이 조명의 공급 경로에 문제가 있을 수 있습니다.",
                   "스위치와 공급 경로는 점검이 필요합니다.")]
    elif facts.fixture == "other_light":
        values = [("광원·안정기 또는 등기구 이상", "형광등 등 제품 유형에 따라 교체형 광원과 안정기 문제를 구분해야 합니다.",
                   "등기구의 모델과 광원 종류를 확인하지 못했습니다.")]
    elif facts.observed_symptom:
        values = [("전구 수명 종료 또는 교체형 광원 불량", "교체형 광원을 사용하는 조명 한 곳의 문제에서 가능한 원인입니다.",
                   "기존 광원의 상태와 제품 규격은 확인되지 않았습니다."),
                  ("LED 모듈·컨버터 또는 안정기 이상" if not facts.fixture else "등기구 또는 소켓 이상",
                   "이전에 깜빡였거나 밝기가 변했다면 조명의 구동부나 전원 상태도 관련될 수 있습니다." if facts.flicker
                   else "광원 외에도 조명의 형식에 따라 구동부나 고정부의 이상이 발생할 수 있습니다.",
                   "내부 상태는 관찰한 증상만으로 구분할 수 없습니다."),
                  ("스위치 또는 해당 조명의 전원 공급 이상", "다른 조명이 정상이어도 해당 조명의 공급 경로에 문제가 있을 수 있습니다.",
                   "스위치와 공급 경로는 점검이 필요합니다.")]
    else:
        values = []
    return [PossibleCause(name=name, reason=reason, unverified=unverified) for name, reason, unverified in values]


def lighting_assessment(
    facts: LightingFacts, report: str, user_turns: list[str], *, choice_scope: str | None = None,
) -> RepairResult:
    checks = ["이미 관찰한 사실만 확인해 주세요. 전등이나 차단기를 조작해 증상을 다시 확인할 필요는 없습니다."]
    result = RepairResult(
        issue_area="조명", problem_summary=report,
        observations=[turn[:220] for turn in facts.turns if not _RECEIPT.fullmatch(turn) and public_text(turn, passive=True)],
        possible_causes=_causes(facts),
        risk_level="unknown", difficulty="unknown", recommended_action="needs_more_info",
        safe_checks=checks, stop_conditions=[_STOP],
        limitations=["설명과 이미 관찰한 사실에 근거한 원인 후보입니다. 실제 원인은 확인되지 않았습니다."],
    )
    if facts.scope == "multiple_power_failure":
        explanation = ("여러 곳이 동시에 꺼져 공통 전원 이상 가능성이 있습니다. "
                       "관리 주체나 전기 전문가에게 건물 공급과 실내 회로의 영향 범위 확인을 요청하세요.")
    elif facts.bulb_replaced:
        explanation = "교체품의 포장과 등기구 설명서에 적힌 호환 규격을 비교해 주세요. 호환품으로 바꾼 뒤에도 같은 증상이면 소켓과 전원 경로의 점검을 요청하세요."
    elif facts.fixture == "integrated_led":
        explanation = ("일체형은 광원과 구동부가 결합돼 있어 증상만으로 고장 부위를 구분하기 어렵습니다. "
                       "제조사나 전기 전문가에게 LED 모듈·컨버터와 전원 공급 경로 점검을 요청하세요.")
    elif facts.fixture == "other_light":
        explanation = "알려진 모델명으로 설명서에서 사용자가 교체할 수 있는 광원인지 확인해 주세요. 안정기나 내부 부품은 전기 점검 범위입니다."
    elif facts.access_blocked:
        explanation = "접근이 어렵거나 안전한 전원 차단을 확인하지 못하면 교체를 멈추고 전기 점검을 요청하세요."
    elif facts.fixture == "fixture_unknown" or facts.scope == "unknown":
        explanation = _PHOTO_NOTE + " 광원의 교체 가능 여부와 공급 범위를 구분할 수 없어 전문가 확인이 필요합니다."
    elif facts.conditions_unknown or facts.can_replace:
        explanation = "제품 설명서에서 사용자 교체 가능 범위와 호환 규격을 확인해 주세요. 안전 조건을 확인할 수 없으면 전기 점검을 요청하세요."
    else:
        if facts.fixture in {"screw_bulb", "user_replaceable"}:
            question = _CONDITIONS_QUESTION
            options, photo = _SAFETY, False
        elif facts.scope:
            question = "이미 알고 계신 조명 종류는 무엇인가요? 외관이나 설명서로 알 수 있는 범위에서 골라 주세요."
            options, photo = _FIXTURES, True
        else:
            question = "이미 관찰한 상황 중 해당하는 항목은 무엇인가요? 위험 징후, 여러 조명 이상, 교체 이력 순으로 골라 주세요."
            options, photo = _SCOPES, False
        card = ClarificationDraft(question=question, options=[ChoiceDraft(value=key, label=label) for key, label in options],
                                  photo_requested=photo)
        prior_values = tuple(dict.fromkeys(value for value in (*facts.selected_values, facts.scope, facts.fixture) if value))
        result.clarification = issue_clarification(card, user_turns, prior_values=prior_values, flow="lighting", scope=choice_scope)
        return result
    result.analysis_status = "limited"
    result.recommended_action = "complex"
    result.risk_level = "medium" if facts.fixture == "integrated_led" or facts.scope == "multiple_power_failure" else "unknown"
    result.difficulty = "hard" if result.risk_level == "medium" else "unknown"
    result.professional_checks = [explanation]
    return result
