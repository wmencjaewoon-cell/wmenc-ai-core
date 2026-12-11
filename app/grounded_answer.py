import re

from app.chat_intent import COMPANY_NAME, COMPANY_TOPIC, Question
from app.citations import CitationFilter
from app.schemas import ChatMessage
from app.search_query import normalize_query
from app.work_guidance import SAFETY_NOTICES, invasive_inspection, unsafe_guidance

_BOUNDARY = re.compile(r"\n|(?<!\d)[.!?](?=[ \t]+[^\s])")
_EVIDENCE_LINE = re.compile(r"\s*\[\[([1-9]\d{0,3})\]\]\s*")
_EVIDENCE_MARKER = re.compile(r"\[\[\s*\d{1,8}\s*\]\]")
_MARKUP = re.compile(r"([\\`*_[\]{}<>!])")
_COMPANY_SUBJECT = re.compile(r"저희(?:는|가|의)|당사(?:는|가|의)|우리\s*회사|회사(?:는|가|에서)|자사")
_INTERNAL_BASIS = re.compile(
    r"(?:내부|사내)\s*(?:정보|자료|기록|데이터|지침|시스템).{0,15}"
    r"(?:기준|따르|조회했|확인한|확인했|확인됩)"
)
_UNVERIFIED_INTERNAL_LOOKUP = re.compile(
    r"(?:사내|내부)\s*(?:정보|자료|기록|데이터|시스템)(?:에(?:서|는)?|을|를).{0,45}(?:조회|검색|확인)"
)
_NO_INTERNAL_ACCESS = re.compile(r"(?:조회|검색|확인)(?:을|를)?\s*(?:할\s*)?수\s*없|제공되지|접근할\s*수\s*없")
_LIMITATION = re.compile(
    r"(?:확인|단정|답변|안내|알)\s*(?:드릴\s*)?(?:할\s*)?수\s*없|확인(?:이)?\s*필요"
    r"|(?:자료|정보|근거).{0,18}(?:없|제공되지)|(?:여부|가능한지).{0,18}(?:문의|확인)"
    r"|확인되지\s*않|확인하지\s*못|알\s*수\s*있(?:을|는)\s*자료"
    r"|공식\s*(?:채널|홈페이지|문의처).{0,14}(?:문의|확인)"
)
_GENERAL_CONTEXT = re.compile(r"일반적으로|일반적인\s*(?:업체|제작|의뢰)|통상")
_CONTACT = re.compile(
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}"
    r"|(?<!\d)(?:\+82[\s.-]*|0)(?:1[016789]|2|[3-6]\d|70)[\s.-]*\d{3,4}[\s.-]*\d{4}(?!\d)"
    r"|\b1[568]\d{2}[\s.-]*\d{4}\b",
    re.IGNORECASE,
)
_CONTACT_HEADING = re.compile(r"^\s*(?:[^\w\s]+\s*)?(?:연락처|문의처|고객\s*센터)\s*[:：]?\s*$")
_MISSING_IMAGES = re.compile(
    r"(?:이미지|사진|카드).{0,28}(?:제공(?:되지|되지도|할\s*수)\s*않|찾지\s*못|없습니다|없어요|없음)"
)
_TREND_ASSERTION = re.compile(
    r"(?:최근|요즘|올해).{0,80}(?:트렌드|유행|증가|대세|주류|인기|선호)"
    r"|인기(?:입니다|를\s*끌|[.\s]*$)|주목받(?:고|는)|(?:트렌드|유행)입니다|유행하고\s*있|부상\s*중"
)
_UNVERIFIED_DEFAULT = re.compile(
    r"기본값(?:은|이|으로)|기본\s*(?:인코딩|규격)(?:은|이|으로)|기본(?:으로|적으로).{0,26}(?:인코딩|규격|사용|설정)"
    r"|(?:UTF\s*[- ]?\s*8|ASCII|CP949)\s*\(\s*기본(?:값)?\s*\)|(?:UTF\s*[- ]?\s*8|ASCII|CP949).{0,15}(?:기본값|기본\s*인코딩)",
    re.IGNORECASE,
)
_DIAGNOSIS_ASSERTION = re.compile(
    r"(?:주로|대체로|일반적으로|가장\s*흔).{0,110}(?:때문|원인|고장|누수|발생|가능성이\s*높)"
)
_CONDITIONAL_OBSERVATION = re.compile(r"다면|때만|경우라면|시에만|이때만")
_DIRECTIONS = (
    (re.compile(r"앞쪽|전면"), re.compile(r"뒤쪽|후면")),
    (re.compile(r"왼쪽|좌측"), re.compile(r"오른쪽|우측")),
    (re.compile(r"안쪽|내부"), re.compile(r"바깥쪽|밖에서|외부")),
)
_CONTACT_CALL = re.compile(r"(?:연락|전화|신고|고객\s*센터).{0,22}(?<!\d)\d{3,4}(?!\d)")
_REPEATED_LINE_PREFIX = re.compile(r"^\s*(?:\d+[.)]\s*|[-–•>]\s*)")
_QUANTITY = r"\d+(?:[.,]\d+)*(?:\s*/\s*\d+)?"
_PRECISE_VALUE = re.compile(
    rf"(?<![0-9a-z.,]){_QUANTITY}(?:\s*(?:~|～|–|—|-|에서)\s*{_QUANTITY})?\s*"
    r"(?:만원|천원|원|달러|시간|개월|주일|년|분|초|인치|밀리미터|센티미터|밀리리터|리터"
    r"|미터|킬로그램|와트|볼트|암페어|mm|cm|kg|mL|kW|V|W|m|L|A|Ω|[\"″]"
    r"|개(?=(?:의)?\s*(?:나사|핀|볼트|구멍|너트|렌치)))(?![a-zA-Z])",
    re.IGNORECASE,
)
_MAX_REFERENCES = 4


