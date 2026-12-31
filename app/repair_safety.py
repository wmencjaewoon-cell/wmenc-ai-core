import re

from app.as_analysis.work_scope import grounded_target, instruction_risk, invasive
from app.errors import ApiError
from app.repair_schema import GuideDraft, RepairHazard, StepDraft
from app.search_query import check_search_privacy, normalize_query
from app.work_guidance import SAFETY_NOTICES, observed_text, safety_risk

HAZARD_NOTICES: dict[RepairHazard, str] = {
    **SAFETY_NOTICES,
    "electrical_leak": "물과 전기 설비가 맞닿을 수 있는 곳에서 떨어져 전기와 누수 점검을 요청하세요.",
    "hidden_pipe": "매립 배관의 누수가 의심되면 마감재를 뜯기 전에 누수 점검을 요청하세요.",
    "major_leak": "물이 빠르게 번지는 구역에서 벗어나 관리 주체와 누수 전문가에게 즉시 연락하세요.",
    "heating": "기기 사용을 중단하고 내부에 접근하지 않은 상태에서 제조사 점검을 요청하세요.",
    "heavy_load": "무겁거나 떨어질 수 있는 부분에 접근을 줄이고 고정 상태를 전문가에게 점검받으세요.",
    "chemical": "화학제품 혼합이 의심되면 그 장소에서 벗어나 추가 약품 사용을 중단하고 전문가에게 문의하세요.",
}
_EXTRA_HAZARDS: tuple[tuple[RepairHazard, re.Pattern[str]], ...] = (
    ("electrical_leak", re.compile(
        r"(?:콘센트|분전반|전기|전선|스위치).{0,24}(?:누수|물|젖)|(?:누수|물기|물이).{0,24}(?:콘센트|분전반|전선)"
    )),
    ("major_leak", re.compile(r"침수|물바다|물이.{0,16}(?:분출|쏟아|뿜어)|대량\s*누수")),
    ("hidden_pipe", re.compile(r"(?:매립|벽\s*속|천장\s*속|바닥\s*속).{0,12}(?:배관|누수)|천장.{0,16}(?:누수|물이\s*떨어)")),
    ("heating", re.compile(r"보일러.{0,18}(?:고장|수리|분해|연기|냄새|누수|안\s*되)|뜨거운\s*증기가.{0,10}(?:새|나)")),
    ("heavy_load", re.compile(r"(?:무거운|방화|유리|현관)\s*문.{0,16}(?:처졌|탈거|분리|수리|끌|빠졌)|천장.{0,10}떨어")),
    ("chemical", re.compile(r"(?:락스|배수구\s*세정제|염산|가성소다).{0,26}(?:섞|혼합|가스|연기|같이\s*부)")),
)
_DIGIT = re.compile(r"\d|(?:한두|몇|열|스무|서른|마흔|백|천|만)\s*(?:원|만원|퍼센트|분|개월|년|인치|밀리미터)|[％%]")
_ASSERTION = re.compile(
    r"원인(?:으로|이)?\s*(?:확정|확실)|원인은\s*반드시|(?:확실한|확정된)\s*(?:원인|고장)"
    r"|실제\s*제품(?:입니다|과\s*같)|허용(?:되는|\s*범위\s*내).{0,18}(?:누수|물이\s*새)"
)
_MANIPULATION = re.compile(
    r"분해|탈거|절단|타공|천공|납땜|배선\s*(?:작업|교체|연결)|충전부|활선"
    r"|(?:스위치|차단기|전원|가스).{0,14}(?:다시\s*켜|내려|올려|켜\s*보|작동시)"
    r"|직접.{0,8}(?:만지|대어|닿|측정)|(?:풀어|조여|조이|눌러|누르|터치|당겨|돌려|열어|빼내|들어\s*올려|작동해)"
    r"|(?:세정제|락스|약품).{0,16}(?:섞|부어|혼합)|시험해"
    r"|(?:분리|교체|연결|조정|재가동)(?:하세요|해\s*보|하여|하면|하고|합니다)"
)
_PROHIBITION = re.compile(r"하지\s*마|하지\s*말|지\s*마|금지|피하")
_HIGH_RISK_WORK = re.compile(
    r"분전반|배전반|차단기|퓨즈|콘센트|등기구|스위치|가스|보일러|활선|배선|전선|누전|접지|전압|전류"
    r"|구조체|내력벽|기둥|매립|플랜지|(?:변기|싱크대)\s*본체|천장|방화문|유리문|락스|염산|화학"
)
_RESTRICTED_DIRECTIVE = re.compile(
    r"(?:차단기|스위치|전기\s*플러그|가스\s*밸브).{0,20}(?:열|올리|올려|내려|켜|닫|돌려|빼|누르)"
    r"|가스\s*(?:라인|배관|밸브|공급).{0,20}(?:차단하|차단해|닫|잠그|조작하)"
    r"|(?:콘센트|전등|등기구|분전반|전기\s*설비).{0,20}(?:열(?:어|고|면|기)|떼(?:어|고)|벗기|빼|들춰|제거)"
    r"|(?:가스|누전|누수).{0,18}(?:직접\s*시험|재현|점화)|(?:변기|물탱크|보일러|배관).{0,14}(?:탈거|분해|들어\s*올)"
    r"|(?:환풍기|선풍기|불꽃|라이터|성냥).{0,12}(?:켜|붙여|점화|작동시)"
)
_KEEP_RISK_ON = re.compile(r"(?:전원|전등|스위치|전기|차단기|가스).{0,24}(?:끄지\s*마|끄면\s*안|계속\s*켜)")
_ACTION = re.compile(
    r"풀어|돌려|조여|조입니다|돌립니다|끼워|끼웁|맞춰|맞춥|놓고|대고|닦아|닦습니다|걷어|건져"
    r"|(?:고정|연결|결합|교체|제거|세척|청소|붙여|조정|분리)(?:해|하|합|합니다|한|하세요|보세요)"
)
_CHECK = re.compile(r"확인|살펴|관찰|점검|정상|있는지|없는지")
_STOP = re.compile(r"중단|멈추|시작하지|작업하지|사용하지|전문가|고착|파손|물이\s*멎지|호환되?지")
_COMPATIBLE = re.compile(r"호환|같은|맞는|맞는지|규격|제조사|제품\s*설명서|기존.{0,12}비교")
_WATER = re.compile(r"샤워|호스|수전|급수|배수")
_FLOW_OFF = re.compile(r"(?:수전|수도|물|급수).{0,19}(?:잠그|잠급|잠근\s*(?:후|뒤|다음|상태)|차단|닫|끄)")
_FLOW_STOPPED = re.compile(r"물(?:이|의\s*흐름이|줄기가)?\s*(?:완전히\s*)?(?:멎|멈|나오지\s*않|흐르지\s*않)")
_FLOW_ON = re.compile(r"(?:수전|수도|급수\s*밸브|밸브).{0,15}(?:열(?:고|어|면|기|어서)|틀어|틉니|켜\s*보)|(?:물\s*공급|급수).{0,14}재개|물을\s*(?:다시\s*)?(?:틀어|틉니|켜)")
_LEAK_TEST = re.compile(r"누수|물이\s*새|물기|물방울|샘|떨어지는지|물\s*맺")
_FIT_REPLACEMENT = re.compile(r"(?:새(?:로운)?|교체형).{0,48}(?:끼우|끼워|연결|장착|체결|붙여|부착|삽입|설치|맞춰)")
_REMOVE_EXISTING = re.compile(
    r"(?:기존|사용하던|낡은|(?:^|\.\s*)양(?:쪽|끝)\s*(?:연결부|너트)).{0,48}(?:분리|제거|풀고|풀어|빼고|빼내|떼고|떼어)"
)
_VERIFY_REWORK = re.compile(r"(?:교체|분해|분리|재체결|절단|뜯|풀|조이)(?:하|해|합|어|어서|세)|재\s*조임|다시\s*조(?:여|임|이)")
_UNSAFE_TOOLS = re.compile(r"톱|절단|천공|타공|용접|납땜|나이프|블레이드|칼날|전동\s*드릴|락스|염산|가성소다")
_OVER_TIGHTEN = re.compile(r"완전히\s*압축|(?:힘껏|온\s*힘을\s*주어).{0,12}(?:조|돌)")
_LOOSE_TIGHTEN = re.compile(r"(?:느슨|헐거).{0,20}(?:정도로|만큼|상태로)\s*조")
_ORDER = {phase: i for i, phase in enumerate(("prepare", "compatibility", "remove", "repair", "verify"))}
_DIRECTION_PAIRS = (
    (r"앞쪽|전면", r"뒤쪽|후면"),
    (r"왼쪽|좌측", r"오른쪽|우측"),
    (r"위쪽|상부", r"아래쪽|하부"),
    (r"바깥쪽|외부에서", r"안쪽|내부에서"),
)
_CORRECTION = re.compile(r"아니라|아니고|정정(?:할게요|합니다)[.!,]?\s*")
_DRY_LOCATION = re.compile(r"(?:앞쪽|뒤쪽|왼쪽|오른쪽)(?:은|는|에는|에서는)?\s*(?:말라\s*있|물기가?\s*없|물이\s*새지\s*않)[^.?!\n]*")
WATER_REPLACEMENT_STOP = "물이 멎지 않거나 부품의 호환을 확인할 수 없으면 작업을 중단하세요. 고착·균열이 보이거나 다시 물을 열었을 때 새면 사용을 중단하고 점검을 요청하세요."


