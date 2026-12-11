import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree

import httpx

from app.errors import ApiError
from app.fresh_search import FreshSearch, news_dates
from app.schemas import SearchMetadata, SearchSource, SearchStatus
from app.search_results import clean_text, public_url, url_key
from app.searxng import SearXNGClient
from app.tool_schema import NewsArticle, NewsResult

_MOLIT_ORIGIN = "https://www.molit.go.kr"
_POLICY_ORIGIN = "https://www.korea.kr"
_ARCHITECTURE = re.compile(r"건축|건설|인테리어|공간\s*설계|도시\s*계획|시공|재건축|민간\s*정비|주택\s*공급")
_PRESS_LINK = re.compile(r'<a\s+href="(?P<link>/briefing/pressReleaseView\.do\?[^"<>]+)"[^>]*>(?P<body>.*?)</a>', re.S)
_PRESS_TITLE = re.compile(r"<strong>(.*?)</strong>", re.S)
_PRESS_LEAD = re.compile(r'<span\s+class="lead"\s*>(.*?)</span>', re.S)
_PRESS_DATE = re.compile(r'<span\s+class="source"\s*>\s*<span>(\d{4}-\d{2}-\d{2})</span>\s*<span>국토교통부</span>')
_UNRELATED = re.compile(r"오늘의\s*운세|뉴스레터\s*구독|언론사\s*목록")
_PUBLISHERS = {
    "molit.go.kr": "국토교통부", "yna.co.kr": "연합뉴스", "mbn.co.kr": "MBN", "mk.co.kr": "매일경제",
    "news.kbs.co.kr": "KBS", "newsis.com": "뉴시스", "kharn.kr": "칸", "jejusori.net": "제주의소리",
}
_ERROR_STATUS: dict[str, SearchStatus] = {"searxng_timeout": "timeout", "searxng_unavailable": "unavailable"}


@dataclass(slots=True)
class _Article:
    source: SearchSource
    publication: date | None
    edition: date | None
    event: date | None
    day: date


def _candidate(source: SearchSource, plan: FreshSearch, architecture: bool) -> _Article | None:
    if _UNRELATED.search(source.title) or (architecture and not _ARCHITECTURE.search(f"{source.title} {source.content}")):
        return None
    published, edition, event = news_dates(source, plan.context)
    day = published or edition
    if day is None or (day != plan.day and not 0 <= (plan.context.today - day).days < 7):
        return None
    return _Article(source, published, edition, event, day)


async def _download(origin: str, path: str, params: dict[str, str], timeout: float) -> bytes:
    limit = 512_000
    try:
        async with (
            asyncio.timeout(timeout),
            httpx.AsyncClient(base_url=origin, timeout=timeout, trust_env=False, follow_redirects=False) as http,
            http.stream("GET", path, params=params) as response,
        ):
            response.raise_for_status()
            xml = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=8192):
                xml.extend(chunk)
                if len(xml) > limit:
                    return b""
        return bytes(xml)
    except (TimeoutError, httpx.HTTPError):
        return b""


async def _official_feed(timeout: float) -> list[SearchSource]:
    xml = await _download(_MOLIT_ORIGIN, "/dev/board/board_rss.jsp", {"rss_id": "NEWS"}, timeout)
    if not xml:
        return []
    try:
        if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
            return []
        channel = ElementTree.fromstring(xml).find("channel")
    except (ElementTree.ParseError, ValueError):
        return []
    if channel is None:
        return []
    sources = []
    for item in channel.findall("item"):
        url = public_url(item.findtext("link"))
        title = clean_text(item.findtext("title"), 220)
        if url is None or not title or urlsplit(url).hostname not in {"molit.go.kr", "www.molit.go.kr"}:
            continue
        content = clean_text(item.findtext("description"), 400) or title
        sources.append(SearchSource(id=1, title=title, content=content, url=url, engine="molit rss",
                                    published_date=clean_text(item.findtext("pubDate"), 80) or None))
    return sources


def parse_official_press(html: str) -> list[SearchSource]:
    articles = []
    for entry in _PRESS_LINK.finditer(html):
        body = entry["body"]
        title, posted, lead = _PRESS_TITLE.search(body), _PRESS_DATE.search(body), _PRESS_LEAD.search(body)
        article_ids = parse_qs(urlsplit(entry["link"]).query).get("newsId", [])
        if title is None or posted is None or len(article_ids) != 1 or not re.fullmatch(r"\d{1,16}", article_ids[0]):
            continue
        headline = clean_text(title[1], 220)
        if headline:
            articles.append(SearchSource(id=1, title=headline, content=clean_text(lead[1], 400) if lead else headline,
                                         url=f"{_POLICY_ORIGIN}/briefing/pressReleaseView.do?newsId={article_ids[0]}",
                                         engine="molit press", published_date=posted[1]))
    return articles


