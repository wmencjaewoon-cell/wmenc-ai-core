import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlencode, urlsplit
from xml.etree import ElementTree

from app.errors import ApiError
from app.fresh_search import FreshSearch, news_dates
from app.news_content import headline, headline_key, noise_title, parse_article, summary_text
from app.news_http import PublicNewsClient, official_body_allowed, permitted_news_url, restricted_publisher
from app.news_intent import news_clause
from app.schemas import SearchMetadata, SearchSource, SearchStatus
from app.search_results import clean_text, public_url, url_key
from app.searxng import SearXNGClient
from app.tool_schema import NewsArticle, NewsResult, SearchEngineFailure
from app.weather_dates import KST

_MOLIT_ORIGIN = "https://www.molit.go.kr"
_POLICY_ORIGIN = "https://www.korea.kr"
_PRESS_LINK = re.compile(r'<a\s+href="(?P<link>/briefing/pressReleaseView\.do\?[^"<>]+)"[^>]*>(?P<body>.*?)</a>', re.S)
_PRESS_TITLE = re.compile(r"<strong>(.*?)</strong>", re.S)
_PRESS_LEAD = re.compile(r'<span\s+class="lead"\s*>(.*?)</span>', re.S)
_PRESS_DATE = re.compile(r'<span\s+class="source"\s*>\s*<span>(\d{4}-\d{2}-\d{2})</span>\s*<span>국토교통부</span>')
_POLICY_LINK = re.compile(r'<a\s+href="/news/policyNewsView\.do\?newsId=(\d{1,16})"[^>]*>(.*?)</a>', re.S)
_POLICY_DATE = re.compile(r'<span\s+class="source"\s*>\s*<span>(\d{4}\.\d{2}\.\d{2})</span>')
_COUNTS = dict(zip("한 두 세 네 다섯 여섯 일곱 여덟 아홉 열".split(), range(1, 11), strict=True))
_COUNT = re.compile(r"(?<!\d)(\d{1,2}|" + "|".join(_COUNTS) + r")\s*(?:건|개)(?=$|\W|만|씩|를|을|정도)")
_CATEGORY = {
    "construction_materials": r"건축\s*자재|건설\s*자재|시공\s*자재|인테리어\s*자재",
    "construction_policy": r"(?:건축|건설|주택).{0,8}(?:정책|법령|시행령|규제|제도)|건축법|주택법",
    "interior": r"인테리어|실내\s*디자인|리모델링|홈데코|공간\s*디자인|실내\s*건축",
    "construction": r"건축|건설|시공|건축\s*자재|건설업",
    "real_estate": r"부동산|재건축|재개발|주택\s*공급|전세|월세",
    "economy": r"경제|금융|증시|금리|물가",
    "politics": r"정치|국회|정당|선거",
    "international": r"국제|세계|해외|외교",
    "science": r"과학|(?<![A-Za-z])IT(?![A-Za-z])|기술|반도체",
    "society": r"사회|복지|노동|사건",
    "culture": r"문화|공연|영화|예술",
}
_RELEVANCE = {
    "construction_materials": re.compile(_CATEGORY["construction_materials"] + r"|레미콘|시멘트|철근|단열재|건축\s*마감재", re.I),
    "construction_policy": re.compile(_CATEGORY["construction_policy"] + r"|국토교통부.{0,40}(?:고시|입법예고|인허가)|건축물.{0,20}(?:기준|인허가)", re.I),
    "interior": re.compile(_CATEGORY["interior"] + r"|실내\s*공간|공간\s*리뉴얼|실내\s*마감|홈\s*퍼니싱", re.I),
    "construction": re.compile(_CATEGORY["construction"] + r"|건물|개발사업|민간\s*정비|주택\s*공급|도시\s*계획|공공\s*공사", re.I),
    "real_estate": re.compile(_CATEGORY["real_estate"] + r"|아파트|분양|주거|전셋값|주택\s*가격", re.I),
    "economy": re.compile(_CATEGORY["economy"] + r"|기업|산업|주가|투자|시장|환율|코스피|매출|수출|금융|고용|무역|은행|재정", re.I),
    "politics": re.compile(_CATEGORY["politics"] + r"|의원|본회의|의결|대통령|국무총리", re.I),
    "international": re.compile(_CATEGORY["international"] + r"|정상회담|유엔|미국|일본|유럽|중국|러시아|우크라이나|이스라엘", re.I),
    "science": re.compile(_CATEGORY["science"] + r"|소프트웨어|연구|인공지능|\bAI\b|우주|로봇|데이터센터", re.I),
    "society": re.compile(_CATEGORY["society"] + r"|시민|경찰|법원|복지|검찰|노조|사고|가계|피해", re.I),
    "culture": re.compile(_CATEGORY["culture"] + r"|전시|수상|작품|작가|책|콘서트|축제", re.I),
}
_ALTERNATE = {
    "general": "최근 국내외 주요 시사 뉴스",
    "construction": "건축 건설 건축설계 시공 뉴스",
    "construction_materials": "건축자재 시멘트 레미콘 단열재 건설 시장 뉴스",
    "construction_policy": "건축 건설 주택 정책 법령 개정 국토교통부 보도자료",
    "interior": "최근 인테리어 실내 디자인 리모델링 업계 뉴스",
    "real_estate": "부동산 주택 공급 재개발 정책 뉴스",
    "economy": "경제 금융 증시 물가 주요 뉴스",
    "science": "IT 과학 기술 산업 뉴스",
}
_PUBLISHERS = {
    "molit.go.kr": "국토교통부", "yna.co.kr": "연합뉴스", "mbn.co.kr": "MBN", "mk.co.kr": "매일경제",
    "news.kbs.co.kr": "KBS", "newsis.com": "뉴시스", "kharn.kr": "칸", "jejusori.net": "제주의소리",
    "news.sbs.co.kr": "SBS", "biz.sbs.co.kr": "SBS Biz", "imnews.imbc.com": "MBC", "news.jtbc.co.kr": "JTBC",
    "donga.com": "동아일보", "hankyung.com": "한국경제", "sedaily.com": "서울경제", "etnews.com": "전자신문",
    "fnnews.com": "파이낸셜뉴스", "edaily.co.kr": "이데일리", "chosun.com": "조선일보", "lawtimes.co.kr": "법률신문",
}
_CONSTRUCTION_CATEGORIES = {"construction", "construction_materials", "construction_policy", "interior", "real_estate"}
_POLICY_CATEGORIES = {"general", "economy", "politics", "society", "science", "international", "culture", "construction_policy"}
_ERROR_STATUS: dict[str, SearchStatus] = {"searxng_timeout": "timeout", "searxng_unavailable": "unavailable"}
_EVIDENCE_SCORE = {"search_excerpt": 0, "publisher_feed": 1, "publisher_metadata": 2, "public_article": 3}
_ARTICLE_INDEX = re.compile(r"^/(?:$|search|rss|tags?|category|archives?|news/?$|index\.)", re.I)
_RESTRICTED_BYLINE = re.compile(r"^(?:\([^)=]+\s*=\s*)?(?:연합뉴스|파이낸셜뉴스)(?:\s*\)|\s+[가-힣]+\s+기자\s*=)")
_RESTRICTED_ATTRIBUTION = re.compile(r"\s[|｜-]\s*(?:연합뉴스|파이낸셜뉴스)\s*$")