def compact(text: str) -> str:
    return "".join(char for char in normalize_query(text).casefold() if char.isalnum())


def detect_hazards(text: str) -> tuple[RepairHazard, ...]:
    primary = safety_risk(text)
    extra = [name for name, pattern in _EXTRA_HAZARDS if pattern.search(text)]
    return tuple(dict.fromkeys([*([primary] if primary else []), *extra]))


def contradictory_location(text: str, latest: str) -> bool:
    stated = _DRY_LOCATION.sub("", _CORRECTION.split(latest)[-1])
    for left, right in _DIRECTION_PAIRS:
        for known, opposite in ((left, right), (right, left)):
            if re.search(known, stated) and not re.search(opposite, stated) and re.search(opposite, text):
                return True
    return False


def _instruction(text: str, pattern: re.Pattern[str]) -> bool:
    for clause in re.split(r"[.?!;,\n]|(?<=말고)\s+|(?<=않고)\s+", text):
        for match in pattern.finditer(clause):
            if not _PROHIBITION.search(clause[match.start():match.end() + 16]):
                return True
    return False


_ELECTRICAL_ACTION = re.compile(
    r"(?:스위치|차단기|분전반|배전반|전원|전등|조명|전기|등기구|콘센트|소켓|단자|배선|전선|안정기|컨버터|LED모듈)"
    r".{0,32}?(?:올려|올리|내려|내리|누르|눌러|켜보|켜서|켜고|켜세|켜주|켰다|켭니|꺼보|껐다|끄고|재투입|리셋|복귀|"
    r"조작|재가동|조여|조이|분해|분리|탈거|열어|열고|열면|여세|벗겨|떼어|풀어|뜯|만져|만지|손을?대|꽂아|꽂고|"
    r"(?:접속|연결|교체|측정)(?:해보|해주|하세|하십|합니|하고|하여|해봐|한다))"
    r"|(?:전압|전류|배선|전선|단자|차단기|컨버터|안정기|스위치|소켓|분전반|등기구내부|콘센트|전원공급).{0,18}?(?:확인|점검)(?:하세|하십|해보|해주|해봐)"
    r"|(?:차단기|분전반|전선|배선|단자|안정기|컨버터|스위치|콘센트|소켓)(?:의|이|가|을|를)?(?:연결|접촉|작동|내부|전원)?상태(?:를)?(?:직접)?(?:확인|점검)(?!하지마)"
    r"|(?:전압|전류|도통|통전|저항|누전).{0,12}?(?:측정|재보|잽니|재세|재어|테스트|검사해)"
    r"|(?:테스터기?|멀티미터|검전기|검전드라이버|프로브|리드봉).{0,25}?(?:대어|대고|댑니|찍|접촉|확인|측정|꽂|사용)"
    r"|(?:다른|정상).{0,8}(?:기기|제품|플러그).{0,12}(?:꽂|연결해|연결하)", re.I,
)
_NEGATED_ACTION = re.compile(r"^(?:하|해|해보|보|하(?:여|고))?(?:지마|지말|지않|면안|금지|할필요가?없|하지마|하지말)")
_ELECTRICAL_TEST = re.compile(
    r"(?:스위치|차단기|분전반|콘센트|소켓|배선|전선|단자|등기구|전등|조명|전원|전압|전류|안정기|컨버터)"
    r".{0,24}?(?:작동|통전|전원|공급|연결|결선|접촉|접속|전압|전류|접점|배선|내부)"
    r".{0,18}?(?:확인|점검|검사|시험|테스트)(?:하기|필요|한다|합니다|하세요|해보세요)?$"
)
_EXPERT_SCOPE = re.compile(r"(?:전문가|기술자|기사|담당자)(?:가|이|는|은).*(?:확인|점검|검사)합니다$")


