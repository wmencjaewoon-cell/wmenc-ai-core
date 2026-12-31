"""Shared observation-only questions. Keep polarity and location when comparing options."""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from app.as_analysis.rules import light_failure, lighting_subject
from app.as_analysis.targets import TARGETS, mentions_target, target_identity
from app.chat_intent import DRAINAGE_SYMPTOM, PHYSICAL_FAULT, reports_symptom
from app.repair_followup import SelectedOption
from app.repair_safety import compact
from app.work_guidance import observed_text

HOUSEHOLD_FIXTURE = re.compile(
    r"변기|샤워|세면대|배수|수전|싱크|수도|배관|물탱크|문짝|방문|문틀|창문|손잡이|경첩|힌지"
    r"|가구|수납|선반|서랍|옷장|의자|바닥|마루|벽|타일|천장|보일러|전등|조명|전기|콘센트|가스|호스"
    r"|세탁기|냉장고|하수구|욕조|세면기"
)
_CONTINUATION = re.compile(
    r"^(?:(?:아까|앞서|방금|이전에)\s*(?:말|얘기|설명|문의|그\s)|정정|정확히는|아니요|해당|같은|그\s)"
    r"|여전히|아직도|교체했는데|바꿨는데"
)
_UNKNOWN = re.compile(r"모르|몰라|미확인|알\s*수\s*없|확인하지\s*못")
_FILLER = re.compile(r"쪽|부분|부위|주변|에서|입니다|이에요|같아요|물이\s*새요|누수|해요$|예요$")
_TIMING = re.compile(r"언제|시점|사용할\s*때|작동할\s*때|시기|빈도|얼마나\s*자주")
_IDLE = re.compile(r"사용하지|지\s*않을|안\s*(?:쓰|할)|평소|상시|항상|지속|계속")
_CONTRAST = re.compile(r"왼|오른|앞|뒤|위쪽|아래|안쪽|바깥|한쪽|양쪽|전체|일부|없|아니|안[돼되켜보]|않|못|\d+")
_DETAIL = re.compile(r"할때|하면|동안|직후|이후|항상|계속|가끔|간헐|연결부|앞쪽|뒤쪽|오른쪽|왼쪽|한쪽|만안|갈라졌|부러졌|파손|빠졌|빼는|나사가|했고|있고|졌고|었고|지만")
_TIMING_CARD = {
    "question": "이미 겪은 증상은 얼마나 자주 나타났나요?",
    "options": [
        {"value": "continuous", "label": "계속 같은 상태였어요"},
        {"value": "intermittent", "label": "나타났다 사라지기를 반복했어요"},
        {"value": "once", "label": "한 번만 나타났어요"},
        {"value": "unknown", "label": "정확히 모르겠어요"},
    ],
}

_LEAK = re.compile(r"누수|새는\s*물|새는\s*(?:곳|위치|부위)|물(?:이|방울|기)?.{0,10}(?:새[요어고는지나]|샙|샘|맺|떨어)")
_NO_LEAK = re.compile(r"누수(?:는|가|도)?\s*없|물(?:이|은)?\s*(?:새지\s*않|안\s*새)")
_CONTACT = re.compile(r"끌[려리림]|걸[려리림]|쓸[려리림]|간섭|마찰|바닥.{0,8}닿")
_DRAIN_PROBLEM = re.compile(r"막[힘혔혀]|역류|배수\s*(?:불량|지연)|(?:물|배수).{0,12}(?:느[리려린]|천천히|안\s*(?:빠|내려))")
_SUBJECTS = tuple(re.compile(pattern) for pattern in (
    r"세면대|세면기", r"싱크대|개수대", r"변기", r"욕조", r"샤워", r"전등|조명|등기구|전구",
    r"방문|문짝|문틀|경첩|현관문|(?:^|\s)문(?:이|을|에|\s)", r"벽지|도배",
))
_CONTACT_POSITION = re.compile(r"모서리|밑면|손잡이\s*쪽|경첩\s*쪽|(?:문짝?|바닥)\s*(?:아래|하단)?.{0,6}전체")
_PANEL = re.compile(r"문짝|도어|서랍|경첩|힌지|(?:^|\s|장|대|방|창|실)문(?!제|의|화)")
_SKEW = re.compile(r"기울|기운\s*(?:상태|문)|처[짐져졌지진]|비뚤|삐뚤|틀어[짐져졌지진]|어긋|내려앉")
_DIRECTION = r"(?:어느\s*(?:쪽|방향|편)|어떤\s*방향|왼(?:쪽|편)?|오른(?:쪽|편)?|좌측|우측|좌우|기울어진\s*방향)"
_TILT_DIRECTION = re.compile(rf"{_DIRECTION}.{{0,18}}(?:{_SKEW.pattern})|(?:{_SKEW.pattern}).{{0,18}}{_DIRECTION}")
_GAP_PROFILE = re.compile(r"(?:상단|하단|윗부분|아랫부분|위쪽|아래쪽).{0,22}(?:간격|좁|넓|벌어|틈)")
_MOUNT_STATE = re.compile(r"(?:고정\s*(?:부분|부위|자리)|경첩|힌지).{0,18}(?:벌어|들뜨|들떠|파손|깨|손상|헐거|흔들|빠|풀|떨어|멀쩡|상태)")
_SIDE_COMPONENT = re.compile(
    r"(?P<part>경첩|힌지|손잡이)(?:이|가|는|은)?\s*(?:달린|있는|붙은|위치한)?\s*(?:쪽|측|편)?\s*[(（:]?\s*"
    r"(?P<side>왼쪽|오른쪽|왼편|오른편|좌측|우측)"
    r"|(?P<first>왼쪽|오른쪽|왼편|오른편|좌측|우측)\s*(?:에\s*(?:달린|있는|붙은)|의)?\s*[(（:]?\s*(?P<last>경첩|힌지|손잡이)"
)


