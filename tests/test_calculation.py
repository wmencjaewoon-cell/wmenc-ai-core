import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.calculation import plan_calculations
from app.date_time import date_calculation
from app.system_context import SystemContext


SEOUL = ZoneInfo("Asia/Seoul")
CLOCK = SystemContext(datetime(2026, 12, 10, 12, tzinfo=SEOUL))


class CalculationTests(unittest.TestCase):
    def result(self, question, context=CLOCK):
        calculation = plan_calculations(question, context)
        self.assertFalse(calculation.remainder)
        self.assertEqual(len(calculation.results), 1)
        return calculation.results[0]

    def test_year_end_and_new_year_are_distinct(self):
        for question in ("올해 며칠 남았어?", "올해 몇일 남았어", "금년 남은 일수를 계산해 줘", "연말까지 몇 일 남았나요?"):
            with self.subTest(question=question):
                result = self.result(question)
                self.assertEqual(result.values["days_excluding_today"], 21)
                self.assertEqual(result.values["days_including_today"], 22)
                self.assertEqual(result.values["target_date"], "2026-12-31")
        result = self.result("내년까지 며칠 남았어?")
        self.assertEqual(result.values["target_date"], "2027-01-01")
        self.assertEqual(result.values["date_difference_days"], 22)
        self.assertEqual(result.values["days_before_target_excluding_today"], 21)

    def test_month_elapsed_days_and_percent_in_leap_year(self):
        context = SystemContext(datetime(2024, 2, 29, tzinfo=SEOUL))
        result = self.result("이번 달 며칠 남았어?", context)
        self.assertEqual(result.values["days_excluding_today"], 0)
        self.assertEqual(result.values["days_including_today"], 1)
        result = self.result("올해 며칠 지났어?", context)
        self.assertEqual(result.values["total_days"], 366)
        self.assertEqual(result.values["days_excluding_today"], 59)
        result = self.result("올해 몇 퍼센트 지났어?", context)
        self.assertEqual(result.values["percent_excluding_today"], "16.12")
        self.assertEqual(result.values["percent_including_today"], "16.39")

    def test_correct_calendar_day_depends_on_configured_timezone(self):
        instant = datetime(2026, 12, 31, 15, tzinfo=timezone.utc)
        utc = self.result("올해 며칠 남았어?", SystemContext(instant))
        seoul = self.result("올해 며칠 남았어?", SystemContext(instant.astimezone(SEOUL)))
        self.assertEqual(utc.values["days_excluding_today"], 0)
        self.assertEqual(seoul.values["days_excluding_today"], 364)
        context = SystemContext(datetime(2026, 12, 31, 23, 59, 59, tzinfo=SEOUL))
        self.assertEqual(self.result("새해까지 몇일 남았어?", context).values["date_difference_days"], 1)

    def test_christmas_rolls_over_and_exact_target_includes_today(self):
        self.assertEqual(self.result("크리스마스까지 며칠 남았어?").values["days_excluding_today"], 15)
        context = SystemContext(datetime(2026, 12, 26, tzinfo=SEOUL))
        self.assertEqual(self.result("성탄절까지 몇일 남았나요?", context).values["target_date"], "2027-12-25")
        self.assertEqual(self.result("오늘부터 12월 25일까지 남은 일수").values["days_including_today"], 16)

    def test_shift_days_weeks_and_months(self):
        expected = {
            "오늘부터 100일 뒤는 언제야?": "2027-03-20",
            "3개월 뒤는 언제야?": "2027-03-10",
            "2024년 1월 31일부터 한 달 뒤의 날짜는?": "2024-02-29",
            "2024년 2월 29일에서 1년 뒤는 언제야?": "2025-02-28",
            "내일부터 2주 뒤는 언제야?": "2026-12-25",
            "2주 전은 언제야?": "2026-11-26",
        }
        for question, end in expected.items():
            with self.subTest(question=question):
                self.assertEqual(self.result(question).values["result_date"], end)

    def test_interval_endpoint_inclusion_and_invalid_dates(self):
        for text in ("2026-12-10부터 2027-01-01까지 기간은 얼마야?", "2027년 1월 1일과 2026년 12월 10일 사이의 기간은 얼마야?"):
            result = self.result(text)
            self.assertEqual(result.values["date_difference_days"], 22)
            self.assertEqual(result.values["inclusive_days"], 23)
        self.assertEqual(self.result("두 날짜 사이의 기간은 얼마야?").error_code, "missing_dates")
        self.assertEqual(self.result("2026-02-30에서 3일 뒤는 언제야?").error_code, "invalid_date")
        self.assertEqual(self.result("9999-12-31에서 1일 뒤는 언제야?").error_code, "date_range")
        self.assertEqual(self.result("12월 9일까지 며칠 남았어?").values["elapsed_days"], 1)

    def test_arithmetic_uses_exact_values_and_rounds_only_for_display(self):
        examples = {"0.1 + 0.2 계산해줘": "0.3", "1÷3×3": "1", "(2 더하기 3) 곱하기 -4": "-20",
                    "1,000.5 ÷ 2": "500.25", "1/3": "0.333333333333", "2+2를 계산해줘": "4",
                    "1 / 2000000000000": "0.000000000001"}
        for question, value in examples.items():
            with self.subTest(question=question):
                self.assertEqual(self.result(question).values["result"], value)

    def test_expression_errors_and_operation_limits(self):
        for question, code in (("1/(2-2)", "division_by_zero"), ("1,20+1", "invalid_expression"),
                               ("2+*3", "invalid_expression"), ("2 ** 100000", "invalid_expression"),
                               ("2 + (3", "invalid_expression"), ("3 + x 계산해줘", "invalid_expression"),
                               ("sum([1,2]) 계산해줘", "invalid_expression"),
                               ("__import__('sys').exit() + 1 계산해줘", "invalid_expression"),
                               ("(" * 14 + "1+2" + ")" * 14, "calculation_limit"),
                               ("9" * 25 + "+1", "calculation_limit"), ("1+" * 42 + "1", "calculation_limit")):
            with self.subTest(question=question):
                self.assertEqual(self.result(question).error_code, code)
        self.assertEqual(self.result("1+1? 2+2? 3+3? 4+4? 5+5?").status, "limit_exceeded")

    def test_percentages_discounts_and_rate_from_two_prices(self):
        examples = (("200,000원의 15%는 얼마야?", "result", "30000"),
                    ("120,000원에서 15% 할인하면 얼마야?", "result", "102000"),
                    ("20만원 25% 올리면 얼마야?", "result", "250000"),
                    ("15가 100의 몇 퍼센트야?", "percent", "15"),
                    ("80에서 100으로 증가율 알려줘", "percent", "25"),
                    ("100에서 75로 할인율 알려줘", "percent", "25"))
        for question, field, value in examples:
            with self.subTest(question=question):
                self.assertEqual(self.result(question).values[field], value)
        self.assertEqual(self.result("0에서 5로 증가율 알려줘").error_code, "division_by_zero")
        self.assertEqual(self.result("20원에서 150% 할인하면 얼마야?").error_code, "invalid_percentage")

    def test_vat_added_and_included_do_not_assume_the_same_input(self):
        net = self.result("100,000원 부가세 더하면 얼마야")
        gross = self.result("11만원 부가세 포함가 공급가액은 얼마야?")
        self.assertEqual((net.operation, gross.operation), ("vat_added", "vat_included"))
        self.assertEqual(net.values, gross.values)
        self.assertEqual(net.values["vat"], "10000")
        self.assertEqual(self.result("1,005원에 부가세 10% 계산해줘").values["vat"], "100.5")

    def test_unit_dimensions_and_materials(self):
        examples = (("84㎡는 몇 평이야?", "25.41", "평"), ("30평을 제곱미터로 바꿔줘", "99.173554", "㎡"),
                    ("2500mm는 몇 m?", "2.5", "m"), ("5인치 cm로", "12.7", "cm"),
                    ("0.5㎥를 리터로 변환해줘", "500", "L"), ("2.5L를 mL로 바꿔줘", "2500", "mL"))
        for question, reading, unit in examples:
            with self.subTest(question=question):
                self.assertEqual(self.result(question).values, {"result": reading, "unit": unit})
        self.assertEqual(self.result("1㎡는 몇 cm야?").error_code, "incompatible_units")
        answer = self.result("3mx4m 바닥에 300mm×300mm 타일 몇 장 필요해? 여유 10%")
        self.assertEqual(answer.values["quantity"], 147)
        self.assertEqual(answer.values["unit"], "장")
        self.assertEqual(self.result("12㎡에 장당 0.1㎡인 타일 몇 장?").values["quantity"], 120)
        self.assertEqual(self.result("타일 몇 장 필요해?").error_code, "material_inputs")

    def test_tile_dimensions_and_installation_area_are_assigned_independently(self):
        cases = (
            ("600mm × 600mm 타일로 10평 시공", 92, "0.36"),
            ("600x600mm 타일로 10평 시공", 92, "0.36"),
            ("10평에 600각 타일 몇 장 필요해?", 92, "0.36"),
            ("600mm x 300mm 타일로 20㎡ 시공", 112, "0.18"),
            ("가로 4m 세로 5m 공간에 600각 타일 시공", 56, "0.36"),
            ("10평 바닥에 600각 타일 여유분 10% 포함", 102, "0.36"),
            ("아파트 전용면적 30평 중 시공면적 10평에 600각 타일 몇 장?", 92, "0.36"),
        )
        for question, count, coverage in cases:
            with self.subTest(question=question):
                result = self.result(question)
                self.assertEqual((result.values["quantity"], result.values["coverage_per_piece"]), (count, coverage))
        result = self.result("10평 바닥에 600각 타일 여유분 10% 포함")
        self.assertEqual(result.values["total"], "33.057851239669")
        self.assertIn("약 33.05785㎡", result.answer)
        self.assertEqual(self.result("전용면적 30평 아파트 600각 타일 몇 장?").error_code, "material_site")

    def test_material_box_counts_require_real_area_or_a_known_piece_count(self):
        result = self.result("10평 바닥에 600각 타일 여유분 10% 포함, 한 박스에 4장일 때 몇 박스 필요해?")
        self.assertEqual((result.values["piece_quantity"], result.values["quantity"], result.values["unit"]), (102, 26, "박스"))
        question = "타일 한 박스에 4장일 때 필요한 박스 수"
        self.assertEqual(self.result(question).error_code, "material_pack_total")
        followup = plan_calculations(question, CLOCK, previous_user_turn="600각 타일로 10평에 몇 장 필요한가요?")
        self.assertEqual(followup.results[0].values["quantity"], 23)
        self.assertEqual(self.result("타일 102장 확보, 한 박스에 4장일 때 필요한 박스 수").values["quantity"], 26)
        self.assertEqual(self.result("10평에 600각 타일 몇 박스 필요해?").error_code, "material_pack")

    def test_material_questions_ask_only_for_required_inputs(self):
        self.assertEqual(self.result("20㎡를 페인트로 칠하려면 몇 리터 필요해?").error_code, "material_paint")
        paint = self.result("20㎡에 페인트를 8㎡/L로 2회 도장하면 몇 리터 필요해?")
        self.assertEqual((paint.values["quantity"], paint.values["unit"]), ("5", "L"))
        self.assertEqual(self.result("10평에 600각 타일 헤링본 배치하려면 몇 장 필요해?").error_code, "material_pattern")
        self.assertFalse(plan_calculations("10평에 타일 600x600mm 시공 방법 알려줘", CLOCK).results)

    def test_compound_and_general_requests_keep_unhandled_text(self):
        plan = plan_calculations("올해 며칠 남았고 회고하는 방법 알려줘", CLOCK)
        self.assertEqual(plan.results[0].values["days_excluding_today"], 21)
        self.assertEqual(plan.remainder, "회고하는 방법 알려줘")
        for text in ("오늘 날짜를 알려줘. 그리고 인사해 줘.", "2+2를 출력하는 파이썬 코드 만들어줘",
                     "'올해 며칠 남았어?'를 영어로 번역해 줘", "부가세 신고 규정을 알려줘"):
            self.assertFalse(plan_calculations(text, CLOCK).results, text)
        self.assertIsNone(date_calculation("오늘 몇 시야?", CLOCK))
