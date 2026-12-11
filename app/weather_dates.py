import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.date_time import calendar_date

KST = ZoneInfo("Asia/Seoul")
WEATHER_TERMS = re.compile(
    r"날씨|일기\s*예보|기상\s*(?:예보|특보)|기온(?!\s*(?:센서|측정기))|강수\s*확률"
    r"|(?:비|눈)(?:가|이)?\s*(?:올까|올까요|오나|와(?:요)?(?![가-힣])|옵니까|올지|올\s*예정)|\bweather\b", re.I,
)
_CLAUSE = re.compile(r"[!?。\n]+|(?<!\d)\.(?=\s)|[,;]\s*|(?<!\S)(?:그리고|또한|그런데)\s+"
                     r"|(?<=날씨|예보|기온)(?:와|과|랑|하고)\s+")
_DAY_NAMES = {"어제": -1, "오늘": 0, "금일": 0, "내일": 1, "모레": 2, "글피": 3, "그글피": 4}
_NATIVE_DAYS = dict(zip("하루 이틀 사흘 나흘 닷새 엿새 이레 여드레 아흐레 열흘".split(), range(1, 11), strict=True))
_NAMED = r"그글피|글피|모레|내일|오늘|금일|어제"
_CALENDAR = (
    r"(?:(?:\d{4}\s*년\s*)?\d{1,2}\s*월\s*\d{1,2}\s*일"
    r"|\d{4}\s*[-./]\s*\d{1,2}\s*[-./]\s*\d{1,2})"
)
_DAY_REFERENCE = rf"(?:{_CALENDAR}|{_NAMED})"
_DAY = re.compile(rf"(?<![가-힣0-9]){_DAY_REFERENCE}(?!\d)")
_COUNT = r"(?:\d{1,3}\s*일|" + "|".join(_NATIVE_DAYS) + ")"
_SPAN = re.compile(
    rf"(?<!\w)(?:"
    rf"(?:향후|앞으로|다가오는|다음|내일부터|오늘부터)\s*(?P<direct>{_COUNT})\s*(?:간|동안|치)?"
    rf"|(?P<tagged>{_COUNT})\s*(?:간|동안|치|(?=예보|날씨)))"
)
_AFTER = re.compile(rf"(?<![가-힣0-9])({_COUNT})\s*(?:후|뒤)")
_ONE_WEEK_AFTER = re.compile(r"(?:일주일|한\s*주|1\s*주)\s*(?:뒤|후)")
_WEEKDAYS = "월화수목금토일"
_WEEKDAY = rf"[{_WEEKDAYS}]요일"
_WEEK = re.compile(rf"(?:(?:이번|다음)\s*)?주말|(?:이번|다음)\s*주(?:\s*(?:{_WEEKDAY}|주말))?")
_RANGE_ENDPOINT = rf"(?:{_DAY_REFERENCE}|{_WEEK.pattern}|{_WEEKDAY})"
_RANGE = re.compile(rf"(?<![가-힣0-9])(?P<start>{_RANGE_ENDPOINT})\s*부터\s*(?P<end>{_RANGE_ENDPOINT})\s*까지")
_HOUR = re.compile(r"(?:(오전|오후|아침|저녁)\s*)?(?<!\d)(\d{1,2})\s*시(?:\s*(\d{1,2})\s*분)?(?:에|쯤|경)?(?![가-힣])")
_NEAR = re.compile(r"지금|현재|초단기|시간대별|시간별|몇\s*시간|(?<!\d)\d{1,2}\s*시(?![가-힣])")


def weather_clause(text: str) -> str:
    clauses = [clause.strip() for clause in _CLAUSE.split(text) if clause.strip()]
    return next((clause for clause in clauses if WEATHER_TERMS.search(clause)), text)


@dataclass(frozen=True, slots=True)
class WeatherDays:
    start: date
    end: date
    near_term: bool = False
    hour: int | None = None
    minute: int = 0
    invalid: bool = False