def _component_sides(text: str) -> set[tuple[str, bool]]:
    return {((m["part"] or m["last"]).replace("힌지", "경첩"), (m["side"] or m["first"]).startswith(("왼", "좌")))
            for m in _SIDE_COMPONENT.finditer(text)}


_FLOW_SLOW = re.compile(r"느[리려린]|천천히|조금씩|더디|답답하게|잘\s*안\s*(?:내려|빠)")
_FLOW_STOP = re.compile(r"(?:전혀|아예|완전(?:히)?|꼼짝도).{0,10}(?:빠|내려|막)")
_FLOW_STATE = re.compile(r"빠지는\s*(?:정도|속도)|배수\s*(?:상태|속도)|얼마나.{0,8}(?:내려|빠)|조금씩|전혀")
_VISIBLE = re.compile(r"이물질|머리카락|눈에\s*보이|입구.{0,8}막는|겉에.{0,8}보이")
_ONSET = re.compile(r"언제부터|처음.{0,8}(?:시작|나타|생[긴겼])|시작.{0,4}시점|갑자기|서서히|점점|직후|조금씩\s*심해")
_FREQUENCY = re.compile(r"빈도|얼마나\s*자주|항상|가끔|종종|간헐|계속|지속|한\s*번|반복")
_USE = re.compile(r"(?:사용|작동|쓸|내릴).{0,6}(?:때|중|않|만)|평소에도")
_SCOPE = re.compile(r"다른\s*(?:곳|설비|배수구|기기|[가-힣]{2,6}(?:나|에서도|도))|여러\s*(?:곳|설비)|(?:한\s*곳|이곳|여기)만")
_DETACHED = re.compile(
    r"빠[졌졋진져짐]|떨어[졌졋진져짐]|분리[됐되됨]|탈락|덜렁"
)

_FIXING_KNOWN = re.compile(
    r"나사|볼트|클립|깨[졌져진]|부러|찢어|금이\s*갔|파손|손상|풀려|풀렸|부서|풀리거나"
)

_FIXING_QUESTION = re.compile(
    r"고정.{0,8}(?:부분|자리|부위|방식|상태)|"
    r"(?:깨지|파손|부러|풀려).{0,10}(?:보|있)"
)

_LEAK_QUESTION = re.compile(
    r"어디.{0,14}(?:새|맺|샜)|(?:새|맺|샜).{0,10}(?:위치|지점|곳)"
)

_FACETS = (
    _TILT_DIRECTION,
    _GAP_PROFILE,
    _MOUNT_STATE,
    _ONSET,
    _FREQUENCY,
    _USE,
    _CONTACT_POSITION,
    _FLOW_STATE,
    _VISIBLE,
    _SCOPE,
    _FIXING_QUESTION,
    _LEAK_QUESTION,
)
_POSITION_QUESTION = re.compile(r"어디|어느.{0,8}(?:쪽|위치|부위|부분)|(?:누수|새는).{0,5}위치")
_POSITION_KNOWN = re.compile(r"중간|한쪽|왼쪽|오른쪽|앞쪽|뒤쪽|연결부|몸통|본체|이음부|모서리")

