"""Shared observation-only questions. Keep polarity and location when comparing options."""

import re
from difflib import SequenceMatcher

from app.as_analysis.rules import light_failure, lighting_subject
from app.chat_intent import reports_symptom
from app.repair_followup import SelectedOption
from app.repair_safety import compact

HOUSEHOLD_FIXTURE = re.compile(
    r"변기|샤워|세면대|배수|수전|싱크|수도|배관|물탱크|문짝|방문|문틀|창문|손잡이|경첩|힌지"
    r"|가구|수납|선반|서랍|옷장|의자|바닥|마루|벽|타일|천장|보일러|전등|조명|전기|콘센트|가스|호스"
    r"|세탁기|냉장고"
)
_CONTINUATION = re.compile(
    r"^(?:(?:아까|앞서|방금|이전에)\s*(?:말|얘기|설명|문의|그\s)|정정|정확히는|아니요|해당|같은|그\s)"
    r"|여전히|아직도|교체했는데|바꿨는데"
)
_UNKNOWN = re.compile(r"모르|몰라|미확인|알\s*수\s*없|확인하지\s*못")
_FILLER = re.compile(r"쪽|부분|부위|주변|에서|입니다|이에요|같아요|물이\s*새요|누수|해요$|예요$")
_TIMING = re.compile(r"언제|시점|사용할\s*때|작동할\s*때|시기|빈도|얼마나\s*자주")
_IDLE = re.compile(r"사용하지|지\s*않을|안\s*(?:쓰|할)|평소|상시|항상|지속|계속")
_CONTRAST = re.compile(r"왼|오른|앞|뒤|위쪽|아래|안쪽|바깥|한쪽|양쪽|전체|일부|없|아니|안[돼되켜]|않|못|\d+")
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


def standalone_report(text: str) -> bool:
    if _CONTINUATION.search(text):
        return False
    return light_failure(text) or (reports_symptom(text) and bool(HOUSEHOLD_FIXTURE.search(text) or lighting_subject(text)))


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
    if _TIMING.search(question) and re.search(r"사용|작동|쓸", label):
        if _IDLE.search(label):
            return "idle"
        if re.search(r"때만|시만|중에만|할\s*때", label):
            return "active"
    key = compact(_FILLER.sub("", label))
    key = re.sub(r"왼편|좌측", "왼", key)
    key = re.sub(r"오른편|우측", "오른", key)
    key = re.sub(r"하단|밑", "아래", key)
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


def observation_card(description: str) -> dict | None:
    if not re.search(r"항상|가끔|종종|간헐|계속|지속|한\s*번|때만|반복", description):
        return _TIMING_CARD
    return None


def repeated_question(question: str, previous: str) -> bool:
    first, second = compact(question), compact(previous)
    return bool(first and second and (first == second or SequenceMatcher(None, first, second).ratio() >= .86
                or (_TIMING.search(first) and _TIMING.search(second))))