def unsafe_electrical_instruction(text: str) -> bool:
    for clause in re.split(r"[.!?。;\n,]|(?<=말고)\s+|(?<=않고)\s+", text):
        phrase = compact(clause)
        # A checklist without an actor can read as a request to perform a live test.
        # Explicit professional scope never exempts the action checks below.
        if _ELECTRICAL_TEST.search(phrase) and not _EXPERT_SCOPE.search(phrase):
            return True
        for match in _ELECTRICAL_ACTION.finditer(phrase):
            if _NEGATED_ACTION.match(phrase[match.end():]):
                continue
            return True
    return False


def public_text(text: str, *, latest: str = "", passive: bool = False) -> bool:
    try:
        check_search_privacy(text)
    except ApiError:
        return False
    text = normalize_query(text)
    if unsafe_electrical_instruction(text) or not text or _DIGIT.search(text) or _ASSERTION.search(text) or _KEEP_RISK_ON.search(text):
        return False
    if re.search(r"우명\s*건축|<|>|\x60{3}|\[\d|\]\(|[\u3040-\u30ff]", text):
        return False
    if latest and contradictory_location(text, latest):
        return False
    if _instruction(text, _RESTRICTED_DIRECTIVE):
        return False
    if passive and _instruction(text, _MANIPULATION):
        return False
    return not (_HIGH_RISK_WORK.search(text) and _instruction(text, _ACTION))