# A component name in a question, an unused choice or a search snippet is not evidence.
_STRUCTURES = tuple(re.compile(pattern) for pattern in (
    r"거름망|배수망|스트레이너", r"팝업|폽업|자동\s*마개", r"트랩", r"오버플로",
    r"미닫이|슬라이딩", r"레일", r"(?:문|창|바퀴)\s*롤러", r"댐퍼|도어\s*클로저", r"매립형", r"일체형",
))
_INSPECTION_ACTION = re.compile(
    r"(?:제거|분리|분해|탈거|해체|개방|조작|가동|재현|측정|시험|테스트)(?:한|하신|해본|해보신)?(?:뒤|다음|후|하고|해서|하여|해보|해주|하세|합니|하면)"
    r"|(?:빼|풀|젖히|열|뜯|떼|벗기|돌리|누르|만지|당기|끼우|삽입하)(?:고|면|어서|본후|어보(?:고|세|면))"
    r"|(?:빼낸|벗긴|열어본|푼|떼어낸|꺼낸|돌린|누른|넣은|틀어본)(?:뒤|다음|후)"
    r"|(?:손|도구|공구)으로.{0,10}(?:만져|대어|누르|넣어|건드|밀어|돌려|당겨)"
)


_ABSENT = re.compile(r"^(?:은|는|이|가|도|인지는|인지)?\s*(?:(?:전혀|잘|있는지|있는지는)\s*)*(?:없|아니|아닌|모르|몰라|보이지\s*않|안\s*보|미확인)")


def requires_action(text: str) -> bool:
    return bool(_INSPECTION_ACTION.search(compact(text)))


def _card(question: str, *choices: tuple[str, str]) -> dict:
    return {"question": question, "options": [
        {"value": value, "label": label} for value, label in (*choices, ("unknown", "정확히 모르겠어요"))
    ]}

_ATTACHMENT_CARD = _card(
    "빠진 부품과 원래 붙어 있던 자리는 어떤 상태였나요?",
    ("visible_damage", "손상된 부분이 보였어요"),
    ("loose_fastener", "손상은 없고 고정 부품만 풀리거나 빠졌어요"),
    ("no_visible_damage", "손상이나 풀린 부분이 보이지 않았어요"),
)
_DAMAGE_CARD = _card(
    "어느 쪽에 손상이 보였나요?",
    ("part_only", "빠진 부품만 손상됐고 고정 자리는 멀쩡해요"),
    ("mount_damage", "부품이 붙어 있던 자리도 손상됐어요"),
    ("mount_only", "고정 자리만 손상됐어요"),
)
_REPLACEMENT_CARD = _card(
    "제품 안내에서 확인한 부품 교체 방식은 무엇인가요?",
    ("user_replaceable_part", "사용자가 직접 홈에 끼워 교체하는 방식이에요"),
    ("user_fastened_part", "사용자가 겉에 보이는 나사로 고정해 교체하는 방식이에요"),
    ("specialist_part", "전문가가 교체해야 하는 제품이에요"),
)

_LEAK_POINT_CARD = _card(
    "이미 보신 범위에서 물이 처음 새는 곳은 어디였나요?",
    (
        "at_joint",
        "두 부분이 만나는 이음새였어요",
    ),
    (
        "away_from_joint",
        "이음새에서 떨어진 본체 쪽이었어요",
    ),
    (
        "multiple_points",
        "여러 곳에서 동시에 샜어요",
    ),
)