@dataclass(frozen=True, slots=True)
class NewsQuery:
    category: str
    limit: int
    terms: re.Pattern | None

    @classmethod
    def from_text(cls, text: str, base_count: int) -> "NewsQuery":
        # A combined weather question can contain the word '공사' without asking for construction news.
        target = news_clause(text)
        category = next((category for category, pattern in _CATEGORY.items() if re.search(pattern, target, re.I)), "general")
        count = _COUNT.search(target)
        wanted = int(count[1]) if count and count[1].isdigit() else _COUNTS[count[1]] if count else max(7, base_count)
        return cls(category, min(10, max(1, wanted)), _RELEVANCE.get(category))


@dataclass(frozen=True, slots=True)
class _Lead:
    source: SearchSource
    basis: str = "search_excerpt"
    publisher: str = ""
    section: str = ""


@dataclass(frozen=True, slots=True)
class _Article:
    lead: _Lead
    publication: date | None
    edition: date | None
    event: date | None
    day: date
    category: str | None


def _publisher(source: SearchSource) -> str:
    host = (urlsplit(source.url).hostname or "").removeprefix("www.")
    if host == "korea.kr" and source.engine == "molit press":
        return "국토교통부"
    return _PUBLISHERS.get(host, host.removeprefix("m."))


def _category(text: str) -> str | None:
    return next((category for category, pattern in _RELEVANCE.items() if pattern.search(text)), None)


