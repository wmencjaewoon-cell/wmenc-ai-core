"""구조화된 출력의 작업 범위, 설명 및 검색어를 검증한다."""

import re
from collections import defaultdict

from app.as_analysis.analysis_schema import (
    DETACHMENT_OPERATIONS,
    ComplexManual,
    ExpertManual,
    RestrictedExpertManual,
    SelfRepairManual,
)
from app.as_analysis.targets import Target, approved_targets, compact, mentions_target, target_identity, target_reference
from app.as_analysis.work_scope import instruction_risk
from app.repair_safety import unsafe_electrical_instruction, valid_supply_sequence
from app.work_guidance import safety_risk, unsafe_guidance


class ManualValidationError(ValueError):
    def __init__(
        self, message: str, *, code: str, step: int | None = None,
        field: str | None = None, schema_issue: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.step = step
        self.field = field
        self.schema_issue = schema_issue


class RepairMethodError(ManualValidationError):
    def __init__(self, message: str, service_search: list[str], *, code: str, step: int | None = None) -> None:
        super().__init__(message, code=code, step=step)
        self.service_search = service_search


BARE_HANDS = {"손", "두손", "손가락", "맨손"}
PASSIVE_OBSERVATION_CHECK = "이미 확인한 증상의 위치와 발생 상황을 기록해 전문가에게 전달해 주세요."


HAZARDOUS_TARGET = re.compile(
    r"LED\s*모듈|컨버터|안정기|멀티미터|검전기|분전반|배전반|분전함|배전함|활선|누전|전선|전기선|접지선|배선|감전|"
    r"(?:차단기|콘센트|스위치)(?:의)?\s*(?:고정\s*)?(?:내부|단자|나사|덮개|커버)|"
    r"(?:조명|등기구|전기)(?:의)?\s*(?:내부|단자|전원부)|"
    r"가스\s*(?:배관|밸브|호스|설비|연결부)|보일러\s*(?:내부|연소|가스)|"
    r"매립\s*(?:된\s*)?배관|(?:벽|바닥|천장)\s*(?:안|속|내부)\s*배관|"
    r"구조체|내력벽|기둥\s*균열|보\s*균열|천장\s*누수|대량\s*누수|침수\s*수리"
)
PERFORM = r"\s*(?:합니다|하세요|하십시오|해\s*(?:주세요|주십시오|줍니다|보세요)|하고|하여|해서|한\s*(?:후|뒤|다음)|해(?=\s+[가-힣]))"
TIGHTEN_ACTION = rf"조(?:입니다|이세요|이십시오|이고|인\s*(?:뒤|후)|여\s*(?:주세요|주십시오|줍니다|고정{PERFORM})|여서)"
INSERT_ACTION = (
    rf"끼(?:웁니다|우세요|우십시오|우고|운\s*(?:뒤|후)|워\s*(?:주세요|주십시오|줍니다|(?:넣어\s*)?고정{PERFORM}|넣습니다|넣으세요))|"
    rf"넣(?:습니다|으세요|으십시오|어\s*(?:주세요|주십시오|줍니다|고정{PERFORM}))"
)
ATTACH_ACTION = rf"(?:연결|장착|재장착|부착|체결|설치){PERFORM}|{INSERT_ACTION}"
INSTALL_ACTION = re.compile(rf"{ATTACH_ACTION}|{TIGHTEN_ACTION}")
REPLACE_ACTION = re.compile(
    rf"교체{PERFORM}|갈아\s*(?:{INSERT_ACTION})|바(?:꿉니다|꾸세요|꾸십시오|꿔\s*(?:주세요|주십시오|줍니다))|"
    rf"새(?:로운)?\s+[^.!?\n]{{1,70}}?(?:{ATTACH_ACTION}|{TIGHTEN_ACTION})"
)
REPAIR_ACTIONS = {
    "adjust": re.compile(
        rf"(?:조정|조절|체결|재체결){PERFORM}|{TIGHTEN_ACTION}|맞춥니다|맞춰\s*(?:주세요|주십시오|줍니다)"
    ),
    "clean": re.compile(
        rf"(?:청소|세척|제거){PERFORM}|(?:씻어|닦아|긁어|걷어)\s*냅니다|건져\s*냅니다|씻어\s*내세요|닦습니다|닦아\s*(?:주세요|줍니다|내세요)"
    ),
    "restore": re.compile(
        rf"(?:보수|복구|도포|재부착|재연결|재체결|고정|재고정|충전|도장|밀봉|재설정|리셋|초기화){PERFORM}|"
        rf"{ATTACH_ACTION}|(?:다시|제자리에|원래\s*위치에)[^.!?\n]{{0,30}}{TIGHTEN_ACTION}|"
        r"(?:채웁|메웁|붙입|꽂습|발라\s*줍|펴\s*바릅|펴\s*줍)니다|꽂아\s*(?:주세요|주십시오|줍니다)|붙이세요|(?:붙여|덧대|발라)\s*(?:주세요|줍니다)|덧댑니다"
    ),
    "replace": REPLACE_ACTION,
}
MANIPULATION = re.compile(
    rf"(?:분해|해체|탈거|절단|절개|분리|연결|접속|노출|천공|타공|굴착|조작|개방|교체|장착|납땜|측정|절연|작업){PERFORM}|"
    r"(?:벗겨|뜯어|떼어|풀어|풀고|풀면|풉니다|푸세요|잘라|자르고|열어|열고|열면|엽니다|여세요|연\s*(?:뒤|후)|만져|연결해\s*보|"
    r"이어\s*붙|꽂아|꽂습니다|직접\s*접촉|빼냅니다|뺍니다|빼세요|들어\s*올립니다|켜서|켜고|켜\s*보|눌러\s*보|돌려\s*보)"
)
DANGEROUS_CONTACT = re.compile(r"대고|댑니다|대세요|손을\s*대(?!지)|넣(?:어|습니다|으세요)|돌립니다|돌리세요|감(?:아|습니다)|펴(?:서|세요)")
CHECK_MANIPULATION = re.compile(
    r"켜(?:세요|십시오|봅|\s*본|\s*주세요)|켭니다|꺼(?:서|\s*보)|끄(?:세요|십시오|고)|끕니다|"
    r"(?:차단기|스위치)[^.!?\n]{0,25}(?:올리|올려|내리|내려|누르|눌러|원위치)|"
    r"(?:전압|전류)(?:을|를)?\s*(?:재|잽|측정)|공구로|손으로\s*확인|"
    rf"(?:재가동|재작동|작동|시험|재현){PERFORM}"
)
INVASIVE_CHECK = re.compile(rf"(?:분해|해체|분리|탈거|절개|절단|천공|타공|굴착){PERFORM}")
INTERNAL_ACCESS = re.compile(
    rf"(?:차단기|콘센트|스위치|등기구|가스레인지|보일러)[^.!?\n]{{0,20}}(?:분해|탈거|해체|개방){PERFORM}"
)
SPECIFICATION = re.compile(
    r"(?<![\w.])(?:[me]\s*\d{2,3}|\d+(?:[./]\d+)?\s*"
    r"(?:인치|밀리미터|mm|cm|v(?:ac|dc)?|ma|a|w|psi|bar|n\s*[·⋅.]?\s*m|회전))(?![a-z0-9])",
    re.IGNORECASE,
)
BUSINESS_DETAIL = re.compile(
    r"\d|https?://|(?:지점|본점|직영점|가맹점|전화번호|주소|재고|구매\s*가능|판매\s*중|영업\s*중)"
)
GENERIC_SERVICE = {
    "인테리어", "인테리어업체", "집수리", "집수리업체", "전문업체", "수리업체", "수리점", "수리센터",
    "설비업체", "공사업체", "전문가", "건설업체",
}
SERVICE_TRADE = re.compile(r"수리|수선|보수|복원|교체|설비|설치|공사|시공|점검|정비|기사|기술사|서비스센터|A/S", re.IGNORECASE)
RETAIL_TYPE = re.compile(r"(?:점|매장|마트|상가|센터|다이소|판매(?:업체)?|유통(?:사|업체)?|철물|자재|자재상|용품|백화점)$")
RETAIL_ONLY = re.compile(r"(?:철물점|편의점|마트|다이소|자재점|공구점|판매점|생활용품점|백화점)$")
VAGUE_METHOD = re.compile(r"(?:적절한|적합한|필요한)\s*(?:공구|도구|방법|조치)|(?:설명서|안내)대로|같은\s*방식으로")
SPECIFIC_METHOD = re.compile(r"손으로|잡고|맞춰|대고|돌려|당겨|밀어|눌러|붙여|가볍게|얇게|방향|홈에|안쪽|바깥쪽|틈에|테두리")
REPAIR_CLAUSE_BOUNDARY = re.compile(r"[.!?。\n]|확인한\s*뒤|확인하고")
TARGET_REFERENCE = re.compile(r"^\s*,?\s*(?:그|해당)\s*(?:부품|부분|물품|나사|연결부|고정부)(?:을|를|에|의|은|는)\s+")
NON_ACTION_FOLLOWING = re.compile(r"^\s*(?:보았는지|봤는지|보셨는지|보지\s*마|있는지|있는\s*상태인지|있었는지|했는지|에도)")
PRESSURIZED_PART = re.compile(r"샤워|급수|수전|^(?:물|급수)?\s*호스")
REVERSE_TIGHTENING = re.compile(r"반시계(?:\s*방향)?으로\s*(?:(?:약간|가볍게|조금|천천히)\s*)?조(?:이|여|입)")


def contains_unsafe_work(text: str) -> bool:
    if unsafe_electrical_instruction(text):
        return True
    # 경고에 쓰이는 설비명은 허용하고, 같은 문장에 실행 지시가 있는 경우를 차단한다.
    for clause in re.split(r"[.!?。;\n]|(?<=말고)\s+|(?<=않고)\s+", text):
        risk = safety_risk(clause)
        if risk is not None and unsafe_guidance(clause, risk):
            return True
        if INTERNAL_ACCESS.search(clause):
            return True
        # A precaution about the absence of risk is not a work target. Never remove
        # equipment names or their actions, including those after the precaution.
        targets = re.sub(r"감전(?:이나\s*[가-힣]{1,5})?\s*(?:의\s*)?(?:위험|우려)(?:이|가)?\s*없음을\s*확인", "", clause)
        if HAZARDOUS_TARGET.search(targets) and (
            MANIPULATION.search(clause) or DANGEROUS_CONTACT.search(clause)
            or any(pattern.search(clause) for pattern in REPAIR_ACTIONS.values())
        ):
            return True
    return False


def filter_service_search(terms: list[str]) -> list[str]:
    return [
        term for term in terms
        if compact(term) not in GENERIC_SERVICE and SERVICE_TRADE.search(compact(term)) and not SERVICE_TRADE.fullmatch(compact(term))
        and not BUSINESS_DETAIL.search(term) and not RETAIL_ONLY.search(term) and not contains_unsafe_work(term)
    ]


def valid_store_type(term: str) -> bool:
    return bool(RETAIL_TYPE.search(term) and not BUSINESS_DETAIL.search(term) and not contains_unsafe_work(term))


def purchase_item(name: str, allowed: list[str]) -> str | None:
    """Return an actual listed item. Never guess from a shared noun, product kind or specification."""
    if name in allowed:
        return name
    key = compact(name)
    matches = [item for item in allowed if key in {compact(alias) for alias in target_identity(item).names}]
    return matches[0] if len(matches) == 1 else None


def validate_specifications(manual_text: str, evidence: str) -> None:
    known_specs = {compact(spec.group()) for spec in SPECIFICATION.finditer(evidence)}
    if any(compact(spec.group()) not in known_specs for spec in SPECIFICATION.finditer(manual_text)):
        raise ManualValidationError(
            "입력 자료에서 확인하지 않은 수치 규격 없이 호환성 확인 방법을 설명하세요.", code="ungrounded_specification",
        )


def _used_in_steps(item: str, details: list[str]) -> bool:
    name = compact(item)
    for detail in details:
        for sentence in re.split(r"[.!?。\n]", detail):
            if name in compact(sentence) and not re.search(r"(?:사용|준비|구입|끼우기)\s*하지\s*(?:않|마)|필요\s*없", sentence):
                return True
    return False


def supply_matches(field: str, items: list[str], steps: list[dict]) -> list[str]:
    """Use exactly the same evidence for the correction prompt and validation."""
    details = [step["detail"] for step in steps if field == "tools" or step["phase"] == "repair"]
    result = []
    for item in items:
        if _used_in_steps(item, details):
            result.append(item)
            continue
        # Only use an unambiguous, server-known alias that occurs in an affirmative step.
        aliases = [name for name in target_identity(item).names if _used_in_steps(name, details)]
        if len(aliases) == 1:
            result.append(aliases[0])
    return list(dict.fromkeys(result))


def _target_clauses(detail: str, target: Target) -> list[str]:
    clauses = []
    previous_names_target = False
    for clause in REPAIR_CLAUSE_BOUNDARY.split(detail):
        names_target = mentions_target(clause, target)
        if names_target or (previous_names_target and TARGET_REFERENCE.match(clause)):
            clauses.append(clause)
        previous_names_target = names_target
    return clauses


def _performs_action(pattern: re.Pattern, text: str) -> bool:
    return any(not NON_ACTION_FOLLOWING.match(text[match.end():]) for match in pattern.finditer(text))


def performs_named_action(target: str, operation: str, details: list[str]) -> bool:
    """Bind a chat action to its object with the same clause checks as the specialist."""
    identity = target_identity(target)
    for detail in details:
        if operation != "replace" and _performs_action(REPLACE_ACTION, detail):
            return False
    return any(_performs_action(REPAIR_ACTIONS[operation], clause)
               for detail in details for clause in _target_clauses(detail, identity))


def validate_self_repair(manual: SelfRepairManual, allowed_scope: list[dict], *, replacement: bool) -> None:
    steps = manual.repair_steps
    if any(instruction_risk(value) for value in [
            *manual.tools, *manual.parts, *(step.detail for step in steps), *(step.title for step in steps)]):
        raise ManualValidationError("위험한 작업이나 공구가 포함돼 있습니다.", code="unsafe_operation")
    if steps[0].phase != "prepare" or steps[-1].phase != "verify":
        raise ManualValidationError("repair_steps는 작업 준비로 시작하고 정상 작동 확인으로 끝내세요.", code="procedure_phase_order")
    for index, step in enumerate(steps, 1):
        sentences = [compact(text) for text in re.split(r"[.!?。\n]", step.detail) if text.strip()]
        if len(sentences) != len(set(sentences)):
            raise ManualValidationError("같은 문장을 반복하지 말고 단계마다 필요한 조치만 설명하세요.",
                                        code="procedure_repeated_sentence", step=index)
        if REVERSE_TIGHTENING.search(step.detail):
            raise ManualValidationError("확인되지 않은 반시계 방향 조임은 제거하고 실제 결합 상태를 확인하는 방법을 설명하세요.",
                                        code="procedure_reverse_tightening", step=index)
    if not re.search(r"확인|시험|테스트|살펴|점검|정상", steps[-1].detail):
        raise ManualValidationError("마지막 단계에서 실제 시험 방법과 정상 상태를 설명하세요.", code="procedure_verify_missing")
    if not any(re.search(r"중단|멈추|시작하지|작업하지|사용하지", condition) for condition in manual.stop_conditions):
        raise ManualValidationError("stop_conditions에 실제 작업을 멈춰야 하는 조건과 대응을 넣으세요.", code="procedure_stop_missing")

    operations = defaultdict(set)
    targets = approved_targets(allowed_scope)
    for permission in allowed_scope:
        operations[target_identity(permission["target"]).id].add(permission["operation"])

    repaired_targets = set()
    replaced_targets = set()
    installed_targets = set()
    compatibility_targets = set()
    removed_targets = set()
    repair_details = []
    for index, step in enumerate(steps, 1):
        if step.phase in {"prepare", "verify"}:
            if (
                step.target is not None
                or REPLACE_ACTION.search(step.detail)
                or (step.phase == "prepare" and (repaired_targets or removed_targets))
                or (step.phase == "verify" and index != len(steps))
            ):
                raise ManualValidationError("준비와 시험 단계에서 부품을 교체하거나 대상 범위를 변경하지 마세요.",
                                            code="scope_prepare_or_verify", step=index)
            continue
        target = target_reference(step.target, targets)
        if target is None:
            raise ManualValidationError("각 작업 단계의 target에는 allowed_scope에서 고른 대상 ID를 쓰세요.",
                                        code="scope_unapproved_target", step=index)
        if not mentions_target(step.detail, target):
            raise ManualValidationError(
                f"{index}번째 단계의 detail에 대상의 전체 이름 또는 허용 동의어와 실제 조치를 함께 쓰세요.",
                code="scope_target_detail_mismatch", step=index,
            )

        permitted = operations[target.id]
        if step.phase == "compatibility":
            if (
                "replace" not in permitted or target.id in repaired_targets or REPLACE_ACTION.search(step.detail)
                or not re.search(r"호환|규격|표기|모델|같은|크기|치수|맞는|동일한지|일치하는지", step.detail)
            ):
                raise ManualValidationError("호환 확인은 교체 승인 대상에 대해 실제 장착 전에 설명하세요.",
                                            code="procedure_compatibility", step=index)
            compatibility_targets.add(target.id)
        elif step.phase == "remove":
            if (
                target.id in repaired_targets or not permitted.intersection(DETACHMENT_OPERATIONS)
                or not MANIPULATION.search(step.detail) or REPLACE_ACTION.search(step.detail)
            ):
                raise ManualValidationError("1차에서 허용된 사용자 탈착 범위와 분리 순서만 사용하세요.",
                                            code="scope_disassembly", step=index)
            removed_targets.add(target.id)
        else:
            allowed_operations = permitted
            if "replace" in permitted and target.id in compatibility_targets:
                allowed_operations = permitted | {"adjust", "restore"}
            target_sentences = _target_clauses(step.detail, target)
            if any(_performs_action(INSTALL_ACTION, clause) for clause in target_sentences):
                installed_targets.add(target.id)
            replace_sentences = [
                text for text in re.split(r"[.!?。\n]", step.detail) if _performs_action(REPLACE_ACTION, text)
            ]
            if replace_sentences:
                if "replace" not in permitted:
                    raise RepairMethodError(
                        f"{index}번째 작업 단계에서 교체 권한이 없는 대상을 교체했습니다. 허용된 작업만 설명하세요.",
                        manual.service_search, code="scope_unapproved_replacement", step=index,
                    )
                if any(not mentions_target(text, target) for text in replace_sentences) or not any(
                    _performs_action(REPLACE_ACTION, clause) for clause in target_sentences
                ):
                    raise ManualValidationError("실제 교체하는 문장 안에 그 단계의 target 전체 이름을 그대로 쓰세요.",
                                                code="scope_replacement_target_missing", step=index)
                replaced_targets.add(target.id)
            elif not any(
                _performs_action(REPAIR_ACTIONS[operation], text)
                for text in target_sentences
                for operation in allowed_operations
            ):
                operations_text = ", ".join(sorted(permitted))
                raise RepairMethodError(
                    f"{index}번째 작업 단계에서 {operations_text} 조치를 실제로 수행하는 방법을 찾지 못했습니다. "
                    "같은 문장에 허용 대상의 전체 이름과 실제 조치 동사를 쓰세요. "
                    "확인만 하는 내용은 준비 또는 시험 단계에 쓰세요.",
                    manual.service_search, code="procedure_operation_missing", step=index,
                )
            if VAGUE_METHOD.search(step.detail) and not SPECIFIC_METHOD.search(step.detail):
                raise ManualValidationError("설명서나 공구 언급에 그치지 말고 어디를 어떻게 조작하는지 설명하세요.",
                                            code="procedure_unspecific", step=index)
            repaired_targets.add(target.id)
            repair_details.append(step.detail)

    # A heading, a compatibility check or a bare "교체합니다" does not describe installation.
    if not repaired_targets or (replacement and not replaced_targets) or replaced_targets - installed_targets:
        raise RepairMethodError(
            ("repair 단계에 새 교체품을 장착하는 조치가 없습니다. 기존 부품 조정이나 재장착만으로는 교체가 아닙니다."
             if replacement else "repair 단계에 허용 대상과 증상을 해결하는 실제 작업 방법을 함께 쓰세요."),
            manual.service_search, code="procedure_repair_missing",
        )
    if removed_targets - repaired_targets:
        raise ManualValidationError("분리한 대상마다 repair에서 실제 조치와 복구를 설명하세요.",
                                    code="procedure_restoration_missing")
    if replaced_targets - compatibility_targets:
        raise ManualValidationError("교체 작업보다 앞선 compatibility 단계에서 같은 대상의 호환성을 확인하세요.",
                                    code="procedure_compatibility_missing")

    details = [step.detail for step in steps]
    if any(PRESSURIZED_PART.search(targets[target_id].name) for target_id in repaired_targets) and not valid_supply_sequence(
        details[0], details[:-1], details[-1],
    ):
        raise ManualValidationError("급수 부품 작업 전 물을 잠가 멎는지 확인하고, 작업 후에만 재급수와 누수를 확인하세요.",
                                    code="procedure_water_supply_sequence")
    if any(not _used_in_steps(tool, details) for tool in manual.tools):
        raise ManualValidationError("실제 사용 단계에서 이름과 사용법을 설명한 공구·준비물만 tools에 넣으세요.",
                                    code="tools_not_used")
    if any(not _used_in_steps(part, repair_details) for part in manual.parts):
        raise ManualValidationError("실제 수리에 사용한 물품만 parts에 넣고 해당 단계를 설명하세요.", code="parts_not_used")
    tool_names = {compact(tool) for tool in manual.tools}
    part_names = {compact(part) for part in manual.parts}
    if tool_names & part_names:
        raise ManualValidationError("교체 부품은 공구로 기재하지 마세요.", code="tools_parts_overlap")
    if any(HAZARDOUS_TARGET.search(item) for item in [*manual.tools, *manual.parts]):
        raise ManualValidationError("위험 작업 전용 공구·부품은 셀프수리에 포함하지 마세요.", code="unsafe_tools_or_parts")

    for target_id in replaced_targets:
        if not any(mentions_target(part, targets[target_id]) for part in manual.parts):
            raise ManualValidationError("교체 대상의 명칭을 포함한 실제 교체품을 parts에 넣으세요.",
                                        code="parts_replacement_missing")


def _is_passive_check(check: str) -> bool:
    return not (
        MANIPULATION.search(check)
        or CHECK_MANIPULATION.search(check)
        or HAZARDOUS_TARGET.search(check)
        or any(pattern.search(check) for pattern in REPAIR_ACTIONS.values())
    )


def validate_professional_advice(manual: RestrictedExpertManual) -> dict:
    """검증된 전문가 안내와 표시 가능한 보조 항목을 반환한다."""
    data = manual.model_dump(exclude={"status"})
    checks_and_overview = [*manual.professional_checks, *data.get("repair_overview", [])]
    instructions = [*data.get("safe_checks", []), *data.get("professional_tools", []), *checks_and_overview]
    if any(unsafe_electrical_instruction(item) for item in instructions):
        raise ManualValidationError("전기 조작이나 측정 지시를 빼고 전문가가 판단할 범위와 근거를 명시하세요.",
                                    code="unsafe_procedure")
    for item in checks_and_overview:
        if re.search(r"하세요|해\s*주세요|하십시오|시계\s*방향|좌우로\s*돌려|리드를\s*대|나사를\s*풀", item):
            raise ManualValidationError("전문가 안내에는 점검 항목과 개요만 적고 실행 지시를 넣지 마세요.",
                                        code="procedure_professional_instruction")

    if isinstance(manual, ExpertManual):
        data["safe_checks"] = [check for check in manual.safe_checks if _is_passive_check(check)]

    if isinstance(manual, ComplexManual):
        if not any(re.search(r"보수|교체|수리|조정|복구|재고정|개선|재시공", item) for item in manual.repair_overview):
            raise ManualValidationError("전문가 작업 개요에 원인에 따른 실제 해결 방향을 포함하세요.",
                                        code="procedure_professional_overview")
        if not data["safe_checks"]:
            data["safe_checks"] = [PASSIVE_OBSERVATION_CHECK]
        data["professional_tools"] = [
            tool for tool in manual.professional_tools
            if compact(tool) not in BARE_HANDS and _used_in_steps(tool, checks_and_overview)
        ]
        if not data["professional_tools"]:
            data["limitations"].insert(0, "사용할 공구는 현장에서 작업 범위를 확인한 뒤 결정합니다.")
        if not manual.likely_parts and not manual.limitations:
            data["limitations"].append("부품 교체 필요 여부는 현장 점검 결과에 따라 판단합니다.")

    return data
