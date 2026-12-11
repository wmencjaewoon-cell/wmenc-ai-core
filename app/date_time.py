import re
from calendar import monthrange
from datetime import date, timedelta
from fractions import Fraction

from app.calculation_values import calculation_error, decimal_text
from app.search_query import normalize_query
from app.system_context import SystemContext, korean_date, korean_weekday
from app.tool_schema import CalculationResult

CALENDAR_DATE = (
    r"(?:[0-9]{4}\s*년\s*[0-9]{1,2}\s*월\s*[0-9]{1,2}\s*일"
    r"|[0-9]{4}[-./][0-9]{1,2}[-./][0-9]{1,2}|[0-9]{1,2}\s*월\s*[0-9]{1,2}\s*일)"
)
_REPLY = (
    r"(?:\s*(?:이야|야|예요|이에요|이죠|이니|인가요?|입니까|인지|지|죠|이었어(?:요)?|이었나요|일까(?:요)?"
    r"|[은는이가]?\s*(?:뭐야|뭐예요|뭔가요|어떻게\s*(?:돼요?|되나요))))?"
    r"(?:\s*(?:알려|말해|확인해|계산해)\s*(?:줘요?|주세요|줄래요?|주실래요|주시겠어요))?"
)
_DAY = r"(?P<day>오늘|금일|어제|내일)"
_DATE_QUESTION = re.compile(
    rf"{_DAY}(?:이|은|는|의)?\s*(?:날짜(?:를)?|(?:몇\s*년\s*)?몇\s*월(?:\s*(?:몇\s*일|며칠))?"
    rf"|몇\s*일|며칠){_REPLY}"
    rf"|(?:지금|현재)(?:의)?\s*날짜(?:를)?{_REPLY}"
)
_WEEKDAY_QUESTION = re.compile(
    rf"(?:{_DAY}(?:이|은|는|의)?|(?P<date>{CALENDAR_DATE})(?:이|은|는|의)?)\s*"
    rf"(?:(?:무슨|어떤|몇)\s*)?요일(?:을)?{_REPLY}"
)
_CLOCK_QUESTION = re.compile(
    rf"(?:지금|현재)(?:은|는|의|이)?\s*(?:시간[은을]?|시각[은을]?|몇\s*시"
    rf"(?:\s*몇\s*분)?(?:\s*몇\s*초)?){_REPLY}"
)
_MONTH_QUESTION = re.compile(rf"이번\s*달(?:이|은|의)?\s*(?:몇\s*월(?:달)?)?{_REPLY}")
_YEAR_QUESTION = re.compile(rf"올해(?:가|는|의)?\s*(?:몇\s*년(?:도)?)?{_REPLY}")
_UNTIL_QUESTION = re.compile(
    rf"(?:오늘부터\s*)?(?P<date>{CALENDAR_DATE})\s*까지\s*"
    rf"(?:(?:며칠|몇\s*일)(?:이|이나|을)?\s*남(?:았(?:어|어요|니|나요|습니까|는지)|아\s*있(?:어|어요|나요))"
    rf"|남은\s*(?:일수|날짜\s*수)|며칠\s*남음|몇\s*일\s*남음){_REPLY}"
)
_DAY_OFFSETS = {"어제": -1, "내일": 1}
_DAY_COUNT = r"(?:며\s*칠|몇\s*일|몇\s*날|얼마(?:나)?)"
_REMAINING = (
    rf"(?:{_DAY_COUNT}(?:이|이나)?\s*남(?:았(?:어(?:요)?|니|나요|습니까|는지)|아\s*있(?:어(?:요)?|나요))"
    rf"|{_DAY_COUNT}\s*남음|남은\s*(?:일수|날짜\s*수|기간)(?:이|가|를)?)"
)
_PERIOD = r"올해|금년|이번\s*(?:달|달력\s*월|월)|이달"
_PERIOD_REMAINING = re.compile(rf"(?P<period>{_PERIOD})(?:은|는|가|의)?\s*{_REMAINING}{_REPLY}")
_ELAPSED = re.compile(
    rf"(?P<period>{_PERIOD})(?:은|는|가|의)?\s*(?P<quantity>{_DAY_COUNT}|몇\s*(?:퍼센트|프로|%))"
    rf"(?:나|가|이)?\s*(?:지났(?:어(?:요)?|니|나요|습니까|는지)|경과했(?:어(?:요)?|나요)|경과){_REPLY}"
)
_NAMED_TARGET = r"크리스마스|성탄절|내년(?:\s*1\s*월\s*1\s*일)?|(?:다가오는\s*)?새해|신년|연말|올해\s*말|월말|이번\s*달\s*말|다음\s*달"
_TARGET_REMAINING = re.compile(rf"(?:(?:오늘|현재)\s*기준(?:으로)?\s*)?(?P<target>{_NAMED_TARGET})\s*까지\s*{_REMAINING}{_REPLY}")
_EXPLICIT_REMAINING = re.compile(rf"(?:오늘부터\s*)?(?P<target>{CALENDAR_DATE})\s*까지\s*{_REMAINING}{_REPLY}")
_ANCHOR = rf"(?:{CALENDAR_DATE}|오늘|금일|어제|내일)"
_DATE_SHIFT = re.compile(
    rf"(?:(?P<start>{_ANCHOR})(?:\s*기준(?:으로)?|\s*부터|\s*에서)\s*)?"
    rf"(?P<count>\d+(?:,\d{{3}})*|한|두|세|네|다섯|열)\s*(?P<unit>일|주|개월|달|년)\s*"
    rf"(?P<direction>뒤|후|전)(?:에는|은|는|의)?\s*(?:날짜[을를은는]?|언제|{_DAY_COUNT}|몇\s*월\s*며칠)?{_REPLY}"
)
_INTERVAL = re.compile(
    rf"(?P<start>{_ANCHOR})\s*(?P<connector>부터|에서|와|과|~|∼|–|—)\s*(?P<end>{_ANCHOR})"
    rf"\s*(?:까지|\s*사이)(?:는|의|에)?\s*(?:기간|일수|날짜\s*차이|차이)?"
    rf"(?:은|는|가|이|를|을)?\s*(?:얼마(?:야|예요|인가요)?|{_DAY_COUNT}(?:이야|예요|인지)?)?{_REPLY}"
)
_MISSING_INTERVAL = re.compile(rf"두\s*날짜\s*사이(?:의)?\s*(?:기간|일수|차이)(?:은|는|를)?\s*(?:얼마(?:야|인가요)?|{_DAY_COUNT})?{_REPLY}")
_INCLUSION = re.compile(r"(?<!\S)\(?\s*(?:오늘(?:을|은)?|시작일(?:을|은)?|종료일(?:을|은)?|양끝)\s*(?:포함|제외)(?:해서|하고|하여|한|으로)?\s*\)?(?=\s|$|[,，])")
_KOREAN_COUNTS = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "열": 10}