_MOUNT_CARD = _card(
    "이미 보신 고정 부분에 들뜸이나 파손이 있었나요?",
    ("visible_mount_damage", "고정 부분이 들떠 있거나 깨져 있었어요"),
    ("no_visible_mount_damage", "겉으로 보이는 들뜸이나 파손은 없었어요"),
)
_CONTACT_CARD = _card(
    "바닥에 닿는 부분은 문 밑면 전체인가요, 한쪽 모서리인가요?",
    ("whole_bottom", "문 밑면 대부분이 닿아요"), ("handle_side", "손잡이 쪽 아래 모서리만 닿아요"),
    ("opposite_side", "손잡이 반대쪽 아래 모서리만 닿아요"),
)
_FLOW_CARD = _card(
    "물이 빠지는 정도는 어땠나요?",
    ("slow_flow", "천천히라도 물이 빠졌어요"), ("blocked_flow", "고인 물이 전혀 빠지지 않았어요"),
    ("backflow", "물이 거꾸로 올라왔어요"),
)
_VISIBLE_CARD = _card(
    "배수구 입구를 가리는 이물질이 보였나요?",
    ("visible_debris", "입구에 이물질이 보였어요"), ("clear_inlet", "입구를 가리는 것은 없었어요"),
)
_ONSET_CARD = _card(
    "증상은 처음에 어떻게 시작됐나요?",
    ("sudden", "갑자기 시작됐어요"), ("gradual", "조금씩 심해졌어요"),
)
_SCOPE_CARD = _card(
    "이미 사용해 본 다른 배수구도 비슷했나요?",
    ("one_fixture", "이곳만 그랬어요"), ("several_fixtures", "다른 곳에서도 같은 증상이 있었어요"),
)


