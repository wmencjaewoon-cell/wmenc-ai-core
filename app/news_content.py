import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from app.search_results import clean_text

_NAV = re.compile(
    r"뉴스룸\s*해시태그|메뉴\s*바로가기|본문\s*바로가기|기사본문|글자\s*크기(?:\s*변경)?"
    r"|댓글\s*(?:보기|쓰기|닫기)|공유\s*하기|스크랩(?:\s*하기)?|인쇄\s*하기|읽기\s*모드"
    r"|(?:이전|다음|관련|추천|인기)\s*기사(?:\s*목록)?|기사\s*제보|구독\s*하기|보도\s*자료\s*목록"
    r"|\b(?:share|print|all rights reserved|advertisement)\b", re.I,
)
_TAGS = re.compile(r"(?<!\S)#[\w·-]+")
_NEAR_ARTICLE_END = re.compile(r"\s+(?:관련\s*기사|추천\s*기사|댓글\s*보기)\b.*", re.S)
_BYLINE = re.compile(r"^\([^)=]{1,20}\s*=\s*[^)]{2,30}\)\s*[^=]{1,40}?(?:기자|특파원)\s*=\s*")
_END_BYLINE = re.compile(r",\s*[가-힣]{2,5}\s*(?:기자|특파원)(?:\s*,[^,]{1,35}){0,2}(?:\s*[-|｜].{1,35})?$")
_TITLE_ONLY_SUFFIX = re.compile(r"\s*(?:관련\s*)?(?:보도\s*자료|기사)\s*내용입니다\.?$")
_NOISE_TITLES = re.compile(r"^(?:뉴스룸\s*해시태그|홈|뉴스|속보|최신\s*뉴스|뉴스\s*목록|검색결과|오늘의\s*운세|"
                          r"언론사\s*목록|뉴스레터\s*구독|기사\s*제보|\[?이 시각 주요 뉴스\]?)\s*[|｜-]?", re.I)
_HOROSCOPES = re.compile(r"(?:띠별|별자리|오늘의)\s*운세")
_ARTICLE_TYPES = {"Article", "NewsArticle", "ReportageNewsArticle", "AnalysisNewsArticle", "BackgroundNewsArticle"}
_BLOCKED = {"header", "footer", "aside", "nav", "form", "button", "script", "style", "noscript", "svg", "figure", "iframe"}
_BLOCKED_CLASSES = re.compile(r"(?:^|[-_\s])(?:ads?|advert\w*|share|comments?|related|banner|recomm\w*|copyright)(?:$|[-_\s])", re.I)
_PREVIEW_RESTRICTED = re.compile(r"\b(?:nosnippet|noai)\b", re.I)
_OPEN_LICENSE_LINK = re.compile(r"^https?://(?:www\.)?kogl\.or\.kr/info/licenseType1\.do(?:[?#]|$)", re.I)
_OPEN_LICENSE_IMAGE = re.compile(r"(?:^|/)open_type_0?1\.(?:png|gif|svg)(?:[?#]|$)", re.I)
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_ARTICLE_AREA = {"articleBody", "article_body", "article-view-content", "view_cont", "article_cont", "view-content"}
_CONTROL_WORDS = {"뉴스룸", "뉴스", "메뉴", "목록", "본문", "로그인", "회원가입", "정치", "경제", "사회", "국제",
                  "문화", "연예", "스포츠", "제보", "구독", "광고", "검색", "종료", "닫기", "확대", "축소", "홈"}


def headline(title: object, publisher: str = "") -> str:
    value = clean_text(title, 280)
    value = re.sub(r"\s*<\s*(?:뉴스|경제|사회|기사본문)\b.*$", "", value).strip()
    if publisher:
        value = re.sub(rf"\s*[|｜-]\s*{re.escape(publisher)}\s*$", "", value, flags=re.I)
    return value[:220]


def headline_key(title: str) -> str:
    title = re.split(r"\s+[-|｜]\s+", title, maxsplit=1)[0]
    return re.sub(r"[^\w]", "", title.casefold())


def noise_title(title: str) -> bool:
    return bool(not title or _HOROSCOPES.search(title) or (_NOISE_TITLES.match(title) and len(headline_key(title)) < 24))


def summary_text(value: object, title: str, *, official: bool = False) -> str:
    text = clean_text(value, 1600)
    text = _END_BYLINE.sub("", _NEAR_ARTICLE_END.sub("", _BYLINE.sub("", text)))
    text = " ".join(_NAV.sub(" ", _TAGS.sub(" ", text)).split()).strip(" |·:–—-/…#").lstrip(".!? ")
    words = re.findall(r"[가-힣]+", text)
    if (len(text) < 15 or len(re.findall(r"[A-Za-z가-힣]", text)) < 10
        or headline_key(_TITLE_ONLY_SUFFIX.sub("", text)) == headline_key(title)):
        return ""
    if words and len(set(words) - _CONTROL_WORDS) < 2:
        return ""
    sentences = re.split(r"(?<=[.!?。])\s+", text)
    if official:
        sentences = [sentence for sentence in sentences if len(sentence) >= 23] or sentences
    excerpt = " ".join(sentences[:2])
    if not official:
        excerpt = " ".join(excerpt.split()[:25])
    return excerpt[:320 if official else 240]