def _candidate(lead: _Lead, plan: FreshSearch, request: NewsQuery, safe: Callable[[SearchSource], bool]) -> _Article | None:
    source = lead.source
    publisher = lead.publisher or _publisher(source)
    title = headline(source.title, publisher)
    summary = summary_text(source.content, title, official=lead.basis == "public_article" or source.engine == "molit press")
    publisher_key = headline_key(publisher)
    if (noise_title(title) or headline_key(title) in {publisher_key, publisher_key + "뉴스"}
        or not summary or _ARTICLE_INDEX.search(urlsplit(source.url).path)):
        return None
    relevance = f"{title} {lead.section} {summary}"
    if request.terms and lead.section != request.category and not request.terms.search(relevance):
        return None
    source = source.model_copy(update={"title":title, "content":summary})
    if not safe(source):
        return None
    published, edition, event = news_dates(source, plan.context)
    day = published or edition
    if day is None or (day != plan.day and not 0 <= (plan.context.today - day).days < 7):
        return None
    return _Article(_Lead(source, lead.basis, publisher, lead.section), published, edition, event, day,
                    request.category if request.terms else _category(lead.section) or _category(title))


async def _download(origin: str, path: str, params: dict[str, str], timeout: float, *,
                    client: PublicNewsClient | None = None, purpose: str = "feed") -> bytes:
    reader = client or PublicNewsClient(timeout)
    page = await reader.fetch(f"{origin}{path}?{urlencode(params)}", purpose)
    return page.content if page and page.status == 200 else b""


def _rss_items(xml: bytes, hosts: set[str], engine: str) -> list[SearchSource]:
    try:
        if not xml or b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
            return []
        channel = ElementTree.fromstring(xml).find("channel")
    except (ElementTree.ParseError, ValueError):
        return []
    if channel is None:
        return []
    sources = []
    for item in channel.findall("item")[:45]:
        url = public_url(item.findtext("link"))
        title = clean_text(item.findtext("title"), 220)
        if not url or not title or urlsplit(url).hostname not in hosts:
            continue
        sources.append(SearchSource(
            id=1, title=title, content=clean_text(item.findtext("description"), 650), url=url, engine=engine,
            published_date=clean_text(item.findtext("pubDate"), 80) or None,
        ))
    return sources


async def _official_feed(timeout: float, *, client: PublicNewsClient | None = None) -> list[SearchSource]:
    xml = await _download(_MOLIT_ORIGIN, "/dev/board/board_rss.jsp", {"rss_id": "NEWS"}, timeout, client=client)
    return _rss_items(xml, {"molit.go.kr", "www.molit.go.kr"}, "molit rss")


def parse_official_press(html: str) -> list[SearchSource]:
    articles = []
    for entry in _PRESS_LINK.finditer(html):
        body = entry["body"]
        title, posted, lead = _PRESS_TITLE.search(body), _PRESS_DATE.search(body), _PRESS_LEAD.search(body)
        article_ids = parse_qs(urlsplit(entry["link"]).query).get("newsId", [])
        if title is None or posted is None or len(article_ids) != 1 or not re.fullmatch(r"\d{1,16}", article_ids[0]):
            continue
        title_text = clean_text(title[1], 220)
        if title_text:
            articles.append(SearchSource(id=1, title=title_text, content=clean_text(lead[1], 650) if lead else "",
                                         url=f"{_POLICY_ORIGIN}/briefing/pressReleaseView.do?newsId={article_ids[0]}",
                                         engine="molit press", published_date=posted[1]))
    return articles


async def _official_press(timeout: float, *, client: PublicNewsClient | None = None) -> list[SearchSource]:
    html = await _download(_POLICY_ORIGIN, "/briefing/pressReleaseList.do", {"repCode":"A00006", "repCodeType":"A"},
                           timeout, client=client, purpose="official_list")
    return parse_official_press(html.decode("utf-8", errors="replace"))