async def _official_press(timeout: float) -> list[SearchSource]:
    html = await _download(_POLICY_ORIGIN, "/briefing/pressReleaseList.do", {"repCode": "A00006", "repCodeType": "A"}, timeout)
    return parse_official_press(html.decode("utf-8", errors="replace"))


def _headline(title: str) -> str:
    title = re.split(r"\s+[-|｜]\s+", title, maxsplit=1)[0]
    return re.sub(r"[^\w]", "", title.casefold())


def _publisher(source: SearchSource) -> str:
    host = (urlsplit(source.url).hostname or "").removeprefix("www.")
    if host == "korea.kr" and source.engine == "molit press":
        return "국토교통부"
    return _PUBLISHERS.get(host, host)


async def search_news(
    query: str, question: str, plan: FreshSearch, search: SearXNGClient, safe: Callable[[SearchSource], bool],
) -> tuple[SearchMetadata, NewsResult]:
    architecture = bool(_ARCHITECTURE.search(question))
    candidates: list[_Article] = []
    failed_engines: list[str] = []
    errors: list[SearchStatus] = []
    matched_query = query

    def add(source: SearchSource) -> bool:
        return bool(safe(source) and _candidate(source, plan, architecture))

    def requested(source: SearchSource) -> bool:
        candidate = _candidate(source, plan, architecture)
        return candidate is not None and candidate.day == plan.day

    alternate = "건축 건설 건축설계 시공 뉴스" if architecture else "최근 주요 뉴스"
    for attempt, text in enumerate(dict.fromkeys((query, alternate))):
        try:
            async with asyncio.timeout(min(6, search.settings.searxng_timeout)):
                response = await search.search(text, category="news,general" if architecture and attempt else "news",
                                               accept_source=add, keep_engine_failures=True, prefer_source=requested)
        except ApiError as error:
            errors.append(_ERROR_STATUS.get(error.detail.code, "error"))
            continue
        except TimeoutError:
            errors.append("timeout")
            continue
        failed_engines.extend(response.failed_engines)
        if response.results:
            matched_query = response.query
            candidates.extend(article for source in response.results if (article := _candidate(source, plan, architecture)))
        if candidates and (plan.day is None or any(candidate.day == plan.day for candidate in candidates)):
            break

    if architecture and search.settings.construction_news_official_fallback:
        for fetch in (_official_feed, _official_press):
            if any(plan.day is None or item.day == plan.day for item in candidates):
                break
            for source in await fetch(search.settings.provider_timeout):
                if safe(source) and (candidate := _candidate(source, plan, architecture)):
                    candidates.append(candidate)

    exact = [item for item in candidates if item.day == plan.day]
    choice = exact or sorted(candidates, key=lambda item: item.day, reverse=True)
    sources, articles, seen_links, seen_titles = [], [], set(), set()
    for item in choice:
        link = url_key(item.source.url)
        headline = _headline(item.source.title)
        if link in seen_links or headline in seen_titles:
            continue
        seen_links.add(link)
        seen_titles.add(headline)
        source = item.source.model_copy(update={"id": len(sources) + 1})
        sources.append(source)
        articles.append(NewsArticle(
            source_id=source.id, title=source.title, summary=source.content, publisher=_publisher(source), url=source.url,
            published_at=source.published_date, publication_date=item.publication, edition_date=item.edition, event_date=item.event,
        ))
        if len(articles) == search.settings.searxng_max_results:
            break
    status: SearchStatus = ("partial" if failed_engines or errors else "success") if sources else (
        errors[0] if len(errors) == 2 else "no_results"
    )
    return SearchMetadata(search_status=status, search_used=bool(sources), search_query=matched_query, sources=sources), NewsResult(
        status=("requested_date" if exact else "latest_available" if plan.day else "recent") if articles else "unavailable",
        requested_date=plan.day, articles=articles, failed_engines=list(dict.fromkeys(failed_engines)),
    )


def news_notice(news: NewsResult) -> str:
    if news.status == "latest_available":
        days = sorted({(article.publication_date or article.edition_date) for article in news.articles}, reverse=True)
        dates = ", ".join(day.isoformat() for day in days)
        return f"{news.requested_date} 날짜의 기사를 확인하지 못해 최근 자료를 보여드립니다. 확인된 기사 게시일 또는 판본 날짜는 {dates}입니다."
    return "웹 검색 요약에서 기사 게시일 또는 뉴스 판본 날짜를 확인했습니다."
