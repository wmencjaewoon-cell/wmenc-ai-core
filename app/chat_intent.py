import re
from dataclasses import dataclass
from typing import Literal

from app.product_catalog import purchase_is_local, wants_purchase
from app.schemas import ChatMessage
from app.search_query import (
    explicit_web_search, local_only, normalize_query, requires_web_evidence, rule_search_intent,
)
from app.work_guidance import WORK_REQUEST, SafetyRisk, observed_text, safety_risk

Intent = Literal["conversation", "knowledge", "web", "product", "visual", "appearance", "design", "repair", "symptom"]

_VISUAL = re.compile(
    r"(?:사진|이미지|실물|모습|형태|모양|생김새|생겼|어떻게\s*생김).{0,32}"
    r"(?:보여|보려|볼\s*수|볼래|찾아|검색|알려|어때|보고\s*싶|부탁|필요|\?)"
    r"|생겼(?:어|나요|는지|습니까)|어떻게\s*생겨|(?:보여|볼래|보고\s*싶)[^.?!\n]{0,12}[.?!\s]*$"
    r"|\b(?:show me|images? of|photos? of|look like)\b",
    re.IGNORECASE,
)
_APPEARANCE = re.compile(r"실물|모양|형태|생김새|생겼|어떻게\s*생|look like", re.IGNORECASE)
_TOOL_NAMES = (
    (
        re.compile(r"(?:몽키|멍키)\s*(?:스패너|렌치)|(?:조절식|가변)\s*스패너"),
        "조절식 스패너 (adjustable wrench)", ("손잡이", "고정 턱", "이동 턱", "턱 간격 조절 나사"),
    ),
    (
        re.compile(r"육각\s*(?:렌치|키)|앨런\s*키"),
        "육각 키 (Allen key, hex key)", ("돌출된 육각 단면 봉", "나사 머리 안쪽 육각 홈에 삽입", "대표적 형태는 L자"),
    ),
    (re.compile(r"니퍼|측면\s*절단기"), "니퍼 (diagonal cutters)", ("두 손잡이", "회전축", "끝의 절단 날")),
    (re.compile(r"토크\s*렌치"), "토크 렌치 (torque wrench)", ("체결 토크 조절 또는 표시", "손잡이와 체결부")),
    (re.compile(r"수평계|수평기"), "수평계 (spirit level)", ("기포관", "수평·수직 확인")),
)
_DESIGN = re.compile(r"인테리어|공간\s*디자인|(?:모던|미니멀|빈티지).{0,12}(?:거실|주방|욕실)")
_NOT_VISUAL = re.compile(
    r"(?:사진|이미지)(?:은|는|를|을)?\s*(?:검색을?\s*)?(?:없이|빼고|제외|하지\s*(?:마|말))"
    r"|(?:코드|계산|표|텍스트|문장|번역|통계|출처|약관).{0,12}보여(?:\s*줘|\s*주세요)?[.!?\s]*$"
)
_REPAIR = re.compile(
    r"(?:교체|설치|수리|보수|시공|분리|조립|조정|조절|청소)\s*(?:방법|순서|과정|하는\s*(?:방법|법)|법|어떻게)"
    r"|어떻게.{0,14}(?:고쳐|고치|교체|분리)|직접\s*(?:수리|교체)"
)
DRAINAGE_SYMPTOM = re.compile(
    r"(?:배수|물\s*빠짐|물\s*내려감)(?:구|관)?(?:이|가|는|도)?\s*(?:잘\s*)?(?:불량|지연|장애|느[리려린]|막[힘혔]|안\s*[돼되됨])"
    r"|(?:물(?:이|도|은)?|배수).{0,14}(?:안\s*(?:내려[가갔]|빠[지져짐])|(?:내려가|빠지)지\s*않|"
    r"(?:천천히|느리게|조금씩)\s*(?:내려|빠)|고여|고였|고임|역류)"
    r"|(?:세면대|배수구|싱크대|변기|욕조|하수구).{0,10}막[힘혔혀]"
)
_SYMPTOM = re.compile(
    r"누수|물이?\s*(?:새|샙|떨어|흘러)|물방울|처졌|기울|헐거|흔들|안\s*(?:켜|들어|되|올라)"
    r"|켜지지|깜빡|점멸|작동하지|(?:탄|타는)\s*냄새|스파크|감전|균열|금이\s*갔|갈라졌|빠[졌졋짐]|떨어[졌졋짐]|분리[됐되됨]|탈락|막혔"
    r"|고장(?:났|이\s*났|나서|이에요|입니다|(?=\s|[.?!]|$))|망가졌|부러졌|파손됐"
    r"|문.{0,12}(?:끌려|끌리|끌림|걸려|걸림)|(?:물|배수).{0,18}(?:안\s*내려가|느리|고였)"
    r"|물(?:을|이|기|방울)?.{0,22}(?:맺혀|맺히)|수리\s*(?:해\s*(?:줘|주세요)|가\s*필요)"
)
PHYSICAL_FAULT = re.compile(
    r"구멍(?:이|가)?\s*(?:났|나서|생[겼겨])|찢어[졌져짐]|뜯어[졌져짐]|덜컹|삐걱|헐렁|들떠|들뜸|벌어졌|뒤틀렸|덜렁|빠지지\s*않|"
    r"(?:안\s*(?:닫[히혀힘]|열[리려림])|(?:열리|닫히)지\s*않)|작동(?:이|을)?\s*안\s*[돼되됨됌]"
)
_FOLLOW_UP = re.compile(
    r"^(?:그럼|그러면|그게|그건|아까|정정|추가로|아니[요, ]|예[,. ]|네[,. ])"
    r"|^(?:앞|뒤|왼|오른|안|바깥)쪽.{0,12}(?:이\s*아니|에서|이에요)"
    r"|(?:그|이|저)\s*(?:부분|지점|경우)|(?:물|스위치)를?\s*(?:내릴|켤)\s*때"
)
COMPANY_NAME = re.compile(r"우명\s*건축|\bWM\s*ARCHITECTURE\b", re.IGNORECASE)
COMPANY_TOPIC = re.compile(
    r"사업|시공|가구|제작|생산|제공|판매|취급|서비스|상품|제품|재고|면허|자격|가격|단가|견적|실적|납품|수주"
    r"|인증|보유|주소|연락처|고객\s*센터|이메일|지원|예약|담당자|내부\s*(?:정보|자료|기록|데이터)"
)
_COMPANY_QUESTION = re.compile(
    r"(?:너희|귀사|당사|회사(?:에서|가)|저희|여기서).{0,30}(?:" + COMPANY_TOPIC.pattern + r")"
)
_SOCIAL = re.compile(r"안녕|반가워|고마워|누구(?:야|세요|니)|인사해|잡담|추천|뭐\s*먹|기분")


