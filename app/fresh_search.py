import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Literal
from urllib.parse import urlsplit

from app.date_time import calendar_date
from app.news_intent import NewsPeriod, explicit_news_period, news_clause
from app.schemas import SearchSource
from app.search_query import MAX_QUERY_LENGTH, local_task
from app.system_context import SystemContext, korean_date
from app.weather_dates import KST, WEATHER_TERMS, weather_clause, weather_days

TimeRange = Literal["day", "month"]
Topic = Literal["news", "weather", "law", "construction", "products"]
_TOPIC_LABELS: dict[Topic, str] = {
    "news": "뉴스", "weather": "날씨", "law": "정책·법령", "construction": "건축·공사·입찰 정보", "products": "제품·가격 정보",
}
_FRESH = re.compile(r"오늘|금일|현재|지금|최근|최신|요즘|실시간|현행|이번\s*(?:주|달|해)|\b(?:today|latest|recent|current)\b", re.I)
_NEWS = re.compile(r"뉴스(?!레터)|보도|\bnews\b", re.I)
_LAW = re.compile(r"정책|법령|법률|법규|조례|시행령|시행규칙|건축법|입법|건축물?\s*규제")
_CONSTRUCTION = re.compile(r"건축|공사|입찰|조달|공공\s*발주")
_PRODUCT = re.compile(r"제품|신제품|가격|시세|최저가|판매가|재고|\b(?:products?|price)\b", re.I)
_EXPLAIN = re.compile(r"(?:뜻|의미|정의)(?:이|가|는|를)?\s*(?:뭐|무엇|알려|설명)|(?:날씨|뉴스|법령)란\s*(?:뭐|무엇)")
_RELATIVE = re.compile(r"(?<!\w)(오늘|금일|어제|내일|모레)(?=(?:의|은|는|도|자)?(?:\W|$))")
_OFFSETS = {"오늘": 0, "금일": 0, "어제": -1, "내일": 1, "모레": 2}
_FULL_DATE = re.compile(
    r"(?<!\d)(?:[0-9]{4}\s*년\s*[0-9]{1,2}\s*월\s*[0-9]{1,2}\s*일"
    r"|[0-9]{4}\s*[-./]\s*[0-9]{1,2}\s*[-./]\s*[0-9]{1,2})(?!\d)"
)
_EFFECTIVE_DATE = re.compile(r"시행\s*(?:일\s*[:：]?\s*)?" + _FULL_DATE.pattern)
_POSTED_DATE = re.compile(r"(?:게시|발행|입력|보도|등록|공고)\s*(?:일(?:시)?\s*)?[:：]?\s*" + _FULL_DATE.pattern)
_EVENT_DATE = re.compile(r"(?:개최일|발생일|사건일|행사일)\s*[:：]?\s*" + _FULL_DATE.pattern)
_NEWS_EDITION = re.compile(r"주요뉴스|오늘의\s*뉴스|뉴스\s*(?:투데이|현장|데스크)|아침\s*뉴스|헤드라인|신문\s*1면|일\s+[^…]{1,20}\s+1면")
_WEATHER_CONDITIONS = re.compile(r"맑|구름|흐림|흐리고|비가|비\s*(?:예보|또는)|눈이|강수\s*확률|폭염|기온[^.!?]{0,16}\d+\s*(?:도|℃)")
_WEATHER_REGIONS = re.compile(
    r"(?<![가-힣])(?:서울|부산|대구|인천|광주|대전|울산|세종|제주|경기|강원|충북|충남|전북|전남|경북|경남"
    r"|[가-힣]{2,}(?:시|군|구))(?=$|[^가-힣]|의|시|도)"
)
_PLACE_BEFORE_WEATHER = re.compile(r"(?<!\w)([가-힣]{2,}?)(?:의)?\s+(?:날씨|일기\s*예보|기상\s*(?:특보|예보))")


def publication_date(value: str | None, context: SystemContext) -> date | None:
    if not value:
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        pass
    else:
        return day if day <= context.today else None

    try:
        try:
            instant = datetime.fromisoformat(value)
        except ValueError:
            instant = parsedate_to_datetime(value)
        if instant.tzinfo is not None and instant <= context.now:
            return instant.astimezone(context.now.tzinfo).date()
    except (ValueError, OverflowError):
        pass
    return None


def _dates(text: str, pattern: re.Pattern[str] = _FULL_DATE) -> set[date]:
    dates = set()
    for match in pattern.finditer(text):
        try:
            dates.add(calendar_date(match.group(), 1))
        except ValueError:
            continue
    return dates


def news_dates(source: SearchSource, context: SystemContext) -> tuple[date | None, date | None, date | None]:
    published = publication_date(source.published_date, context)
    if source.published_date and published is None:
        return None, None, None
    summary = f"{source.title} {source.content}"
    if published is None:
        published = max((day for day in _dates(summary, _POSTED_DATE) if day <= context.today), default=None)
    edition = (max((day for day in _dates(source.title) if day <= context.today), default=None)
               if _NEWS_EDITION.search(source.title) else None)
    events = _dates(summary, _EVENT_DATE)
    return published, edition, next(iter(events)) if len(events) == 1 else None