@dataclass(frozen=True)
class Observations:
    """Facts about one issue. Questions are only used to suppress repeats."""

    text: str
    questions: tuple[str, ...] = ()

    @property
    def drainage(self) -> bool:
        return bool(DRAINAGE_SYMPTOM.search(self.text) or re.search(r"배수.{0,8}막|물.{0,12}느리", self.text))

    @property
    def leak(self) -> bool:
        return bool(_LEAK.search(_NO_LEAK.sub("", observed_text(self.text))))

    @property
    def contact(self) -> bool:
        return bool(not self.drainage and _CONTACT.search(self.text))

    @property
    def reported_components(self) -> list[str]:
        return [target.name for target in TARGETS if mentions_target(self.text, target) and self.names_target(target.name)]

    @property
    def panel_alignment(self) -> bool:
        return bool(_PANEL.search(self.text) and _SKEW.search(self.text))

    @property
    def guidance(self) -> str:
        if self.drainage and not self.leak:
            return ("물이 빠지는 속도와 입구에서 이미 보인 상태를 구분하세요. 물이 고인 사실만으로 "
                    "외부로 샌다고 판단하지 마세요. 입구의 모양, 부품 유무와 탈착 방식은 제품마다 다릅니다.")
        if self.contact:
            return ("닿는 위치와 증상이 시작된 시점, 눈에 보인 변화를 구분하세요. "
                    "간섭 위치만으로 고정 방식이나 특정 부품의 풀림을 단정하지 마세요.")
        if self.leak:
            return "물이 고인 곳과 새기 시작한 곳을 구분하세요. 배수가 느리다는 설명이 없으면 막힘을 가정하지 마세요."
        if self.panel_alignment:
            return ("기울어진 방향만으로 부품 위치나 고장 원인을 추정하지 않는다. 이미 보인 손상이나 "
                    "사용 중 간섭처럼 조치가 달라지는 사실만 묻는다.")
        if _DETACHED.search(self.text):
            if self.part_replacement_confirmed:
                return ("손상은 빠진 부품에 한정되고 고정 자리가 온전하며 사용자 교체 방식이 확인됐다. "
                        "다른 안전 문제가 없으면 해당 방식의 부품 교체(replace)를 우선 검토한다. "
                        "이전 부품 재고정, 다른 결합 방식이나 내부 부품을 가정하지 않는다.")
            return ("빠진 부품과 고정 자리의 손상을 구분한다. 손상된 부품을 다시 고정하지 않는다. "
                    "고정 자리가 온전하면 사용자 교체 가능 여부를 판단한다. 파손만으로 전문 작업을 단정하지 않는다. "
                    "재질이나 내부 구조를 가정하지 말고 이미 보인 상태만 묻는다.")
        return ""

    def compatible(self, text: str) -> bool:
        if self.drainage and not self.leak and _LEAK.search(text):
            return False
        if self.leak and not self.drainage and _DRAIN_PROBLEM.search(text):
            return False
        if self.contact and not (self.drainage or self.leak) and (_LEAK.search(text) or DRAINAGE_SYMPTOM.search(text)):
            return False
        return self.supports_parts(text)

    def supports_parts(self, text: str) -> bool:
        if _DETACHED.search(self.text) and re.search(r"찢어|찢긴", text) and not re.search(r"찢|원단|시트|필름", self.text):
            return False
        if self.damaged_attachment:
            if self.mount_intact and re.search(r"고정\s*(?:자리|부위).{0,6}(?:손상됐|파손됐|깨졌)", text):
                return False
            for clause in re.split(r"[.!?\n]", text):
                if re.search(r"적용되지 않|중단|시작하지|사용하지", clause):
                    continue
                if any(part in clause and part not in self.text for part in ("나사", "볼트", "스프링", "래치", "클립")):
                    return False
        for part in _STRUCTURES:
            if part.search(text):
                matches = list(part.finditer(self.text))
                if not matches or _ABSENT.match(self.text[matches[-1].end():]):
                    return False
        return True

    def names_target(self, name: str) -> bool:
        """A proposed repair site must be grounded in the report, not just a suspected cause."""
        observed = compact(observed_text(self.text))
        for alias in target_identity(name).names:
            key = compact(alias)
            if key and key in observed and not _ABSENT.match(observed.rsplit(key, 1)[1]):
                return True
        return False

    def supports_inspection(self, text: str) -> bool:
        if not _component_sides(text).issubset(_component_sides(self.text)):
            return False
        if requires_action(text) or not self.compatible(text):
            return False
        if self.drainage and not self.leak:
            for part in ("패킹", "고무링", "금속링", "스프링", "뚜껑", "플러그", "마개", "덮개"):
                if part in compact(text) and part not in compact(self.text):
                    return False
        return True

    def expert_context(self) -> tuple[str, str] | None:
        """A reason and a passive check when no user-serviceable scope is established."""
        if self.drainage and not self.leak:
            return ("겉으로 보이는 상태만으로는 물길이 좁아진 지점을 알기 어렵습니다. 배수구 입구와 그 아래 배수 경로를 구분해 점검해야 합니다.",
                    "물을 더 붓지 말고, 물이 고였던 위치와 빠지는 속도가 언제부터 달라졌는지 알려 주세요.")
        if self.contact:
            return ("닿는 위치만으로는 고정부가 움직인 것인지 표면이 변형된 것인지 구분하기 어렵습니다. 고정 상태와 틈새를 함께 점검해야 합니다.",
                    "억지로 움직이지 말고, 이미 보인 마찰 자국의 위치와 틈이 달라진 시점을 기록해 주세요.")
        if self.panel_alignment:
            return ("기울어진 방향만으로는 고정 부분의 손상과 문짝이나 틀의 변형을 구분하기 어렵습니다. "
                    "전문가에게 고정 상태와 틈새를 함께 점검해 달라고 요청하세요.",
                    "이미 보인 틈과 손상 위치를 기록해 주세요. 고정 부분이 들떴거나 문짝이 빠질 듯하면 사용을 멈추세요.")
        return None

    def accepts_source(self, text: str) -> bool:
        if not self.compatible(text):
            return False
        subjects = [pattern for pattern in _SUBJECTS if pattern.search(self.text)]
        if subjects and not any(pattern.search(text) for pattern in subjects):
            return False
        if self.drainage and not self.leak:
            return bool(_DRAIN_PROBLEM.search(text) or re.search(r"배수|물\s*빠짐", text))
        if self.leak:
            return bool(_LEAK.search(text) or re.search(r"물샘|물방울", text))
        if self.contact:
            return bool(_CONTACT.search(text) or re.search(r"처짐|처진|뒤틀림|수평", text))
        return bool(subjects or any(term in text for term in HOUSEHOLD_FIXTURE.findall(self.text) if len(term) > 1))

    def accepts_question(self, question: str) -> bool:
        if len(question) > 100 or not self.supports_inspection(question) or any(repeated_question(question, old) for old in self.questions):
            return False
        if question.count("?") > 1 or re.search(r"(?:며|고|면)[, ]+.*(?:언제|어디|얼마나|몇\s*개)", question):
            return False
        if self.panel_alignment and (_TILT_DIRECTION.search(question) or re.search(r"어느\s*(?:쪽|방향)으로[?？]?$", question)):
            return False
        if any(p.search(question) and p.search(self.text) for p in (_MOUNT_STATE, _GAP_PROFILE)):
            return False
        if self.leak and _POSITION_KNOWN.search(self.text) and _POSITION_QUESTION.search(question):
            return False
        if self.drainage and _FLOW_STATE.search(question) and self.flow_known:
            return False
        if self.contact and _CONTACT_POSITION.search(question) and _CONTACT_POSITION.search(self.text):
            return False
        return not any(pattern.search(question) and pattern.search(self.text)
                       for pattern in (_ONSET, _USE, _FREQUENCY, _SCOPE))

    @property
    def flow_known(self) -> bool:
        return bool(_FLOW_SLOW.search(self.text) or _FLOW_STOP.search(self.text) or "역류" in self.text
                    or any(_FLOW_STATE.search(q) for q in self.questions))

    def accepts_option(self, label: str) -> bool:
        if label in {option["label"] for option in _REPLACEMENT_CARD["options"] if option["value"] != "unknown"}:
            return self.unresolved_observation() == _REPLACEMENT_CARD
        if self.panel_alignment and (_TILT_DIRECTION.search(label) or re.fullmatch(
                r"(?:왼쪽|오른쪽|좌측|우측)(?:으로|입니다|이에요|이요)?[.!]?", label.strip())):
            return False
        if re.search(r"[(（].{0,40}(?:인\s*경우|진\s*경우|의심|가능성|추정|원인).{0,10}[)）]", label):
            return False
        if not self.supports_inspection(label):
            return False
        if self.drainage:
            if not self.leak and (re.search(r"누수|새(?:어|는|요)|바닥.{0,12}고이", label)
                                  or re.search(r"물(?:만|이)?\s*(?:내려가|빠지)고\s*있", label)):
                return False
            if re.search(r"정상적으로\s*(?:빠|내려)|잘\s*(?:빠져|내려가)", label):
                return False
            if _FLOW_SLOW.search(self.text) and _FLOW_STOP.search(label):
                return False
            if _FLOW_STOP.search(self.text) and _FLOW_SLOW.search(label):
                return False
        if self.contact and _CONTACT_POSITION.search(self.text) and _CONTACT_POSITION.search(label):
            return False
        return True

    @property
    def damaged_attachment(self) -> bool:
        observed = observed_text(self.text)

        return bool(
            _DETACHED.search(observed)
            and re.search(
                r"(?:부러|찢어|깨|갈라)"
                r"(?:졌|진(?:(?!없|않|안\s*보).){0,14}(?:보였|보여|발견|있었))"
                r"|(?:파손|손상)(?:됐|되었|된\s*부분이\s*보|이\s*보|이?\s*있|[.!]?(?:$|\n))",
                observed,
            )
        )

    @property
    def mount_damaged(self) -> bool:
        return bool(re.search(r"(?:고정\s*(?:자리|부위)|붙어\s*있던\s*자리)(?:도|만|가|가\s*함께)?\s*"
                              r"(?:손상됐|파손됐|깨졌|갈라졌|부러졌)", self.text))

    @property
    def replacement_blocked(self) -> bool:
        return self.mount_damaged or bool(re.search(r"전문가(?:가|만)\s*교체해야|전문가\s*교체\s*전용", self.text))

    @property
    def mount_intact(self) -> bool:
        return bool(re.search(r"(?:고정\s*(?:자리|부위)|붙어 있던 자리).{0,6}(?:멀쩡|정상|온전|손상.{0,2}없)", self.text))

    @property
    def part_replacement_confirmed(self) -> bool:
        return bool(self.damaged_attachment and self.mount_intact and not self.replacement_blocked
                    and not re.search(r"교체형.{0,5}(?:아니|아닌|모르)|교체.{0,6}(?:불가|없|모르|못)", self.text)
                    and re.search(r"사용자.{0,23}교체(?:하는 방식|할 수 있|가 가능)|직접\s*교체할\s*수\s*있|교체형", self.text))

    def replacement_detail(self, detail: str, target: str) -> str:
        """Drop only a redundant removal of the exact part already reported detached."""
        if not self.part_replacement_confirmed or not self.names_target(target):
            return detail
        name = re.escape(target)
        return re.sub(rf"^(?:파손된|손상된|기존)\s*{name}(?:을|를)\s*(?:제거|분리)하고,?\s*(?=새\s*{name})", "", detail)

    def unresolved_observation(self) -> dict | None:
        if lighting_subject(self.text):
            return None

        if (
            self.drainage
            and not self.leak
            and not self.flow_known
            and not _VISIBLE.search(self.text)
        ):
            return _FLOW_CARD

        if self.leak:
            if not (
                _POSITION_KNOWN.search(self.text)
                or re.search(
                    r"이음새|바닥|끝부분|틈새|여러 곳",
                    self.text,
                )
            ):
                return _LEAK_POINT_CARD

        elif (
            not self.contact
            and not self.drainage
            and _DETACHED.search(self.text)
        ):
            if self.damaged_attachment and not self.replacement_blocked:
                if not self.mount_intact:
                    return _DAMAGE_CARD
                if not self.part_replacement_confirmed:
                    return _REPLACEMENT_CARD
            if not (
                _FIXING_KNOWN.search(self.text)
                or re.search(
                    r"물(?:이|은|도)?\s*빠|수압|온도|밝기|성능|"
                    r"소리|전압|페인트|도장|벽지",
                    self.text,
                )
            ):
                return _ATTACHMENT_CARD

        return None

    def next_card(self, *, general: bool = False) -> dict | None:
        candidates = []

        if (
            (card := self.unresolved_observation())
            and card is not _FLOW_CARD
        ):
            candidates.append(card)
        if self.panel_alignment and not (self.leak or self.drainage or _DETACHED.search(self.text)):
            if not (_MOUNT_STATE.search(self.text) or _FIXING_KNOWN.search(self.text)):
                candidates.append(_MOUNT_CARD)
        if self.contact:
            if re.search(r"문|경첩", self.text) and "바닥" in self.text:
                candidates.append(_CONTACT_CARD)
            candidates.append(_ONSET_CARD)
        if self.drainage and not self.leak:
            if not self.flow_known:
                candidates.append(_FLOW_CARD)
            if not _VISIBLE.search(self.text):
                candidates.append(_VISIBLE_CARD)
            if not _SCOPE.search(self.text) and re.search(r"입구를 가리는 것은 없|이물질.{0,6}없|입구.{0,8}깨끗", self.text):
                candidates.append(_SCOPE_CARD)
        if self.questions and len(self.questions) < 3 and (self.contact or self.drainage):
            candidates.append(_ONSET_CARD)
        if self.panel_alignment and not (self.contact or self.drainage or self.leak):
            general = False
        if general and not self.questions:
            candidates.append(_TIMING_CARD)
        elif general and len(self.questions) == 1 and not (self.contact or self.drainage):
            candidates.append(_ONSET_CARD)
        return next((card for card in candidates if self.accepts_question(card["question"])), None)


