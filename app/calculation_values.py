from fractions import Fraction

from app.tool_schema import CalculationResult

_ERRORS = {
    "invalid_expression": "수식을 확인해 주세요. 숫자, 괄호와 사칙연산 기호로 계산할 수 있습니다.",
    "division_by_zero": "0으로 나눌 수 없습니다. 나누는 값이나 변화율의 기준값을 확인해 주세요.",
    "calculation_limit": "계산 범위가 너무 큽니다. 숫자, 괄호 또는 계산 항목 수를 줄여 주세요.",
    "invalid_date": "입력하신 날짜가 달력에 없습니다. 연도, 월, 일을 확인해 주세요.",
    "date_range": "계산한 날짜가 지원하는 달력 범위를 벗어났습니다.",
    "missing_dates": "시작일과 종료일을 알려 주세요. 예를 들어 2026-12-10부터 2027-01-10까지처럼 입력할 수 있습니다.",
    "invalid_percentage": "할인율, 증가율 또는 세율의 숫자와 기준 금액을 확인해 주세요.",
    "incompatible_units": "같은 종류의 단위끼리 변환할 수 있습니다. 면적, 길이 또는 부피 단위를 확인해 주세요.",
    "material_inputs": "전체 시공 치수와 자재 한 장의 치수, 또는 전체 면적과 한 장이 덮는 면적을 함께 알려 주세요.",
    "material_site": "실제 시공할 면적이나 공간의 가로·세로를 알려 주세요.",
    "material_piece": "자재 한 장이나 한 롤의 가로·세로 또는 덮는 면적을 알려 주세요.",
    "material_pack": "한 박스에 들어 있는 자재 개수나 한 박스가 덮는 면적을 알려 주세요.",
    "material_pack_total": "필요한 타일 장수나, 실제 시공 면적과 타일 규격을 알려 주세요.",
    "material_paint": "제품의 1리터당 도포 면적과 실제 도장 횟수를 알려 주세요.",
    "material_can": "페인트 한 통의 용량을 알려 주세요.",
    "material_pattern": "해당 배치에 적용할 절단·여유분 비율을 알려 주세요.",
}


def calculation_error(operation: str, code: str) -> CalculationResult:
    return CalculationResult(operation=operation, status="limit_exceeded" if code == "calculation_limit" else "invalid",
                             answer=_ERRORS[code], error_code=code)


def decimal_text(value: Fraction, places: int = 12, *, grouped: bool = False) -> str:
    """Round the exact rational value half up at the requested decimal place."""
    scale = 10 ** places
    numerator = abs(value.numerator) * scale
    rounded, remainder = divmod(numerator, value.denominator)
    if remainder * 2 >= value.denominator:
        rounded += 1
    whole, fractional = divmod(rounded, scale)
    text = f"{whole:,}" if grouped else str(whole)
    if fractional:
        text += "." + f"{fractional:0{places}d}".rstrip("0")
    return "-" + text if value < 0 and rounded else text