def manual_store_term(name: str) -> str | None:
    """For click-through links only. Never send generated names to an automatic search."""
    if (len(name) > 18 or not re.fullmatch(r"[가-힣]{2,10}(?: [가-힣]{1,8}){0,2}", name)
            or not public_text(name, passive=True) or invasive(name) or _HIGH_RISK_WORK.search(name)
            or re.search(r"연락|주소|고객|이름|개인|전화|비밀|계정|주민|아파트|주택|담당|택배|주문|요청|사용자|업체|상호|님|[가-힣]+(?:시|동|구|군|읍|면|리|로|길) ", name)):
        return None
    return name


def protect_water_steps(guide: GuideDraft) -> GuideDraft:
    if not (_WATER.search(guide.target) and guide.operation == "replace"):
        return guide
    preparation = StepDraft(
        phase="prepare", title="급수 차단과 부품 확인",
        description="수전을 잠그고 물이 멎었는지 확인하세요. 새 부품의 연결 방식과 패킹이 기존 연결부에 맞는지 제조사 설명서와 비교하세요.",
        precautions="물이 멎지 않거나 호환 여부를 모르면 작업을 시작하지 마세요.",
        completion_check="물이 멎고, 외부에 노출된 연결부에 교체품과 패킹이 맞는 것을 확인하세요.",
    )
    verification = StepDraft(
        phase="verify", title="재급수와 누수 확인",
        description="조립을 끝낸 뒤 수전을 천천히 다시 열고 모든 연결부와 교체 부위에 물방울이 맺히거나 물이 흐르는지 살피세요.",
        precautions="물이 새면 수전을 잠그고 사용을 중단하세요.",
        completion_check="연결부와 교체한 부위가 새지 않고 물이 정상적으로 나오는지 확인하세요.",
    )
    work = [step for step in guide.steps if step.phase in {"remove", "repair"}]
    return guide.model_copy(update={"steps": [preparation, *work, verification]})


def valid_supply_sequence(preparation: str, pre_verify: list[str], verification: str) -> bool:
    return bool(_FLOW_OFF.search(preparation) and _FLOW_STOPPED.search(preparation)
                and not re.search(r"(?:잠그|차단하|닫|멎|멈추)지\s*(?:않|못|마|말)|잠근\s*(?:후|뒤|상태)가?\s*아니", preparation)
                and not any(_instruction(text, _FLOW_ON) for text in pre_verify)
                and _FLOW_ON.search(verification) and _LEAK_TEST.search(verification))