def generic_question(card):
    return bool(card and card.get("question") in (
        _TIMING_CARD["question"], _ONSET_CARD["question"]
    ))


def distinct_details(items: list[str], *, previous: tuple[str, ...] = ()) -> list[str]:
    """Deduplicate narrative fields only. Never trim instructions or safety conditions."""
    seen = [compact(text) for text in previous]
    result = []
    for text in items:
        key = compact(text)
        if not key or any(key == old or (
            len(key) >= 18 and _CONTRAST.findall(key) == _CONTRAST.findall(old)
            and SequenceMatcher(None, key, old).ratio() >= .92
        ) for old in seen):
            continue
        seen.append(key)
        result.append(text)
    return result


def standalone_report(text: str) -> bool:
    if _CONTINUATION.search(text):
        return False
    return light_failure(text) or (reports_symptom(text) and bool(
        HOUSEHOLD_FIXTURE.search(text) or lighting_subject(text) or PHYSICAL_FAULT.search(text)
    ))


def active_repair_turns(
    turns: list[str], selection: SelectedOption | None, choice_labels: frozenset[str],
) -> list[str]:
    """Bound diagnosis to the latest standalone report, even on later choice turns."""
    labels = choice_labels
    if selection and selection.flow == "repair":
        labels = labels.union(selection.prior_values[1::2])
    last = len(turns) - (2 if selection else 1)
    for i in range(last, 0, -1):
        text = turns[i].strip()
        if text not in labels and standalone_report(text):
            return turns[i:]
    return turns