@dataclass(slots=True)
class ArticleDocument:
    title: str = ""
    description: str = ""
    published_at: str = ""
    publisher: str = ""
    section: str = ""
    body: str = ""
    public_body: bool = False
    restricted: bool = False


@dataclass(slots=True)
class _Frame:
    tag: str
    blocked: bool
    in_article: bool


@dataclass(slots=True)
class _ArticleParser(HTMLParser):
    collect_body: bool = False
    metadata: dict[str, str] = field(default_factory=dict)
    frames: list[_Frame] = field(default_factory=list)
    blocks: list[str] = field(default_factory=list)
    scripts: list[str] = field(default_factory=list)
    json_parts: list[str] | None = None
    body_length: int = 0
    open_license: bool = False

    def __post_init__(self) -> None:
        HTMLParser.__init__(self, convert_charrefs=True)

    def handle_starttag(self, tag, attrs) -> None:
        attributes = dict(attrs)
        if self.collect_body and (tag == "a" and _OPEN_LICENSE_LINK.search(attributes.get("href") or "")
                                 or tag == "img" and _OPEN_LICENSE_IMAGE.search(attributes.get("src") or "")
                                 and "공공누리" in (attributes.get("alt") or "")):
            self.open_license = True
        if tag == "meta":
            key = attributes.get("property") or attributes.get("name") or attributes.get("itemprop")
            if key and (content := attributes.get("content")):
                self.metadata.setdefault(key.casefold(), content)
        if tag == "time" and attributes.get("itemprop") == "datePublished" and (value := attributes.get("datetime")):
            self.metadata.setdefault("datepublished", value)
        if tag == "script" and len(self.scripts) < 8 and (attributes.get("type") or "").casefold() == "application/ld+json":
            self.json_parts = []
        if tag in _VOID:
            return
        classes = attributes.get("class") or ""
        ident = attributes.get("id") or ""
        body = self.collect_body and (tag == "article" or attributes.get("itemprop") == "articleBody" or bool(
            _ARTICLE_AREA & {*classes.split(), ident}
        ))
        blocked = tag in _BLOCKED or _BLOCKED_CLASSES.search(classes + " " + ident) is not None
        if self.frames:
            blocked = blocked or self.frames[-1].blocked
            body = body or self.frames[-1].in_article
        if len(self.frames) < 160:
            self.frames.append(_Frame(tag, blocked, body))

    def handle_startendtag(self, tag, attrs) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self.json_parts is not None:
            self.json_parts.append(data)
        if self.frames and self.frames[-1].in_article and not self.frames[-1].blocked and self.body_length < 3200:
            if part := data.strip():
                self.blocks.append(part[:3200 - self.body_length])
                self.body_length += len(part)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self.json_parts is not None:
            self.scripts.append("".join(self.json_parts))
            self.json_parts = None
        for index in range(len(self.frames) - 1, -1, -1):
            if self.frames[index].tag == tag:
                del self.frames[index:]
                break


def _structured(scripts: list[str]) -> dict:
    for raw in scripts:
        try:
            root = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        queue = list(root[:24]) if isinstance(root, list) else [root]
        checked = 0
        while queue and checked < 32:
            value = queue.pop(0)
            checked += 1
            if not isinstance(value, dict):
                continue
            kind = value.get("@type")
            types = kind if isinstance(kind, list) else [kind]
            if any(isinstance(item, str) and item.rsplit("/", 1)[-1] in _ARTICLE_TYPES for item in types):
                return value
            if isinstance(graph := value.get("@graph"), list):
                queue.extend(graph[:24])
    return {}


def parse_article(content: bytes, *, collect_body: bool = False) -> ArticleDocument:
    parser = _ArticleParser(collect_body)
    html = content.decode("utf-8", errors="replace")
    parser.feed(html)
    parser.close()
    article = _structured(parser.scripts)
    meta = parser.metadata
    publisher = article.get("publisher")
    name = clean_text(publisher.get("name"), 80) if isinstance(publisher, dict) else ""
    restricted = (article.get("isAccessibleForFree") in (False, "False", "false")
                  or _PREVIEW_RESTRICTED.search(meta.get("robots", "")) is not None)
    return ArticleDocument(
        title=clean_text(article.get("headline") or meta.get("og:title"), 220),
        description=clean_text(article.get("description") or meta.get("og:description") or meta.get("description"), 650),
        published_at=clean_text(article.get("datePublished") or meta.get("article:published_time") or meta.get("datepublished")
                                or meta.get("pubdate") or meta.get("dc.date.issued"), 80),
        publisher=name or clean_text(meta.get("og:site_name"), 80),
        section=clean_text(article.get("articleSection") or meta.get("article:section"), 80),
        body=" ".join(parser.blocks),
        public_body=parser.open_license,
        restricted=restricted,
    )
