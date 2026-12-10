import re
import unicodedata
from urllib.parse import unquote

from app.errors import ApiError

MAX_QUERY_LENGTH = 160

_PRIVATE_QUERY = re.compile(
    r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}"
    r"|(?<!\d)(?:\+82[\s.-]*(?:\(0\))?|0)(?:1[016789]|2|[3-6]\d|70)[\s.-]*\d{3,4}[\s.-]*\d{4}(?!\d)"
    r"|(?<!\w)\+\d{1,3}(?:[\s().-]+\d{2,4}){2,4}\b"
    r"|(?<!\d)\d{6}[\s-]*[1-8]\d{6}(?!\d)"
    r"|\b\d{3}-\d{2}-\d{5}\b|(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)"
    r"|[가-힣\d·]+(?:대로|로|길)\s+\d+(?:-\d+)?|[가-힣][가-힣\d·]*(?:대로|로|길)\d+(?:-\d+)?(?![\w-])"
    r"|\d{1,4}\s*동\s*\d{1,4}\s*호"
    r"|(?:\b\w[\w+.-]*://|\b(?:www\.|localhost\b)|\b(?:\d{1,3}\.){3}\d{1,3}\b)"
    r"|\b[\w.-]+\.(?:local|internal|lan|corp)\b|\b[\da-f]{0,4}::[\da-f:]+\b"
    r"|(?:\b[A-Z]:\\|\\\\|/(?:Users|home)/|(?<!\w)\.env\b)"
    r"|(?:이름|성명|연락처|전화\s*번호|주소|고객명|사번|계좌|비밀번호|토큰|인증\s*키)\s*[:=]\s*\S"
    r"|\b(?:api[ _-]?key|access[ _-]?token|secret|password|authorization|ssn)\s*[:=]\s*\S"
    r"|\b(?:sk-[A-Z0-9_-]{12,}|gh[pousr]_[A-Z0-9]{12,}|AKIA[A-Z0-9]{16})\b"
    r"|\b(?:sb_secret|sb_publishable)_[A-Z0-9_-]+|\beyJ[A-Z0-9_-]+\.[A-Z0-9_-]+\.[A-Z0-9_-]+\b"
    r"|(?:위도|경도|latitude|longitude)\s*[:=]?\s*[+-]?\d{1,3}\.\d{3,}"
    r"|개인\s*정보|고객\s*(?:정보|명단)|주민\s*등록\s*번호|대외비|기밀|비공개|사내|회사\s*내부"
    r"|내부\s*(?:서버|문서|자료|프로젝트)"
    r"|(?:우리|저희|자사)\s*(?:회사|고객|현장|거래처|프로젝트)"
    r"|(?:입주자|고객|직원|임직원|담당자|\b내|\b제|본인)(?:의)?\s*(?:이름|성명|연락처|전화|주소|계좌|사번)"
    r"|현장\s*주소|견적서\s*원본|거래처\s*단가|프로젝트\s*(?:식별\s*)?코드"
    r"|\b(?:confidential|internal[ -](?:document|server|project)|private[ -](?:key|address))\b",
    re.IGNORECASE,
)
_SEARCH_OPERATOR = re.compile(r"(?<!\S)(?:!+|:)(?=\w)")
_NO_SEARCH = re.compile(
    r"(?:검색|인터넷)\s*(?:을|은|는)?\s*(?:없이|하지\s*말|하지\s*마|금지)"
    r"|\b(?:offline|without (?:a )?(?:web )?search|do not (?:search|browse))\b",
    re.IGNORECASE,
)
_LOCAL_TASK = re.compile(
    r"^(?:안녕(?:하세요|하십니까|히)?|반가워(?:요)?|감사합니다|고마워(?:요)?|인사해\s*(?:줘|주세요))[?!.,\s]*$"
    r"|(?:번역|맞춤법|문장\s*(?:다듬|바꿔)|역할극|소설|시를|계산)\s*(?:해|해줘|해주세요|해\s*주세요|해서)"
    r"|(?:이|위|다음)\s*(?:글|문장|내용|텍스트)\s*(?:을|를)?\s*요약"
    r"|\b(?:translate|proofread|write a poem)\b",
    re.IGNORECASE,
)
_SEARCH_INTENT = re.compile(
    r"검색(?:해|하|을|\s|$)|찾아\s*(?:줘|주|봐)|공식\s*(?:문서|자료|정보|사이트)|출처"
    r"|최신|실시간|가격|시세|스펙|제품\s*(?:정보|사양)|규격|교체\s*주기|수리\s*비용"
    r"|(?:최근|요즘|오늘|현재)[^.!?]{0,20}(?:일정|정보|판매|날씨|현황|버전|변경|뉴스|기준|트렌드|동향)"
    r"|수리|부품|시공|보수\s*(?:방법|법)|교체\s*(?:방법|법)|고장\s*(?:원인|증상)|구매처"
    r"|\b(?:search|look up|browse|latest|current|price|specs?|product information|repair|replacement parts?)\b",
    re.IGNORECASE,
)
_EXPLICIT_WEB = re.compile(
    r"(?:인터넷|웹|온라인)(?:으로|에서)?\s*(?:검색|찾)|공식\s*(?:문서|자료|설명서|사이트)|출처"
    r"|\b(?:browse the web|web search|look up online)\b",
    re.IGNORECASE,
)
_POSSIBLE_PRODUCT = re.compile(
    r"\b[A-Z][A-Z-]*\s*\d{1,6}[A-Z0-9-]*\b|(?:모델|제품)(?:명|의|에는)"
    r"|어떤\s*(?:칩|프로세서|센서|소재|부품)(?:이|가)\s*(?:들어|쓰이|사용)",
    re.IGNORECASE,
)
_CONVERSATION = re.compile(
    r"^(?:hi|hello|thanks|thank you)[?!.,\s]*$|(?:인사|자기소개)\s*(?:해|부탁)"
    r"|^(?:안녕(?:하세요)?[,.!\s]+)?(?:너는|당신은)\s*누구(?:야|니|세요|인가요)[?!.,\s]*$"
    r"|(?:뭐야|뜻이야|뜻인가요|뜻을 알려|뜻이 뭐|의미를 설명|정의를 설명|차이를 설명|앞서 알려 준)"
    r"|\bwhat does\b.+\bmean\b",
    re.IGNORECASE,
)
_REQUEST_PREFIX = re.compile(
    r"^(?:(?:인터넷|웹|온라인|공식\s*(?:문서|자료))(?:에서|으로)?\s+|(?:please\s+)?(?:search for|look up)\s+)+",
    re.IGNORECASE,
)
_REQUEST_SUFFIX = re.compile(
    r"(?:\s*(?:인터넷|웹|온라인|공개\s*자료)?(?:에서)?\s*(?:검색|찾아|조사|확인)"
    r"\s*(?:해서|하여|해|봐서|보고|봐)?\s*(?:알려|보여|주)?\s*(?:\s*줘|\s*주세요|\s*주실래요)?"
    r"|\s*(?:(?:자세히|간단히|쉽게|짧게)\s+)*(?:알려|설명해)\s*(?:줘|주세요|주실래요))[.!?\s]*$"
)
_QUERY_OBJECT = re.compile(r"(방법|순서|절차|트렌드)[을를]$")
_VERIFIABLE_FACT = re.compile(
    r"공식\s*(?:문서|자료|사이트|정보|설명서)|근거|출처|최신|실시간|현재\s*(?:상황|정보)"
    r"|가격|시세|규격|치수|교체\s*주기|(?:수리|시공)\s*(?:비용|시간)"
    r"|(?:최근|요즘|오늘|현재)[^.!?]{0,20}(?:일정|정보|날씨|현황|버전|변경|뉴스|기준|트렌드|동향)"
    r"|\b(?:official|latest|exact price|specifications?)\b",
    re.IGNORECASE,
)


