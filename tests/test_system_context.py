import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from app.config import Settings
from app.date_time import date_time_answer
from app.system_context import SystemContext

SEOUL = ZoneInfo("Asia/Seoul")


class SystemContextTests(unittest.TestCase):
    def test_server_prompt_includes_korean_calendar_and_offset(self):
        context = SystemContext(datetime(2026, 12, 10, 0, 1, 2, tzinfo=SEOUL))
        instruction, raw_clock = context.system_prompt().splitlines()
        self.assertIn("대화 기록과 검색 요약", instruction)
        self.assertEqual(json.loads(raw_clock), {
            "year": 2026, "month": 12, "day": 10, "weekday": "목요일",
            "hour": 0, "minute": 1, "second": 2, "timezone": "Asia/Seoul",
            "iso_date": "2026-12-10", "iso_datetime": "2026-12-10T00:01:02+09:00",
        })

    def test_default_alternate_and_invalid_timezone_configuration(self):
        self.assertEqual(Settings().system_timezone, SEOUL)
        self.assertEqual(Settings(WM_AI_TIMEZONE="America/Los_Angeles").system_timezone.key, "America/Los_Angeles")
        with self.assertRaises(ValidationError):
            Settings(WM_AI_TIMEZONE="Invalid/Timezone")

    def test_same_instant_has_different_dates_in_seoul_and_utc(self):
        instant = datetime(2026, 12, 31, 15, 0, tzinfo=timezone.utc)
        seoul = SystemContext(instant.astimezone(SEOUL))
        utc = SystemContext(instant.astimezone(ZoneInfo("UTC")))
        self.assertEqual(date_time_answer("오늘 날짜", seoul), "오늘은 2027년 1월 1일 금요일입니다.")
        self.assertEqual(date_time_answer("오늘 날짜", utc), "오늘은 2026년 12월 31일 목요일입니다.")

    def test_dst_keeps_offset_when_local_clock_repeats(self):
        zone = ZoneInfo("America/Los_Angeles")
        before = SystemContext(datetime(2026, 11, 1, 8, 30, tzinfo=timezone.utc).astimezone(zone))
        after = SystemContext(datetime(2026, 11, 1, 9, 30, tzinfo=timezone.utc).astimezone(zone))
        self.assertIn("2026-11-01T01:30:00-07:00", before.system_prompt())
        self.assertIn("2026-11-01T01:30:00-08:00", after.system_prompt())

    def test_calendar_questions_phrasing_and_relative_dates(self):
        context = SystemContext(datetime(2024, 3, 1, 9, 8, 7, tzinfo=SEOUL))
        examples = {
            "오늘이 몇년 몇월 몇일이야?": "오늘은 2024년 3월 1일 금요일입니다.",
            "오늘은 몇 년 몇 월 며칠인가요?": "오늘은 2024년 3월 1일 금요일입니다.",
            "오늘 날짜가 어떻게 돼?": "오늘은 2024년 3월 1일 금요일입니다.",
            "오늘 무슨 요일인지 알려 주세요": "2024년 3월 1일 금요일입니다.",
            "오늘 요일이 뭐야?": "2024년 3월 1일 금요일입니다.",
            "어제 날짜 알려 줘": "어제는 2024년 2월 29일 목요일입니다.",
            "내일은 며칠이야?": "내일은 2024년 3월 2일 토요일입니다.",
            "이번 달은 몇 월이야?": "이번 달은 2024년 3월입니다.",
            "올해가 몇 년도야?": "올해는 2024년입니다.",
            "지금 몇 시 몇 분 몇 초야?": "현재 9시 8분 7초입니다. (Asia/Seoul)",
            "현재 시간은?": "현재 9시 8분 7초입니다. (Asia/Seoul)",
            "2024년 2월 29일은 무슨 요일이었어?": "2024년 2월 29일 목요일입니다.",
            "２월 ２９일 요일을 알려주세요": "2024년 2월 29일 목요일입니다.",
            "오늘부터 2024-03-05까지 며칠 남았어?": "2024년 3월 5일 화요일까지 4일 남았습니다.",
            "2024.3.1까지 남은 일수": "2024년 3월 1일 금요일까지 0일 남았습니다.",
            "2024년 2월 29일까지 며칠 남았나요?": "2024년 2월 29일 목요일부터 오늘까지 1일이 지났습니다.",
        }
        for question, answer in examples.items():
            with self.subTest(question=question):
                self.assertEqual(date_time_answer(question, context), answer)

    def test_end_of_year_and_invalid_calendar_days(self):
        new_year_eve = SystemContext(datetime(2026, 12, 31, 23, 59, 59, tzinfo=SEOUL))
        new_year = SystemContext(datetime(2027, 1, 1, 0, 0, tzinfo=SEOUL))
        self.assertEqual(date_time_answer("내일 날짜", new_year_eve), "내일은 2027년 1월 1일 금요일입니다.")
        self.assertEqual(date_time_answer("어제 날짜", new_year), "어제는 2026년 12월 31일 목요일입니다.")
        for question in ("2100-02-29는 무슨 요일이야?", "2028년 4월 31일까지 남은 일수", "2026-13-10 요일"):
            with self.subTest(question=question):
                self.assertIn("날짜가 달력에 없습니다", date_time_answer(question, new_year))

    def test_complete_meaning_required(self):
        context = SystemContext(datetime(2026, 12, 10, tzinfo=SEOUL))
        for question in (
            "오늘 날짜랑 오늘 뉴스 알려줘", "안녕, 너는 누구야?", "오늘 날짜를 일본어로 말하는 법",
            "오늘 날짜를 알려줘. 그리고 파이썬을 설명해 줘", "달력에서 오늘 날짜가 왜 다른지 설명해 줘",
            "지금 몇 시야? 뉴욕에서도 알려줘", "오늘 무슨 요일인지 묻는 문장을 번역해 줘",
        ):
            with self.subTest(question=question):
                self.assertIsNone(date_time_answer(question, context))

    def test_packaged_iana_database_supports_windows_without_system_tzfiles(self):
        code = (
            "from zoneinfo import TZPATH; assert not TZPATH; "
            "from datetime import datetime; from app.config import Settings; "
            "from app.date_time import date_time_answer; from app.system_context import SystemContext; "
            "zone = Settings().system_timezone; "
            "context = SystemContext(datetime(2026, 12, 10, tzinfo=zone)); "
            "print(date_time_answer('오늘 날짜', context)); print(context.now.isoformat())"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], check=True, capture_output=True, encoding="utf-8",
            env={**os.environ, "PYTHONTZPATH": "", "PYTHONIOENCODING": "utf-8"},
        )
        self.assertEqual(result.stdout.splitlines(), ["오늘은 2026년 12월 10일 목요일입니다.", "2026-12-10T00:00:00+09:00"])