def _quantities(text: str) -> set[str]:
    return {re.sub(r"\s+|,", "", value.group().casefold())
            for value in _PRECISE_VALUE.finditer(normalize_query(text))}


class GroundedAnswer:
    """Render model text while attaching source numbers only to actual search excerpts."""

    def __init__(
        self, question: Question, messages: list[ChatMessage], excerpts: dict[int, str], *,
        check_references: bool, image_count: int, web_attempted: bool, freshness_notice: str = "",
        calculated_answer: str = "",
        reference_heading: str = "웹 검색 요약에서 확인한 내용",
    ) -> None:
        self._question = question
        self._excerpts = excerpts
        self._check_references = check_references
        self._image_count = image_count
        self._check_quantities = (
            question.work or question.needs_facts or question.company or question.intent == "appearance" or bool(excerpts)
        )
        user_text = " ".join(message.content for message in messages if message.role == "user")
        self._provided_values = _quantities(user_text + " " + calculated_answer)
        self._provided_contacts = set(_CONTACT.findall(normalize_query(user_text).casefold()))
        self._unreported_directions = [
            opposite for pair in _DIRECTIONS for stated, opposite in (pair, tuple(reversed(pair)))
            if stated.search(question.text) and not opposite.search(question.text)
        ] if question.intent == "symptom" else []
        self._emitted_sources: set[int] = set()
        self._work_statements: set[str] = set()
        self._notice = SAFETY_NOTICES[question.risk] if question.risk else freshness_notice
        if not self._notice and web_attempted and question.needs_facts and not excerpts and not question.visual:
            self._notice = "이 요청의 공식 자료나 최신 정보를 확인할 수 있는 웹 검색 근거를 확보하지 못했습니다."
        self._has_text = False
        self._pending = ""
        self._display: list[str] = []
        self._reference_heading = reference_heading

    @property
    def display_answer(self) -> str:
        return "".join(self._display).strip()

    def feed(self, content: str, *, final: bool = False) -> str:
        self._pending += content
        parts = []
        start = 0
        for boundary in _BOUNDARY.finditer(self._pending):
            end = boundary.end()
            parts.append(self._render(self._pending[start:end]))
            start = end
        self._pending = self._pending[start:]
        if final:
            parts.append(self._render(self._pending))
            self._pending = ""
            if not self._has_text:
                fallback = []
                if self._question.company:
                    fallback.append("이 문의를 확인할 수 있는 우명건축 자료가 제공되지 않았습니다.")
                else:
                    if self._notice:
                        fallback.append(self._notice + "\n\n")
                    fallback.append("확인 가능한 범위에서 답변을 정리하기 어렵습니다. 상황이나 확인할 자료를 조금 더 알려 주세요.")
                self._display.extend(fallback)
                parts.extend(fallback)
        return "".join(parts)

    def _render(self, text: str) -> str:
        reference = _EVIDENCE_LINE.fullmatch(text)
        if reference:
            return self._render_excerpt(int(reference.group(1)))
        text = _EVIDENCE_MARKER.sub("", text)
        plain = re.sub(r"[*_`#]", "", text)
        if self._unsupported(plain):
            return ""
        if self._check_references:
            text = CitationFilter([]).feed(text, final=True)
        if self._question.work:
            statement = normalize_query(_REPEATED_LINE_PREFIX.sub("", plain)).strip()
            if len(statement) >= 14:
                if statement in self._work_statements:
                    return ""
                self._work_statements.add(statement)
        if self._notice and not self._has_text and text.strip():
            text = self._notice + "\n\n" + text
        self._has_text |= bool(text.strip())
        self._display.append(text)
        return text

    def _unsupported(self, text: str) -> bool:
        if _INTERNAL_BASIS.search(text) and not _LIMITATION.search(text):
            return True
        if _UNVERIFIED_INTERNAL_LOOKUP.search(text) and not _NO_INTERNAL_ACCESS.search(text):
            return True
        company_named = COMPANY_NAME.search(text) or _COMPANY_SUBJECT.search(text)
        company = company_named or self._question.company
        if company and COMPANY_TOPIC.search(text) and not _LIMITATION.search(text):
            if company_named or not _GENERAL_CONTEXT.search(text):
                return True
        if (company or self._check_references or self._question.work) and (
            _CONTACT_HEADING.fullmatch(text) or set(_CONTACT.findall(text.casefold())) - self._provided_contacts
        ):
            return True
        if self._image_count and _MISSING_IMAGES.search(text):
            return True
        if self._check_references and _UNVERIFIED_DEFAULT.search(text) and not _LIMITATION.search(text):
            return True
        if (self._question.needs_facts and not self._excerpts and _TREND_ASSERTION.search(text)
                and not _LIMITATION.search(text)):
            return True
        risk = self._question.risk
        if risk is not None and (unsafe_guidance(text, risk) or _CONTACT_CALL.search(text)):
            return True
        if self._question.intent == "symptom":
            if invasive_inspection(text) or any(direction.search(text) for direction in self._unreported_directions):
                return True
            if _DIAGNOSIS_ASSERTION.search(text) and not _CONDITIONAL_OBSERVATION.search(text):
                return True
        return self._check_quantities and bool(_quantities(text) - self._provided_values)

    def _render_excerpt(self, source_id: int) -> str:
        if source_id not in self._excerpts or source_id in self._emitted_sources:
            return ""
        if len(self._emitted_sources) >= _MAX_REFERENCES:
            return ""
        heading = ""
        if not self._emitted_sources:
            if self._has_text:
                heading = "\n\n"
            elif self._notice:
                heading = self._notice + "\n\n"
                self._display.append(heading)
            heading += f"### {self._reference_heading}\n\n"
        self._emitted_sources.add(source_id)
        self._has_text = True
        quote = _MARKUP.sub(r"\\\1", self._excerpts[source_id])
        return f"{heading}- [{source_id}] {quote}\n"