def _policy_leads(html: str) -> list[_Lead]:
    leads = []
    for entry in _POLICY_LINK.finditer(html):
        ident, body = entry.groups()
        title, posted, lead = _PRESS_TITLE.search(body), _POLICY_DATE.search(body), _PRESS_LEAD.search(body)
        if title and posted and lead:
            source = SearchSource(id=1, title=clean_text(title[1], 220), content=clean_text(lead[1], 650),
                                  url=f"{_POLICY_ORIGIN}/news/policyNewsView.do?newsId={ident}",
                                  engine="policy briefing", published_date=posted[1].replace(".", "-"))
            leads.append(_Lead(source, "publisher_metadata", "정책브리핑"))
    return leads


def _published_at(value: str) -> str | None:
    if not value:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return value
    try:
        instant = datetime.fromisoformat(value)
    except ValueError:
        try:
            instant = parsedate_to_datetime(value)
        except (ValueError, OverflowError):
            return value
    return instant.replace(tzinfo=instant.tzinfo or KST).isoformat()


async def _enrich(lead: _Lead, client: PublicNewsClient, *, require_open_license: bool = False) -> _Lead | None:
    page = await client.fetch(lead.source.url, "article")
    if page is None:
        return None if require_open_license else lead
    if page.preview_restricted or page.status in {401, 403}:
        return None
    if page.status != 200:
        return None if require_open_license else lead
    document = parse_article(page.content, collect_body=official_body_allowed(page.url))
    if document.restricted or document.publisher in {"연합뉴스", "파이낸셜뉴스"}:
        return None
    if require_open_license and not document.public_body:
        return None
    publisher = document.publisher or lead.publisher
    title = headline(document.title, publisher) or lead.source.title
    body = summary_text(document.body, title, official=True) if document.public_body else ""
    description = summary_text(document.description, title)
    basis = "public_article" if body else "publisher_metadata" if description else lead.basis
    return _Lead(lead.source.model_copy(update={
        "title":title, "published_date":_published_at(document.published_at) or lead.source.published_date,
        "content":body or description or lead.source.content, "url":page.url,
    }), basis, publisher, document.section or lead.section)


def _verified_candidate(source: SearchSource, plan: FreshSearch, request: NewsQuery, safe: Callable[[SearchSource], bool]) -> bool:
    if not safe(source):
        return False
    if _candidate(_Lead(source), plan, request, safe):
        return True
    if noise_title(source.title) and not source.content:
        return False
    try:
        supported = permitted_news_url(source.url, "article")
    except ValueError:
        return False
    if not supported:
        return False
    if request.terms and not request.terms.search(f"{source.title} {source.content}"):
        return False
    published, _, _ = news_dates(source, plan.context)
    return published is None or published == plan.day or 0 <= (plan.context.today - published).days < 7


def _same_story(first: str, second: str) -> bool:
    key1, key2 = headline_key(first), headline_key(second)
    if key1 == key2:
        return True
    tokens = [re.findall(r"[A-Za-z가-힣0-9]{2,}", title.casefold()) for title in (first, second)]
    one, two = ({re.sub(r"(?:으로|에서|에는|부터|까지|도|로|을|를|은|는)$", "", word)
                 if len(word) >= 4 else word for word in words} for words in tokens)
    same_subject = bool(tokens[0] and tokens[1] and tokens[0][0] == tokens[1][0])
    if len(one & two) >= 3 and len(one & two) / len(one | two) >= (0.37 if same_subject else 0.65):
        return True
    return min(len(key1), len(key2)) >= 25 and SequenceMatcher(None, key1, key2, autojunk=False).ratio() >= 0.86