def calendar_date(text: str, default_year: int) -> date:
    """Parse a CALENDAR_DATE match using the local year for month/day expressions."""
    numbers = [int(value) for value in re.findall(r"[0-9]+", text)]
    if len(numbers) == 2:
        numbers.insert(0, default_year)
    return date(*numbers)


def _anchor(text: str, today: date) -> date:
    if text in {"오늘", "금일", *_DAY_OFFSETS}:
        return today + timedelta(days=_DAY_OFFSETS.get(text, 0))
    return calendar_date(text, today.year)


def _period_dates(word: str, today: date) -> tuple[str, date, date]:
    if word in {"올해", "금년"}:
        return "올해", today.replace(month=1, day=1), today.replace(month=12, day=31)
    return "이번 달", today.replace(day=1), today.replace(day=monthrange(today.year, today.month)[1])


def _remaining(label: str, start: date, end: date) -> CalculationResult:
    days = (end - start).days
    return CalculationResult(
        operation="remaining_days", answer=f"{label}({end:%Y-%m-%d})까지 오늘 제외 {days}일, 오늘 포함 {days + 1}일 남았습니다.",
        values={"start_date": start.isoformat(), "target_date": end.isoformat(), "days_excluding_today": days,
                "days_including_today": days + 1},
    )


def _shift_months(start: date, months: int) -> date:
    year, month_index = divmod(start.year * 12 + start.month - 1 + months, 12)
    if not 1 <= year <= 9999:
        raise OverflowError
    month = month_index + 1
    return date(year, month, min(start.day, monthrange(year, month)[1]))