def guide_validation_error(guide: GuideDraft, report: str, stop_conditions: list[str]) -> str | None:
    target = guide.target
    if not eligible_scope(guide, report):
        return "scope_unapproved_target"
    if not stop_conditions or not any(_STOP.search(item) for item in stop_conditions):
        return "procedure_stop_missing"

    steps = guide.steps
    phases = [step.phase for step in steps]
    if not 3 <= len(steps) <= 6 or phases[0] != "prepare" or phases[-1] != "verify" or phases.count("verify") != 1:
        return "procedure_phase_order"
    if "repair" not in phases or phases != sorted(phases, key=_ORDER.__getitem__):
        return "procedure_phase_order"
    if "remove" in phases and guide.operation == "adjust":
        return "scope_disassembly"

    texts = [target, *guide.tools, *guide.parts]
    descriptions = [step.description for step in steps]
    for step in steps:
        texts.extend([step.title, step.description, step.precautions, step.completion_check])
        if len(step.description) < 20 or len({compact(step.description), compact(step.precautions),
                                             compact(step.completion_check)}) != 3:
            return "procedure_step_quality"
    if not all(public_text(text, latest=report) for text in texts):
        return "procedure_unverified_detail"
    if len({compact(item) for item in descriptions}) != len(descriptions):
        return "procedure_repeated_step"
    if any(_HIGH_RISK_WORK.search(item) or _UNSAFE_TOOLS.search(item) for item in [target, *guide.tools, *guide.parts]):
        return "unsafe_tools_or_parts"
    if any(_instruction(text, _UNSAFE_TOOLS) for step in steps
           for text in (step.title, step.description, step.precautions, step.completion_check)):
        return "unsafe_tool_instruction"

    repair_text = " ".join(step.description for step in steps if step.phase == "repair")
    before_work = " ".join(
        f"{step.description} {step.completion_check}" for step in steps if step.phase in {"prepare", "compatibility"}
    )
    final_check = f"{steps[-1].description} {steps[-1].completion_check}"
    from app.as_analysis.repair_validation import performs_named_action, supply_matches
    if not grounded_target(target, repair_text):
        return "scope_target_detail_mismatch"
    if any(instruction_risk(value) for value in [*texts, *stop_conditions]):
        return "unsafe_operation"
    actions = [step.description for step in steps if step.phase == "repair"]
    if not performs_named_action(target, guide.operation, actions) or not _CHECK.search(final_check):
        return "procedure_action_or_check_missing"
    if _LOOSE_TIGHTEN.search(repair_text):
        return "procedure_incorrect_adjustment"
    if guide.operation == "replace":
        if not guide.parts or not _COMPATIBLE.search(before_work) or not _FIT_REPLACEMENT.search(repair_text):
            return "procedure_compatibility_missing"
    if _instruction(steps[-1].description, _VERIFY_REWORK):
        return "procedure_verify_rework"
    if _WATER.search(target):
        pre_verify = [text for step in steps[:-1] for text in (step.description, step.precautions, step.completion_check)]
        if _instruction(repair_text, _OVER_TIGHTEN) or not valid_supply_sequence(before_work, pre_verify, final_check):
            return "procedure_water_supply_sequence"
        work = " ".join(step.description for step in steps if step.phase in {"remove", "repair"})
        if guide.operation == "replace" and not _REMOVE_EXISTING.search(work):
            return "procedure_removal_missing"
    details = [{"phase": step.phase, "detail": step.description} for step in steps]
    from app.product_catalog import product_kind
    for field in ("tools", "parts"):
        items = getattr(guide, field)
        matched = [x for x in items if supply_matches(field, [x], details)]
        seen = {kind.name for x in matched if (kind := product_kind(x))}
        for name in items:
            # The output adapter coalesces tool synonyms. Never infer a missing part.
            kind = product_kind(name)
            if name not in matched and not (field == "tools" and kind and kind.name in seen):
                return "procedure_unused_supply"
    return None


def validate_guide(guide: GuideDraft, report: str, stop_conditions: list[str]) -> bool:
    return guide_validation_error(guide, report, stop_conditions) is None


def eligible_scope(guide: GuideDraft, report: str) -> bool:
    # This is only a precondition. Procedure checks and semantic review are mandatory.
    return (not _HIGH_RISK_WORK.search(compact(guide.target)) and not detect_hazards(report)
            and not invasive(observed_text(report)) and grounded_target(guide.target, report))