def normalize_query(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    visible = (char for char in normalized if unicodedata.category(char) != "Cf")
    return " ".join("".join(visible).split())


def check_search_privacy(text: str) -> None:
    decoded = normalize_query(unquote(text))
    if _PRIVATE_QUERY.search(decoded) or _SEARCH_OPERATOR.search(decoded):
        raise ApiError(400, "web_search_blocked", "공개 검색어로 사용할 수 없는 정보가 포함되어 있습니다.")


def validate_public_query(query: str) -> str:
    query = normalize_query(query)
    check_search_privacy(query)
    if len(query) > MAX_QUERY_LENGTH or not any(char.isalnum() for char in query):
        raise ApiError(400, "invalid_search_query", "160자 이내의 공개 검색어를 입력해 주세요.")
    return query


def local_only(question: str) -> bool:
    return bool(_NO_SEARCH.search(question)) or local_task(question)


def local_task(question: str) -> bool:
    return bool(_LOCAL_TASK.search(question))


def explicit_web_search(question: str) -> bool:
    return bool(_EXPLICIT_WEB.search(question))


def rule_search_intent(question: str) -> bool | None:
    if local_only(question):
        return False
    if _SEARCH_INTENT.search(question):
        return True
    if _CONVERSATION.search(question):
        return False
    return None if _POSSIBLE_PRODUCT.search(question) else False


def requires_web_evidence(question: str) -> bool:
    return bool(_VERIFIABLE_FACT.search(question))


def build_search_query(question: str) -> str:
    query = _REQUEST_PREFIX.sub("", question)
    query = _REQUEST_SUFFIX.sub("", query).strip(" \t.!?\"'“”‘’")
    query = re.sub(r"\s*에\s*(?:대해|관해)(?:서)?$", "", query).strip()
    query = _QUERY_OBJECT.sub(r"\1", query)
    return validate_public_query(query)