def _meaning(question: str, label: str) -> str:
    if _FLOW_STATE.search(question):
        if _FLOW_STOP.search(label) and re.search(r"안|않|막", label):
            return "stopped"
        if _FLOW_SLOW.search(label):
            return "slow"
    if _CONTACT_POSITION.search(question):
        side = re.search(r"(손잡이|경첩|힌지)\s*(?:쪽|측|편)", label)
        if side and not re.search(r"아니|않|반대", label):
            return side[1].replace("힌지", "경첩")
    if _TIMING.search(question) and re.search(r"사용|작동|쓸", label):
        if _IDLE.search(label):
            return "idle"
        if re.search(r"때만|시만|중에만|할\s*때", label):
            return "active"
    key = compact(_FILLER.sub("", label))
    key = re.sub(r"왼편|좌측", "왼", key)
    key = re.sub(r"오른편|우측", "오른", key)
    key = re.sub(r"하단|밑", "아래", key)
    key = re.sub(r"전부|모두|전체적으로", "전체", key)
    key = re.sub(r"점차|조금씩|서서히", "점점", key)
    key = re.sub(r"상단", "위", key)
    key = re.sub(r"켜지지않(?:아요|음|습니다)|안켜(?:져요|짐|집니다)", "안켜짐", key)
    return key or compact(label)


