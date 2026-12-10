import re
from datetime import date, timedelta

from app.search_query import normalize_query
from app.system_context import SystemContext, korean_date, korean_weekday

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


def calendar_date(text: str, default_year: int) -> date:
    """Parse a CALENDAR_DATE match using the local year for month/day expressions."""
    numbers = [int(value) for value in re.findall(r"[0-9]+", text)]
    if len(numbers) == 2:
        numbers.insert(0, default_year)
    return date(*numbers)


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