def _reference_day(value: str, today: date) -> date:
    if value in _DAY_NAMES:
        return today + timedelta(days=_DAY_NAMES[value])
    target = calendar_date(value, today.year)
    if len(re.findall(r"\d+", value)) == 2 and target < today and (today - target).days > 340:
        return calendar_date(value, today.year + 1)
    return target


def _week_bounds(value: str, today: date) -> tuple[date, date]:
    monday = today - timedelta(days=today.weekday())
    if value.startswith("다음"):
        monday += timedelta(days=7)
    if value.endswith("주말"):
        return max(today, monday + timedelta(days=5)), monday + timedelta(days=6)
    if value.endswith("요일"):
        day = monday + timedelta(days=_WEEKDAYS.index(value[-3]))
        return day, day
    return max(today, monday), monday + timedelta(days=6)


def _endpoint_bounds(value: str, today: date, *, start: date | None = None) -> tuple[date, date]:
    if _WEEK.fullmatch(value):
        return _week_bounds(value, today)
    anchor = start or today
    if value.endswith("요일"):
        # An unqualified end weekday follows the start date's week, including a possible rollover.
        day = anchor + timedelta(days=(_WEEKDAYS.index(value[0]) - anchor.weekday()) % 7)
    else:
        day = _reference_day(value, today if value in _DAY_NAMES else anchor)
    return day, day


def _count(value: str) -> int:
    return _NATIVE_DAYS[value] if value in _NATIVE_DAYS else int(value.removesuffix("일").strip())


def weather_days(text: str, now: datetime) -> WeatherDays:
    today = now.astimezone(KST).date()
    text = weather_clause(text)
    try:
        if bounds := _RANGE.search(text):
            start, _ = _endpoint_bounds(bounds["start"], today)
            _, end = _endpoint_bounds(bounds["end"], today, start=start)
            if start > end:
                return WeatherDays(start, end, invalid=True)
        else:
            references = list(_DAY.finditer(text))
            dates = [_reference_day(match[0], today) for match in references]
            explicit_dates = [match for match in references if match[0] not in _DAY_NAMES]
            span = next((match for match in _SPAN.finditer(text) if not any(
                day.start() < match.end() and day.end() > match.start() for day in explicit_dates
            )), None)
            if span:
                count = _count(span["direct"] or span["tagged"])
                first = dates[0] if dates else today
                if first == today and "오늘 제외" in text:
                    first += timedelta(days=1)
                return WeatherDays(first, first + timedelta(days=max(0, count - 1)), invalid=count < 1)
            if dates:
                start, end = min(dates), max(dates)
            elif week := _WEEK.search(text):
                start, end = _week_bounds(week[0], today)
            elif _ONE_WEEK_AFTER.search(text):
                start = end = today + timedelta(days=7)
            elif after := _AFTER.search(text):
                start = end = today + timedelta(days=_count(after[1]))
            else:
                start = end = today
    except (ValueError, OverflowError):
        return WeatherDays(today, today, invalid=True)

    if start == end and (clock := _HOUR.search(text)):
        hour, minute = int(clock[2]), int(clock[3] or "0")
        if clock[1]:
            hour = hour % 12 + (12 if clock[1] in {"오후", "저녁"} else 0) if 1 <= hour <= 12 else 24
        return WeatherDays(start, end, start == today, hour, minute, not (hour < 24 and minute < 60))
    return WeatherDays(start, end, start == today == end and bool(_NEAR.search(text)))


def without_weather_time(text: str) -> str:
    text = weather_clause(text)
    for pattern in (_RANGE, _DAY, _SPAN, _AFTER, _ONE_WEEK_AFTER, _WEEK, _HOUR):
        text = pattern.sub(" ", text)
    return re.sub(r"오늘부터|내일부터|지금|현재|시간대별|시간별|향후|앞으로", " ", text)
