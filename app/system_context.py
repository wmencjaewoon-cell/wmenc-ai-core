import json
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

DEFAULT_TIMEZONE = "Asia/Seoul"
_WEEKDAYS = ("월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일")


def korean_weekday(day: date) -> str:
    return _WEEKDAYS[day.weekday()]


def korean_date(day: date) -> str:
    return f"{day.year}년 {day.month}월 {day.day}일 {korean_weekday(day)}"


@dataclass(frozen=True, slots=True)
class SystemContext:
    now: datetime

    @classmethod
    def capture(cls, timezone: ZoneInfo | str = DEFAULT_TIMEZONE) -> "SystemContext":
        zone = ZoneInfo(timezone) if isinstance(timezone, str) else timezone
        return cls(datetime.now(zone))

    @property
    def today(self) -> date:
        return self.now.date()

    @property
    def timezone(self) -> str:
        return str(self.now.tzinfo)

    def system_prompt(self) -> str:
        fields = {
            "year": self.now.year,
            "month": self.now.month,
            "day": self.now.day,
            "weekday": korean_weekday(self.today),
            "hour": self.now.hour,
            "minute": self.now.minute,
            "second": self.now.second,
            "timezone": self.timezone,
            "iso_date": self.today.isoformat(),
            "iso_datetime": self.now.isoformat(timespec="seconds"),
        }
        return (
            "요청 시점의 서버 시각입니다. 현재 날짜와 상대 날짜는 이 값과 시간대로 판단하세요. "
            "대화 기록과 검색 요약에 적힌 날짜는 해당 내용의 날짜로 해석하세요.\n"
            + json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
        )
