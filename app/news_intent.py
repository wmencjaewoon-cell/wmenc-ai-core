import re
from dataclasses import dataclass
from datetime import date, timedelta

from app.date_time import CALENDAR_DATE, calendar_date, shift_months
from app.weather_dates import WEATHER_TERMS

_NEWS = re.compile(r"뉴스|보도|\bnews\b", re.I)
_JOIN = re.compile(r"\s*(?:[!?。]+|,|\s(?:그리고|또한)\s|(?:날씨|예보|기온)(?:와|과|랑|하고)\s)")
_RELATIVE_DAYS = {"그제": -2, "어제": -1, "오늘": 0, "금일": 0}
_DATE_REFERENCE = rf"(?:{CALENDAR_DATE}|{'|'.join(_RELATIVE_DAYS)})"
_CALENDAR_RANGE = re.compile(rf"(?P<start>{_DATE_REFERENCE})\s*(?:부터|[~∼–])\s*(?P<end>{_DATE_REFERENCE})(?:\s*까지)?")
_CALENDAR_DAY = re.compile(CALENDAR_DATE)
_CALENDAR_MONTH = re.compile(r"(?:(?P<year>\d{4})\s*년\s*)?(?P<month>\d{1,2})\s*월(?!\s*\d)")
_DURATION = re.compile(r"(?:최근|지난|직전)\s*(\d{1,4}|한|두|세|네)\s*(일|주|개월|달)")
_DURATION_COUNTS = {"한": 1, "두": 2, "세": 3, "네": 4}
_CALENDAR_PERIOD = re.compile(r"(이번|지난)\s*(주말|주|달|월)|(?:최근|지난)\s*일주일")
_TODAY_ONLY = re.compile(r"(?:오늘|금일)(?:자|\s*발행(?:분)?)?\s*만|(?:오늘|금일)(?:자|\s*발행(?:분)?)?\s*(?:뉴스|기사)\s*만")


@dataclass(frozen=True, slots=True)
class NewsPeriod:
    start: date
    end: date

    def includes(self, day: date) -> bool:
        return self.start <= day <= self.end

    @classmethod
    def recent(cls, today: date, days: int) -> "NewsPeriod":
        return cls(today - timedelta(days=days - 1), today)


def news_clause(text: str) -> str:
    if WEATHER_TERMS.search(text):
        for part in _JOIN.split(text):
            if _NEWS.search(part) and not WEATHER_TERMS.search(part):
                return part.strip()
    return text


def explicit_news_period(text: str, today: date) -> NewsPeriod | None:
    if match := _CALENDAR_RANGE.search(text):
        first, last = match["start"], match["end"]
        start = today + timedelta(days=_RELATIVE_DAYS[first]) if first in _RELATIVE_DAYS else calendar_date(first, today.year)
        end = today + timedelta(days=_RELATIVE_DAYS[last]) if last in _RELATIVE_DAYS else calendar_date(last, start.year)
        if end < start and start.month == 12 and end.month == 1 and len(re.findall(r"\d+", match["end"])) == 2:
            end = calendar_date(match["end"], start.year + 1)
        if end < start:
            raise ValueError("reversed news period")
        return NewsPeriod(start, end)
    if match := _CALENDAR_DAY.search(text):
        day = calendar_date(match[0], today.year)
        return NewsPeriod(day, day)
    if match := _DURATION.search(text):
        count = int(match[1]) if match[1].isdigit() else _DURATION_COUNTS[match[1]]
        if count < 1:
            raise ValueError("empty news period")
        if match[2] in {"일", "주"}:
            return NewsPeriod.recent(today, count * (7 if match[2] == "주" else 1))
        return NewsPeriod(shift_months(today, -count) + timedelta(days=1), today)
    if match := _CALENDAR_PERIOD.search(text):
        if match[1] is None:
            return NewsPeriod.recent(today, 7)
        last = match[1] == "지난"
        if match[2] in {"주", "주말"}:
            monday = today - timedelta(days=today.weekday())
            if match[2] == "주말":
                days = -2 if last else 5
                return NewsPeriod(monday + timedelta(days=days), monday + timedelta(days=days + 1))
            return NewsPeriod(monday - timedelta(days=7), monday - timedelta(days=1)) if last else NewsPeriod(monday, today)
        first = today.replace(day=1)
        return NewsPeriod(shift_months(first, -1), first - timedelta(days=1)) if last else NewsPeriod(first, today)
    if match := _CALENDAR_MONTH.search(text):
        first = date(int(match["year"]) if match["year"] else today.year, int(match["month"]), 1)
        return NewsPeriod(first, shift_months(first, 1) - timedelta(days=1))
    if re.search(r"(?<![가-힣])어제(?:자|의|는|\s|$)", text):
        day = today - timedelta(days=1)
        return NewsPeriod(day, day)
    return NewsPeriod(today, today) if _TODAY_ONLY.search(text) else None