def _pick_articles(candidates: list[_Article], request: NewsQuery, plan: FreshSearch) -> tuple[list[_Article], bool]:
    exact = [item for item in candidates if item.day == plan.day]
    ordered = sorted(exact or candidates, key=lambda item: (
        item.day, _EVIDENCE_SCORE[item.lead.basis], item.lead.source.score or 0,
    ), reverse=True)
    chosen, seen = [], set()
    for candidate in ordered:
        current = candidate.lead.source
        link = url_key(current.url)
        if link in seen or any(_same_story(item.lead.source.title, current.title) for item in chosen):
            continue
        seen.add(link)
        chosen.append(candidate)
    # Prefer another qualified publisher before offering the same outlet's next article.
    counters, diversity = {}, []
    for candidate in chosen:
        name = candidate.lead.publisher
        count = counters.get((candidate.day, name), 0)
        counters[(candidate.day, name)] = count + 1
        diversity.append((count, candidate))
    return [item for _, item in sorted(diversity, key=lambda entry: (-entry[1].day.toordinal(), entry[0]))[:request.limit]], bool(exact)


def _select_enrichment(leads: list[_Lead], safe: Callable[[SearchSource], bool]) -> list[_Lead]:
    selected, links = [], set()
    host_counts = {}
    for lead in leads:
        if len(selected) >= 8:
            break
        if not safe(lead.source):
            continue
        try:
            url = permitted_news_url(lead.source.url, "article")
        except ValueError:
            continue
        if not url or url in links:
            continue
        host = urlsplit(url).hostname
        if host_counts.get(host, 0) >= 3:
            continue
        links.add(url)
        host_counts[host] = host_counts.get(host, 0) + 1
        selected.append(lead)
    return selected


async def search_news(
    query: str, question: str, plan: FreshSearch, search: SearXNGClient, safe: Callable[[SearchSource], bool],
) -> tuple[SearchMetadata, NewsResult]:
    def allowed_source(source: SearchSource) -> bool:
        return (not restricted_publisher(source.url) and not _RESTRICTED_BYLINE.search(source.content)
                and not _RESTRICTED_ATTRIBUTION.search(source.title) and safe(source))

    request = NewsQuery.from_text(question, search.settings.searxng_max_results)
    architecture = request.category in _CONSTRUCTION_CATEGORIES
    alternate = _ALTERNATE.get(request.category, query + " 주요 뉴스")
    alternate = f"오늘 {alternate.removeprefix('최근 ')}" if plan.day == plan.context.today else plan.dated_query(alternate)
    queries = tuple(dict.fromkeys((query, alternate)))
    candidates, failures, errors = [], {}, []
    matched_query = query
    hydrated: dict[str, _Lead | None] = {}

    async def collect(leads: list[_Lead], budget: int) -> None:
        room = max(0, budget - len(hydrated))
        originals = {lead.source.url: lead for lead in _select_enrichment(leads, allowed_source) if lead.source.url not in hydrated}
        selected = list(originals.values())[:room]
        enriched = await asyncio.gather(*(_enrich(lead, search.public_news) for lead in selected))
        hydrated.update({lead.source.url: item for lead, item in zip(selected, enriched, strict=True)})
        for lead in leads:
            item = hydrated.get(lead.source.url, lead)
            if item and (article := _candidate(item, plan, request, allowed_source)):
                candidates.append(article)

    for attempt, text in enumerate(queries):
        try:
            async with asyncio.timeout(min(5, search.settings.searxng_timeout)):
                response = await search.search(
                    text, category="news,general" if attempt else "news", result_limit=32,
                    accept_source=lambda source: _verified_candidate(source, plan, request, allowed_source),
                    keep_engine_failures=True,
                    prefer_source=lambda source: plan.day is not None and news_dates(source, plan.context)[0] == plan.day,
                )
        except ApiError as error:
            errors.append(_ERROR_STATUS.get(error.detail.code, "error"))
            continue
        except TimeoutError:
            errors.append("timeout")
            continue
        failures.update({(issue.engine, issue.reason):issue for issue in response._engine_failures})
        if response.results:
            matched_query = response.query
            await collect([_Lead(source) for source in response.results], 5 if len(queries) == 2 and attempt == 0 else 10)
        current, exact = _pick_articles(candidates, request, plan)
        if len(current) >= request.limit and (plan.day is None or exact):
            break

    if architecture and search.settings.construction_news_official_fallback:
        for fetch in (_official_feed, _official_press):
            current, exact = _pick_articles(candidates, request, plan)
            if len(current) >= request.limit and (plan.day is None or exact):
                break
            official = await fetch(search.settings.provider_timeout, client=search.public_news)
            await collect([_Lead(source, "publisher_feed" if source.engine == "molit rss" else "publisher_metadata")
                           for source in official], 12)

    current, exact = _pick_articles(candidates, request, plan)
    if request.category in _POLICY_CATEGORIES and (len(current) < request.limit or (plan.day is not None and not exact)):
        page = await search.public_news.fetch(f"{_POLICY_ORIGIN}/news/policyNewsList.do", "official_list")
        if page and page.status == 200:
            eligible = [lead for lead in _policy_leads(page.content.decode("utf-8", errors="replace"))
                        if _candidate(lead, plan, request, allowed_source)]
            eligible.sort(key=lambda lead: lead.source.published_date or "", reverse=True)
            verified = await asyncio.gather(*(_enrich(lead, search.public_news, require_open_license=True) for lead in eligible[:4]))
            candidates.extend(article for lead in verified if lead and (article := _candidate(lead, plan, request, allowed_source)))

    selected, exact = _pick_articles(candidates, request, plan)
    sources, articles = [], []
    for article in selected:
        lead = article.lead
        source = lead.source.model_copy(update={"id":len(sources) + 1})
        sources.append(source)
        articles.append(NewsArticle(
            source_id=source.id, title=source.title, summary=source.content, publisher=lead.publisher, url=source.url,
            published_at=_published_at(source.published_date or ""), publication_date=article.publication, edition_date=article.edition,
            event_date=article.event, category=article.category, evidence_basis=lead.basis,
        ))
    status: SearchStatus = ("partial" if failures or errors else "success") if sources else (
        errors[0] if len(errors) == len(queries) else "no_results"
    )
    result = NewsResult(
        status=("requested_date" if exact else "latest_available" if plan.day else "recent") if articles else "unavailable",
        requested_date=plan.day, articles=articles, failed_engines=list(dict.fromkeys(item.engine for item in failures.values())),
        category=request.category, requested_count=request.limit,
    )
    result._engine_failures = list(failures.values())
    return SearchMetadata(search_status=status, search_used=bool(sources), search_query=matched_query, sources=sources), result