def distinct_options(question: str, options: list[dict[str, str]], limit: int) -> list[dict[str, str]]:
    accepted = []
    signatures = set()
    unknown = None
    for option in options:
        label, value = option["label"], option["value"]
        if value == "unknown" or (not value.endswith("_unknown") and _UNKNOWN.search(label)):
            unknown = unknown or {"value": "unknown", "label": label}
            continue
        key = _meaning(question, label)
        if not key or any(item["value"] == value for item in accepted):
            continue
        if any(key == old or (_CONTRAST.findall(key) == _CONTRAST.findall(old)
                             and SequenceMatcher(None, key, old).ratio() >= 0.86) for old in signatures):
            continue
        signatures.add(key)
        accepted.append(option)
    if len(accepted) < 2:
        return []
    return accepted[:limit - int(unknown is not None)] + ([unknown] if unknown else [])


def insufficient(description: str) -> bool:
    primary = description.split("사용자 설명:", 1)[-1]
    return reports_symptom(primary) and not _DETAIL.search(compact(primary))


def _question_key(text: str) -> str:
    # Compare the observation being requested, ignoring politeness and spacing.
    text = re.sub(r"[^가-힣a-z0-9]", "", compact(text))
    return re.sub(r"(?:하셨나요|하신가요|인가요|입니까|었나요|았나요|나요|까요|세요|어요|아요)$", "", text)


def repeats_answer(question: str, options: list[dict], answers: tuple[str, ...]) -> bool:
    # A question can repeat the ANSWER to a differently worded question.
    # Only strip generic yes/no endings. A more specific follow-up keeps its new detail.
    subject = re.sub(r"(?:(?:에|에서|이|가|은|는)?(?:문제|이상|증상)(?:이|가)?있|맞|있)?$", "",
                     _question_key(question))
    for answer in answers:
        key = _question_key(answer)
        if len(key) >= 3 and (subject == key or any(
            option["value"] != "unknown" and _meaning(question, option["label"]) == _meaning(question, answer)
            for option in options
        )):
            return True
    return False


def focused_card_ok(
    question: str, options: list[dict], previous: tuple[str, ...], answers: tuple[str, ...] = (),
) -> bool:
    """Called AFTER the channel's own safety and observation checks."""
    return bool(question.endswith("?") and not generic_question({"question": question})
                and not repeats_answer(question, options, answers)
                and not any(repeated_question(question, old) for old in previous)
                and sum(option["value"] == "unknown" for option in options) == 1
                and len(distinct_options(question, options, 5)) == len(options) >= 3)


def focus_context(description: str, purpose: str | None, observations: list[str],
                  history: tuple[str, ...], *, safety: bool = False) -> dict:
    from app.as_analysis.request_scope import goal_hint, original_request, requested_goal
    instruction = goal_hint(description, history)
    if purpose == "replace" and requested_goal(description) == "local_repair":
        purpose = "diagnose"
    return {"description": original_request(description), "purpose": purpose, "observations": observations,
            **({"requested_action": instruction} if instruction else {}),
            "avoid_questions": list(history[::2]), "previous_answers": list(history[1::2]),
            "answer": history[-1] if history else None, "safety_question": safety}


def repeated_question(question: str, previous: str) -> bool:
    first, second = _question_key(question), _question_key(previous)
    return bool(first and second and (first == second or SequenceMatcher(None, first, second).ratio() >= .86
                or any(pattern.search(first) and pattern.search(second) for pattern in _FACETS)))
