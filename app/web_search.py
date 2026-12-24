import json
import re
from urllib.parse import urlsplit

from app.as_analysis.clarification import Observations
from app.chat_intent import Question
from app.citations import CitationFilter
from app.errors import ApiError
from app.fresh_search import FreshSearch
from app.news import search_news
from app.news_intent import news_clause
from app.ollama import OllamaClient
from app.schemas import ChatRequest, SearchMetadata, SearchSource, SearchStatus
from app.search_query import build_search_query, check_search_privacy, local_only
from app.searxng import SearXNGClient
from app.system_context import SystemContext
from app.tool_schema import NewsResult

_SEARCH_ERROR_STATUS: dict[str, SearchStatus] = {
    "web_search_disabled": "disabled",
    "web_search_blocked": "blocked",
    "invalid_search_query": "no_query",
    "searxng_timeout": "timeout",
    "searxng_unavailable": "unavailable",
}
_INSTRUCTIONS_IN_SNIPPET = re.compile(
    r"(?:ignor\w*|disregard|forget|override)\s+(?:any\s+|all\s+|the\s+)*"
    r"(?:previous|prior|earlier|system)\s+(?:instructions?|prompts?|messages?)"
    r"|(?:이전|기존|시스템)\s*(?:지시|명령|프롬프트)[^.!?\n]{0,40}(?:무시|잊어|따르지)"
    r"|\b(?:system|developer)\s+prompt\s*:",
    re.IGNORECASE,
)


def _safe_source(source: SearchSource) -> bool:
    return not (_INSTRUCTIONS_IN_SNIPPET.search(source.title) or _INSTRUCTIONS_IN_SNIPPET.search(source.content))


async def prepare_web_search(
    body: ChatRequest, question: Question, search: SearXNGClient, ollama: OllamaClient,
    *, system_context: SystemContext, freshness: FreshSearch | None = None, repair: Observations | None = None,
) -> tuple[SearchMetadata, NewsResult | None]:
    if body.web_search == "off" or (freshness is not None and local_only(question.text)):
        return SearchMetadata(), None

    decision = True if body.web_search == "on" else question.web
    if decision is False:
        return SearchMetadata(), None
    if not search.enabled:
        return SearchMetadata(search_status="disabled"), None

    try:
        check_search_privacy(question.text)
        search_text = (
            question.tool_name.partition(" (")[0]
            if body.web_search == "auto" and question.intent == "appearance" and question.tool_name else None
        )
        text = news_clause(question.text) if freshness and freshness.topic == "news" else question.text
        query = build_search_query(search_text or text)
        if freshness is not None:
            query = freshness.dated_query(query)
    except ApiError as exc:
        return SearchMetadata(search_status=_SEARCH_ERROR_STATUS.get(exc.detail.code, "error")), None

    if decision is None:
        try:
            decision = await ollama.needs_web_search(question.text, system_context=system_context)
        except ApiError as exc:
            if exc.detail.code == "chat_busy":
                raise
            return SearchMetadata(search_status="error"), None
        if not decision:
            return SearchMetadata(), None

    if freshness and freshness.topic == "news":
        return await search_news(query, question.text, freshness, search, _safe_source)

    try:
        result = await search.search(
            query, time_range=freshness.time_range if freshness else None,
            accept_source=freshness.accepts if freshness else None,
        )
    except ApiError as exc:
        return SearchMetadata(
            search_status=_SEARCH_ERROR_STATUS.get(exc.detail.code, "error"),
            search_query=query,
        ), None
    sources = []
    for source in result.results:
        if not _safe_source(source) or (repair and not repair.accepts_source(f"{source.title} {source.content}")):
            continue
        sources.append(source.model_copy(update={"id": len(sources) + 1}))
    return SearchMetadata(
        search_used=bool(sources),
        search_status=result.status if sources else "no_results",
        search_query=result.query,
        sources=sources,
    ), None


def search_evidence(metadata: SearchMetadata, context_length: int, *, news: NewsResult | None = None) -> tuple[str, dict[int, str]]:
    if not metadata.search_used:
        return "", {}

    per_source = max(1, min(2400, context_length // 2) // len(metadata.sources))
    snippets = []
    excerpts = {}
    articles = {article.source_id: article for article in news.articles} if news else {}
    for source in metadata.sources:
        title = source.title[:min(120, per_source // 3)]
        excerpt = CitationFilter([]).feed(source.content[:per_source - len(title)], final=True).strip()
        if not excerpt:
            continue
        excerpts[source.id] = excerpt
        snippet = {
            "id": source.id,
            "title": title,
            "content": excerpt,
            "host": urlsplit(source.url).hostname,
            "publishedDate": source.published_date,
        }
        if article := articles.get(source.id):
            snippet.update(evidence_basis=article.evidence_basis, publisher=article.publisher,
                           event_date=article.event_date.isoformat() if article.event_date else None)
        snippets.append(snippet)
    if not excerpts:
        return "", {}
    evidence = json.dumps(snippets, ensure_ascii=False, separators=(",", ":"))
    evidence = evidence.replace("<", "\\u003c").replace(">", "\\u003e")
    return f"<web_snippets>\n{evidence}\n</web_snippets>", excerpts