def date_calculation(question: str, context: SystemContext) -> CalculationResult | None:
    text = " ".join(_INCLUSION.sub(" ", normalize_query(question)).strip(" ,.!?。").split())
    today = context.today
    if match := _PERIOD_REMAINING.fullmatch(text):
        label, _, end = _period_dates(match["period"], today)
        return _remaining("연말" if label == "올해" else "이번 달 말", today, end)

    if match := _ELAPSED.fullmatch(text):
        label, start, end = _period_dates(match["period"], today)
        total = (end - start).days + 1
        days = (today - start).days
        particle = "는" if label == "올해" else "은"
        values = {"total_days": total, "days_excluding_today": days, "days_including_today": days + 1,
                  "as_of_date": today.isoformat()}
        if re.search(r"퍼센트|프로|%", match["quantity"]):
            completed = decimal_text(Fraction(days * 100, total), 2)
            with_today = decimal_text(Fraction((days + 1) * 100, total), 2)
            return CalculationResult(
                operation="elapsed_percent",
                answer=f"{label}{particle} 총 {total}일입니다. 오늘 제외 약 {completed}%, 오늘 포함 약 {with_today}% 지났습니다.",
                values={**values, "percent_excluding_today": completed, "percent_including_today": with_today},
            )
        return CalculationResult(operation="elapsed_days",
                                 answer=f"{label}{particle} 오늘 제외 {days}일, 오늘 포함 {days + 1}일 지났습니다.", values=values)

    if match := _TARGET_REMAINING.fullmatch(text):
        word = re.sub(r"\s+", "", match["target"])
        try:
            if word in {"크리스마스", "성탄절"}:
                target = today.replace(month=12, day=25)
                return _remaining(word, today, target if target >= today else target.replace(year=today.year + 1))
            if word in {"연말", "올해말", "월말", "이번달말"}:
                _, _, target = _period_dates("올해" if word in {"연말", "올해말"} else "이달", today)
                return _remaining("연말" if word in {"연말", "올해말"} else "이번 달 말", today, target)
            label = "다음 달 첫날" if word == "다음달" else "새해 첫날"
            target = _shift_months(today.replace(day=1), 1) if word == "다음달" else date(today.year + 1, 1, 1)
            distance = (target - today).days
        except (ValueError, OverflowError):
            return calculation_error("remaining_days", "date_range")
        return CalculationResult(
            operation="days_to_period_start",
            answer=(f"{label}({target:%Y-%m-%d})까지 날짜 차이는 {distance}일입니다. "
                    f"{label} 전까지는 오늘 제외 {distance - 1}일, 오늘 포함 {distance}일 남았습니다."),
            values={"start_date": today.isoformat(), "target_date": target.isoformat(), "date_difference_days": distance,
                    "days_before_target_excluding_today": distance - 1, "days_before_target_including_today": distance},
        )

    if match := _EXPLICIT_REMAINING.fullmatch(text):
        try:
            target = calendar_date(match["target"], today.year)
        except ValueError:
            return calculation_error("remaining_days", "invalid_date")
        if target >= today:
            return _remaining("목표 날짜", today, target)
        days = (today - target).days
        return CalculationResult(operation="remaining_days", answer=f"{target:%Y-%m-%d}부터 오늘까지 날짜 차이는 {days}일입니다.",
                                 values={"target_date": target.isoformat(), "elapsed_days": days})

    if match := _DATE_SHIFT.fullmatch(text):
        raw_count = match["count"].replace(",", "")
        if len(raw_count) > 7:
            return calculation_error("date_shift", "calculation_limit")
        count = _KOREAN_COUNTS[raw_count] if raw_count in _KOREAN_COUNTS else int(raw_count)
        try:
            start = _anchor(match["start"], today) if match["start"] else today
        except ValueError:
            return calculation_error("date_shift", "invalid_date")
        offset = -count if match["direction"] == "전" else count
        unit = match["unit"]
        try:
            end = (_shift_months(start, offset * (12 if unit == "년" else 1)) if unit in {"년", "개월", "달"}
                   else start + timedelta(days=offset * (7 if unit == "주" else 1)))
        except OverflowError:
            return calculation_error("date_shift", "date_range")
        return CalculationResult(operation="date_shift", answer=f"{start:%Y-%m-%d}에서 {count}{unit} {match['direction']}는 {korean_date(end)}입니다.",
                                 values={"start_date": start.isoformat(), "result_date": end.isoformat(), "offset": offset, "unit": unit})

    if match := _INTERVAL.fullmatch(text):
        try:
            start, end = sorted((_anchor(match["start"], today), _anchor(match["end"], today)))
        except ValueError:
            return calculation_error("date_interval", "invalid_date")
        days = (end - start).days
        return CalculationResult(
            operation="date_interval", answer=f"{start:%Y-%m-%d}과 {end:%Y-%m-%d}의 날짜 차이는 {days}일입니다. 시작일과 종료일을 모두 포함하면 {days + 1}일입니다.",
            values={"start_date": start.isoformat(), "end_date": end.isoformat(), "date_difference_days": days,
                    "inclusive_days": days + 1},
        )
    if _MISSING_INTERVAL.fullmatch(text):
        return calculation_error("date_interval", "missing_dates")
    return None