@dataclass(frozen=True, slots=True)
class FreshSearch:
    topic: Topic
    context: SystemContext
    day: date | None = None
    regions: tuple[str, ...] = ()
    news_period: NewsPeriod | None = None
    invalid_news_period: bool = False

    @property
    def time_range(self) -> TimeRange | None:
        # SearXNG skips engines without time-range support. Check news dates locally.
        if self.topic in {"law", "news"}:
            return None
        if self.day is not None:
            days_ago = (self.context.today - self.day).days
            if days_ago <= 0:
                return "day"
            if days_ago >= 30:
                return None
        return "month"

    def dated_query(self, query: str) -> str:
        if self.day is None or _dates(query):
            return query
        dated = _RELATIVE.sub(
            lambda match: (self.context.today + timedelta(days=_OFFSETS[match[0]])).isoformat(), query,
        )
        if dated == query:
            dated = f"{query} {self.day.isoformat()}"
        return dated if len(dated) <= MAX_QUERY_LENGTH else query

    def accepts(self, source: SearchSource) -> bool:
        today = self.context.today
        published = publication_date(source.published_date, self.context)
        summary = f"{source.title} {source.content}"
        if not source.content:
            return False
        if self.topic == "weather":
            target = self.day or today
            host = urlsplit(source.url).hostname or ""
            official = host in {"weather.go.kr", "kma.go.kr"} or host.endswith((".weather.go.kr", ".kma.go.kr"))
            return bool(
                official and target in _dates(summary) and _WEATHER_CONDITIONS.search(summary)
                and self.regions and all(region in summary for region in self.regions)
                and (not source.published_date or (published and abs((published - target).days) <= 1))
            )
        if self.topic == "law":
            host = urlsplit(source.url).hostname or ""
            return bool(
                host.endswith((".go.kr", ".gov"))
                and (any(effective <= today for effective in _dates(summary, _EFFECTIVE_DATE))
                     or (published and (today - published).days < 90))
            )
        publication_days = {published} if published is not None else set()
        if source.published_date is None:
            publication_days = {day for day in _dates(summary, _POSTED_DATE) if day <= today}
            if self.topic == "news" and _NEWS_EDITION.search(source.title):
                publication_days.update(day for day in _dates(source.title) if day <= today)
        if self.day is not None:
            return self.day in publication_days
        return any((today - day).days < (7 if self.topic == "news" else 30) for day in publication_days)

    def limitation(self) -> str:
        date_label = korean_date(self.day or self.context.today)
        label = _TOPIC_LABELS[self.topic]
        answer = f"{date_label} 기준 {label}의 시점을 확인할 수 있는 웹 검색 근거를 확보하지 못했습니다."
        if self.topic == "weather" and not self.regions:
            answer += " 확인할 지역의 시·군·구 이름을 알려 주세요."
        return answer

    def evidence_notice(self) -> str:
        if self.topic == "weather":
            return "날짜와 지역이 표시된 기상청 검색 요약입니다. 현재 관측값은 별도 확인이 필요합니다."
        if self.topic == "law":
            return "공식 기관의 검색 요약입니다. 실제 적용 여부는 시행일과 적용 대상까지 확인해야 합니다."
        if self.topic == "products":
            return "게시 시점이 확인된 검색 요약입니다. 현재 가격과 재고는 판매처에서 확인해야 합니다."
        if self.topic == "construction":
            return "게시 시점이 확인된 검색 요약입니다. 공고 일정과 변경 사항은 원문에서 확인해야 합니다."
        return "웹 검색 요약에서 기사 게시일 또는 뉴스 판본 날짜를 확인했습니다."


def fresh_search(question: str, context: SystemContext, *, include_weather: bool = True) -> FreshSearch | None:
    if local_task(question) or _EXPLAIN.search(question):
        return None
    relative = _RELATIVE.search(question)
    dates = _dates(question)
    day = min(dates, default=None)
    if day is None and relative:
        day = context.today + timedelta(days=_OFFSETS[relative[0]])
    if include_weather and WEATHER_TERMS.search(question):
        weather_context = SystemContext(context.now.astimezone(KST))
        clause = weather_clause(question)
        period = weather_days(clause, weather_context.now)
        regions = tuple(_WEATHER_REGIONS.findall(clause))
        if not regions and (place := _PLACE_BEFORE_WEATHER.search(clause)) and not _FRESH.fullmatch(place[1]):
            if place[1] not in _OFFSETS:
                regions = (place[1],)
        return FreshSearch("weather", weather_context, period.start, regions)
    if _NEWS.search(question):
        scoped = news_clause(question)
        try:
            requested = explicit_news_period(scoped, context.today)
        except (ValueError, OverflowError):
            return FreshSearch("news", context, invalid_news_period=True)
        if requested:
            single = requested.start if requested.start == requested.end else None
            return FreshSearch("news", context, single, news_period=requested)
        if scoped != question:
            dates = _dates(scoped)
            relative = _RELATIVE.search(scoped)
            day = min(dates, default=None)
            if day is None and relative:
                day = context.today + timedelta(days=_OFFSETS[relative[0]])
            if day is None and re.search(r"오늘|금일", question) and not re.search(r"최근|최신|요즘", scoped):
                day = context.today
        return FreshSearch("news", context, day)
    if not (day is not None or _FRESH.search(question)):
        return None
    if _LAW.search(question):
        return FreshSearch("law", context)
    if _CONSTRUCTION.search(question):
        return FreshSearch("construction", context, day)
    if _PRODUCT.search(question):
        return FreshSearch("products", context, day)
    return None
