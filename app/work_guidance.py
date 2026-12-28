import re
from typing import Literal

SafetyRisk = Literal["electrical", "gas", "structural"]

WORK_REQUEST = re.compile(
    r"수리|교체(?!\s*형)|설치|시공|고장|누수|점검|물(?:이|도)?\s*(?:새|샙|떨어|흘러|샘)"
    r"|안\s*(?:켜|들어|되|올라)|켜지지|깜빡|점멸|처졌|기울|흔들|헐거|작동하지"
    r"|(?:탄|타는)\s*냄새|스파크|감전|배선|균열|금이\s*갔|갈라졌"
    r"|끌(?:려|리)|안\s*내려가|막혔|고였"
)
LEAK_SYMPTOM = re.compile(r"누수|물(?:이|도)?\s*(?:새|샙|샘|떨어|흘러)|물방울(?:이)?\s*맺")
_SIGN = (r"가스\s*(?:냄새|누출)|(?:탄|타는)\s*냄새|스파크|불꽃|연기|과열|감전|침수|(?:대량\s*)?누수|물기|"
         r"곰팡이|젖은\s*흔적|파손|변형|균열|전기\s*기구")
_DENIAL = re.compile(
    rf"(?:{_SIGN})(?:\s*(?:이나|나|와|과|,|·)\s*(?:{_SIGN}))*\s*(?:은|는|가|이|도)?\s*(?:전혀\s*)?"
    r"(?:없(?:습니다|어요|었어요|었습니다|었고|지만|으며|고|음|다|어)?|"
    r"(?:나지|보이지|발생하지)\s*않(?:습니다|아요|았어요|았고|았지만|고|음|다)|안\s*(?:나요|납니다|나고|났어요))"
    r"(?=$|[\s.,!?。])"
)


def observed_text(text: str) -> str:
    """Mask explicit, local denials only when interpreting a user's observations."""
    return _DENIAL.sub(lambda match: "가스 " if "가스" in match[0] else " ", text)


_ELECTRICAL = re.compile(r"전구|전등|등기구|조명|전기|전선|배선|스위치|콘센트|차단기|분전반|스파크|감전")
_GAS = re.compile(r"(?:가스|LPG|LNG).{0,25}(?:냄새|누출|샘|새|누설|수리|배관|분해|밸브)", re.I)
_STRUCTURAL = re.compile(
    r"(?:내력벽|기둥|천장|구조물|보|벽체|벽)(?:을|이|에|에서|은|\s).{0,22}"
    r"(?:무너|붕괴|균열|금이|갈라|처졌|내려앉|절단|철거|들어\s*올)"
)

SAFETY_PROMPTS: dict[SafetyRisk, str] = {
    "electrical": (
        "전기 설비 이상입니다. 다른 조명도 이미 같은 증상이 있는지 등 현재 상태를 관찰할 수 있습니다. "
        "문제 설비의 사용 중단 및 전기 전문가 점검을 안내하세요. 다시 켜 보기, 전기기기 연결 시험, "
        "등기구·스위치·분전반 분해, 배선·활선 작업을 안내하지 마세요."
    ),
    "gas": (
        "가스 설비 위험입니다. 누출이 의심되면 스위치·불꽃을 피하고 안전한 곳에서 신고하도록 안내하세요. "
        "누출 부위 탐색, 분해, 수리 방법 대신 사용 중단과 전문가 점검을 우선하세요."
    ),
    "structural": (
        "구조 안전 위험입니다. 증상에 따라 접근 제한, 대피 및 구조 전문가 점검을 우선하세요. "
        "직접 구조재를 철거하거나 지지·보강하는 절차를 안내하지 마세요."
    ),
}
SAFETY_NOTICES: dict[SafetyRisk, str] = {
    "electrical": "증상이 있는 전기 설비는 사용을 중단하세요. 탄 냄새나 스파크가 있으면 접근하지 말고 전기 전문가에게 점검을 맡기세요.",
    "gas": "가스 누출이 의심되면 전기 스위치와 불꽃을 피하고 안전한 곳에서 긴급 신고를 하세요.",
    "structural": "구조 변형이나 붕괴가 의심되면 해당 공간의 접근을 피하고 구조 전문가에게 점검을 맡기세요.",
}

_RISK_ACTIONS: dict[SafetyRisk, re.Pattern[str]] = {
    "electrical": re.compile(
        r"(?:등기구|스위치|콘센트|분전반|차단기).{0,16}(?:분해|뜯|열어|열고|벗기)"
        r"|(?:전선|배선).{0,16}(?:연결|묶|절단|자르|벗기|교체|빼|분리)"
        r"|콘센트.{0,30}(?:연결해|연결하|꽂아|꽂고)"
        r"|(?:스위치|전등|전원|차단기).{0,16}(?:다시\s*켜|반복.{0,8}(?:켜|누르)|눌러\s*보)"
        r"|스위치.{0,16}누르(?:는|며|면|고)"
    ),
    "gas": re.compile(
        r"가스.{0,16}(?:분해|뜯|배관을\s*교체|부위를\s*수리|연결부를\s*조)"
        r"|(?:라이터|불꽃|전기\s*스위치).{0,14}(?:켜|켜서|사용해|작동시켜)"
    ),
    "structural": re.compile(
        r"(?:벽체|벽|기둥|보|구조재|천장).{0,20}(?:철거해|절단해|잘라|받쳐|뚫어|들어\s*올려)"
    ),
}
_SAFETY_QUALIFIER = re.compile(r"지\s*(?:마|말)|피하|금지|전문가(?:에게|만)|기술자(?:에게|만)")
_INVASIVE_INSPECTION = re.compile(
    r"(?:변기|싱크대|싱크|본체|물탱크|수조|배관|문짝|밸브|설비).{0,18}"
    r"(?:들어\s*올|들어내|들어\s*낸|탈거|분해|분리해|분리하고|뜯어|철거|잘라|절단)"
    r"|실리콘.{0,10}(?:덧바|바르|마감해|막아)"
    r"|(?:배관|밸브|연결부|호스).{0,18}(?:조여|조이면|눌러|누르거나)"
    r"|손으로\s*(?:누르|당기|잡아\s*당겨)|(?:직접\s*)?터치해|손잡이를\s*잡아\s*당겨"
)
_KEEP_FAULTY_POWER_ON = re.compile(r"(?:전원|전등|스위치|전기|차단기).{0,18}(?:끄지\s*마|끄면\s*안|계속\s*켜)")


def safety_risk(question: str) -> SafetyRisk | None:
    if _GAS.search(question):
        return "gas"
    if _STRUCTURAL.search(question):
        return "structural"
    if _ELECTRICAL.search(question) and WORK_REQUEST.search(question):
        return "electrical"
    return None


def unsafe_guidance(text: str, risk: SafetyRisk) -> bool:
    return (risk == "electrical" and bool(_KEEP_FAULTY_POWER_ON.search(text))) or _unqualified_action(
        text, _RISK_ACTIONS[risk],
    )


def invasive_inspection(text: str) -> bool:
    return _unqualified_action(text, _INVASIVE_INSPECTION)


def _unqualified_action(text: str, actions: re.Pattern[str]) -> bool:
    for action in actions.finditer(text):
        if not _SAFETY_QUALIFIER.search(text[max(0, action.start() - 18):action.end() + 30]):
            return True
    return False