def date_time_answer(question: str, context: SystemContext) -> str | None:
    text = normalize_query(question).rstrip(" .?!。")
    today = context.today

    if _CLOCK_QUESTION.fullmatch(text):
        now = context.now
        return f"현재 {now.hour}시 {now.minute}분 {now.second}초입니다. ({context.timezone})"
    if _MONTH_QUESTION.fullmatch(text):
        return f"이번 달은 {today.year}년 {today.month}월입니다."
    if _YEAR_QUESTION.fullmatch(text):
        return f"올해는 {today.year}년입니다."

    if match := _DATE_QUESTION.fullmatch(text):
        word = match["day"]
        day = today + timedelta(days=_DAY_OFFSETS.get(word, 0))
        label = word or "오늘"
        particle = "는" if label == "어제" else "은"
        return f"{label}{particle} {korean_date(day)}입니다."
    if match := _WEEKDAY_QUESTION.fullmatch(text):
        if match["date"] is None:
            day = today + timedelta(days=_DAY_OFFSETS.get(match["day"], 0))
        else:
            try:
                day = calendar_date(match["date"], today.year)
            except ValueError:
                return "입력하신 날짜가 달력에 없습니다. 연도, 월, 일을 확인해 주세요."
        return f"{korean_date(day)}입니다."
    if match := _UNTIL_QUESTION.fullmatch(text):
        try:
            target = calendar_date(match["date"], today.year)
        except ValueError:
            return "입력하신 날짜가 달력에 없습니다. 연도, 월, 일을 확인해 주세요."
        days = (target - today).days
        if days < 0:
            return f"{korean_date(target)}부터 오늘까지 {abs(days)}일이 지났습니다."
        return f"{korean_date(target)}까지 {days}일 남았습니다."
    return None