@dataclass(frozen=True, slots=True)
class Question:
    text: str
    intent: Intent
    visual: bool
    risk: SafetyRisk | None
    company: bool
    needs_facts: bool
    web: bool | None
    tool_name: str | None
    tool_terms: tuple[str, ...]

    @property
    def work(self) -> bool:
        return self.risk is not None or self.intent in {"repair", "symptom"}


def reports_symptom(text: str) -> bool:
    observed = observed_text(text)
    return bool(_SYMPTOM.search(observed) or DRAINAGE_SYMPTOM.search(observed) or PHYSICAL_FAULT.search(observed))


def analyze_question(messages: list[ChatMessage]) -> Question:
    text = normalize_query(messages[-1].content)
    previous_turns = [message for message in messages[:-1] if message.role == "user"][-3:]
    follow_up = bool(previous_turns and _FOLLOW_UP.search(text))
    previous = " ".join(normalize_query(message.content) for message in previous_turns) if follow_up else ""
    context = f"{previous} {text}" if follow_up else text
    company = bool((COMPANY_NAME.search(context) and COMPANY_TOPIC.search(text)) or _COMPANY_QUESTION.search(text))
    risk = safety_risk(observed_text(text)) or (safety_risk(observed_text(context)) if follow_up else None)
    visual = bool(_VISUAL.search(text) and not _NOT_VISUAL.search(text))
    facts = requires_web_evidence(text)
    web = rule_search_intent(text)
    if _REPAIR.search(text):
        intent: Intent = "repair"
    elif risk or reports_symptom(context) or (follow_up and WORK_REQUEST.search(previous)):
        intent = "symptom"
    elif not (company or local_only(text) or purchase_is_local(text)) and wants_purchase(text):
        intent = "product"
    elif visual:
        intent = "appearance" if _APPEARANCE.search(text) else "design" if _DESIGN.search(text) else "visual"
    elif web is not False:
        intent = "web"
    else:
        intent = "conversation" if _SOCIAL.search(text) else "knowledge"

    tool_name, tool_terms = next(
        ((name, terms) for alias, name, terms in _TOOL_NAMES if visual and alias.search(text)),
        (None, ()),
    )
    if local_only(text) or company:
        web = False
    elif intent == "appearance" and tool_name and not risk:
        web = True
    elif (risk or visual) and not (explicit_web_search(text) or facts):
        web = False
    elif intent == "repair" and not follow_up and not risk:
        web = True
    return Question(text, intent, visual, risk, company, facts, web, tool_name, tool_terms)