def news_notice(news: NewsResult) -> str:
    if news.status == "latest_available":
        days = sorted({(article.publication_date or article.edition_date) for article in news.articles}, reverse=True)
        dates = ", ".join(day.isoformat() for day in days)
        return f"{news.requested_date} 날짜의 기사를 확인하지 못해 최근 자료 {len(news.articles)}건을 보여드립니다. 확인된 기사 게시일 또는 판본 날짜는 {dates}입니다."
    if any(article.evidence_basis != "search_excerpt" for article in news.articles):
        return f"발행일 또는 판본 날짜를 확인한 자료 {len(news.articles)}건입니다. 출처별 확인 범위를 표시했습니다."
    return f"웹 검색 요약에서 기사 게시일 또는 뉴스 판본 날짜를 확인했습니다. 확보한 자료는 {len(news.articles)}건입니다."


def news_answer(news: NewsResult) -> str:
    labels = {"public_article":"공개 본문", "publisher_metadata":"언론사 메타데이터 또는 공식 보도자료 요약",
              "publisher_feed":"언론사 RSS 요약", "search_excerpt":"검색 요약"}

    def text(value: str) -> str:
        return re.sub(r"([\\`*_\[\]<>])", r"\\\1", value)

    sections = [news_notice(news)]
    for article in news.articles:
        day = article.publication_date or article.edition_date
        date_label = "발행" if article.publication_date else "판본"
        if article.publication_date and article.published_at:
            try:
                timestamp = datetime.fromisoformat(article.published_at)
            except ValueError:
                timestamp = None
            if timestamp and timestamp.tzinfo:
                day = timestamp.astimezone(KST).strftime("%Y-%m-%d %H:%M KST")
        event = f" · 사건·행사일 {article.event_date}" if article.event_date is not None else ""
        url = article.url.replace("<", "%3C").replace(">", "%3E")
        sections.append(
            f"**{text(article.title)}**\n\n- [{article.source_id}] {text(article.summary)}\n"
            f"- {text(article.publisher)} · {date_label} {day}{event} · {labels[article.evidence_basis]} · [원문](<{url}>)"
        )
    return "\n\n".join(sections)
