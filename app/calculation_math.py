import math
import re
from dataclasses import dataclass
from fractions import Fraction

from app.calculation_values import calculation_error, decimal_text
from app.date_time import CALENDAR_DATE
from app.search_query import normalize_query
from app.tool_schema import CalculationResult

_UNSIGNED = r"(?:(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+)"
_NUMBER = rf"[+-]?{_UNSIGNED}"
_TOKEN = re.compile(rf"{_UNSIGNED}|\S")
_MATH_WORDS = {"더하기": "+", "빼기": "-", "곱하기": "*", "나누기": "/"}
_MATH_SUFFIX = re.compile(r"\s*(?:의\s*값(?:을|은)?\s*|[을를]\s*)?(?:계산(?:해\s*(?:줘요?|주세요|줄래요)?|하세요|해서\s*알려\s*줘)|풀어\s*(?:줘요?|주세요)|(?:결과|값)(?:은|이)?\s*(?:뭐야|얼마(?:야|예요|인가요)?)|(?:는|은|이)?\s*얼마(?:야|예요|인가요)?|=)$")
_ASK = r"(?:\s*(?:얼마(?:야|예요|인가요|인지)?|어떻게\s*돼(?:요)?|뭐야|값|된\s*값|계산값))?(?:\s*(?:알려|계산해|변환해|환산해|바꿔)\s*(?:줘요?|주세요|줄래요?|주실래요))?"
_DENOMINATION = r"(?:(?:억|만|천)\s*)?원"
_MATERIAL = re.compile(r"자재|타일|마루|합판|판재|보드|블록|벽지|패널|장판|페인트|몰탈")
_MATERIAL_REQUEST = re.compile(r"수량|몇\s*(?:장|개|롤|포|통|박스|상자|리터|l\b)|필요\s*개수|얼마나\s*필요|필요(?:한)?\s*(?:박스|상자)\s*수", re.I)
_MATERIAL_EXTRA = re.compile(rf"(?:여유(?:분|율)?|손실률|로스)(?:을|를)?\s*(?P<following>{_NUMBER})\s*%|(?P<preceding>{_NUMBER})\s*%\s*(?:여유|손실|로스)")
_MATERIAL_METHOD = re.compile(r"(?:시공|설치|교체|도장)\s*(?:방법|순서|절차|하는\s*법)|방법(?:을|도)?\s*알려")
_MATERIAL_PATTERN = re.compile(r"헤링본|대각선\s*(?:시공|배치)|사선\s*(?:시공|배치)")
_PACK_SIZE = re.compile(r"(?:한|(?<!\d)1)\s*(?:박스|상자)\s*(?:에|당|마다)?\s*(?P<count>\d+(?:,\d{3})*)\s*(?P<unit>장|개|롤|통|포)")
_BOX_REQUEST = re.compile(r"(?:몇\s*|필요(?:한)?\s*)(?:박스|상자)(?:\s*수)?|(?:박스|상자)\s*(?:수량|개수)")
_PIECE_COUNT = re.compile(r"(?<![0-9.,])(?P<count>\d+(?:,\d{3})*)\s*(?P<unit>장|개|롤|통|포)(?=$|[^가-힣]|이나|이면|일\s*때|(?:이|가|을|를)\s)")
_PIECE_PREFIX = re.compile(r"(?:장당|개당|롤당|박스당|상자당|통당|(?:한|(?<!\d)1)\s*(?:장|개|롤|박스|상자|통|포)\s*(?:당|의|에|이|기준)?)\s*(?:덮는\s*)?(?:면적(?:은|이)?\s*)?$")
_SITE_PREFIX = re.compile(r"(?:전체\s*시공|실제\s*시공|시공(?:할)?|작업|바닥|벽면)\s*(?:의\s*)?(?:면적|크기)?\s*(?:은|이|가)?\s*$")
_PROPERTY_PREFIX = re.compile(r"(?:전용|공급|분양|연|전체\s*주택|주택\s*전체|집\s*전체)\s*면적\s*(?:은|이|가)?\s*$")
_PROPERTY_SUFFIX = re.compile(r"\s*(?:짜리\s*)?(?:아파트|주택|집)(?:의|에(?:서)?|는|를|을|\s*중|\s|$)")
_VAT = re.compile(r"부가\s*(?:가치\s*)?세|\bVAT\b", re.I)
_VAT_NONCALC = re.compile(r"세법|법령|정책|신고|공제|영세율|면세|서류|규정|왜|언제|세율(?:은|이|을)?\s*알려")
_VAT_GROSS_INPUT = re.compile(r"포함(?:가|된|액|\s*금액)|포함\s*(?:가격이|가격은)|부가\s*(?:가치\s*)?세(?:가|는)?\s*포함돼|공급\s*가액(?:이|은|을)?\s*(?:얼마|계산|알려)")
_DATE_ONLY = re.compile(CALENDAR_DATE)
_MAX_TOKENS = 80
_MAX_DEPTH = 12
_MAX_DIGITS = 24
_EXPRESSION_LENGTH = 220


class CalculationInputError(ValueError):
    pass


def _number(text: str) -> Fraction:
    literal = text.replace(",", "")
    if sum(char.isascii() and char.isdigit() for char in literal) > _MAX_DIGITS:
        raise CalculationInputError("calculation_limit")
    return Fraction(literal)


def _bounded(value: Fraction) -> Fraction:
    if value.numerator.bit_length() > 160 or value.denominator.bit_length() > 192:
        raise CalculationInputError("calculation_limit")
    return value


class _Expression:
    def __init__(self, text: str) -> None:
        self.tokens = _TOKEN.findall(text)
        if len(self.tokens) > _MAX_TOKENS:
            raise CalculationInputError("calculation_limit")
        self.position = 0

    def _peek(self) -> str:
        return self.tokens[self.position] if self.position < len(self.tokens) else ""

    def _take(self) -> str:
        token = self._peek()
        self.position += 1
        return token

    def parse(self) -> Fraction:
        number = self._sum(0)
        if self._peek():
            raise CalculationInputError("invalid_expression")
        return number

    def _sum(self, depth: int) -> Fraction:
        number = self._product(depth)
        while self._peek() in {"+", "-"}:
            operation = self._take()
            rhs = self._product(depth)
            number = _bounded(number + rhs if operation == "+" else number - rhs)
        return number

    def _product(self, depth: int) -> Fraction:
        number = self._factor(depth)
        while self._peek() in {"*", "/"}:
            operation = self._take()
            rhs = self._factor(depth)
            if operation == "/" and rhs == 0:
                raise CalculationInputError("division_by_zero")
            number = _bounded(number * rhs if operation == "*" else number / rhs)
        return number

    def _factor(self, depth: int) -> Fraction:
        if depth >= _MAX_DEPTH:
            raise CalculationInputError("calculation_limit")
        token = self._take()
        if token in {"+", "-"}:
            rhs = self._factor(depth + 1)
            return rhs if token == "+" else -rhs
        if token == "(":
            value = self._sum(depth + 1)
            if self._take() != ")":
                raise CalculationInputError("invalid_expression")
            return value
        if re.fullmatch(_UNSIGNED, token):
            return _number(token)
        raise CalculationInputError("invalid_expression")


@dataclass(frozen=True, slots=True)
class Unit:
    name: str
    dimension: str
    factor: Fraction


_UNITS: dict[str, Unit] = {}
for name, dimension, factor, aliases in (
    ("㎡", "area", Fraction(1), ("m2", "m^2", "제곱미터", "평방미터")),
    ("㎠", "area", Fraction(1, 10_000), ("cm2", "cm^2", "제곱센티미터")),
    ("㎟", "area", Fraction(1, 1_000_000), ("mm2", "mm^2", "제곱밀리미터")),
    ("평", "area", Fraction(400, 121), ("평", "평수")),
    ("m", "length", Fraction(1), ("m", "미터")),
    ("km", "length", Fraction(1000), ("km", "킬로미터")),
    ("cm", "length", Fraction(1, 100), ("cm", "센티미터", "센티")),
    ("mm", "length", Fraction(1, 1000), ("mm", "밀리미터", "밀리")),
    ("인치", "length", Fraction(127, 5000), ("in", "인치")),
    ("ft", "length", Fraction(381, 1250), ("ft", "피트")),
    ("L", "volume", Fraction(1), ("l", "리터")),
    ("mL", "volume", Fraction(1, 1000), ("ml", "밀리리터", "cc", "cm3", "cm^3", "세제곱센티미터")),
    ("㎥", "volume", Fraction(1000), ("m3", "m^3", "세제곱미터", "입방미터")),
):
    unit = Unit(name, dimension, factor)
    _UNITS.update((alias.casefold(), unit) for alias in aliases)
_UNIT = "(?:" + "|".join(re.escape(alias) for alias in sorted(_UNITS, key=len, reverse=True)) + ")"
_CONVERSION = re.compile(
    rf"(?P<amount>{_NUMBER})\s*(?P<source>{_UNIT})(?:을|를|은|는|이면)?\s*(?:=\s*|->\s*|몇\s*)?"
    rf"(?P<target>{_UNIT})(?:로는?|으로는?|인가요|인지|이야|야|예요)?{_ASK}", re.I,
)
_MEASURE = re.compile(rf"(?<![A-WY-Za-wy-z0-9.,가-힣_])(?P<amount>{_NUMBER})\s*(?P<unit>{_UNIT})(?=$|[^A-Za-z0-9^]|[xX](?=\s*[0-9]))", re.I)
_LENGTH = "(?:" + "|".join(re.escape(alias) for alias in sorted(_UNITS, key=len, reverse=True)
                             if _UNITS[alias].dimension == "length") + ")"
_RECTANGLE = re.compile(
    rf"(?<![A-Za-z0-9.,_])(?:가로\s*)?(?P<a>{_NUMBER})\s*(?P<unit_a>{_LENGTH})?\s*"
    rf"(?:[xX×*]|,?\s*세로)\s*(?P<b>{_NUMBER})\s*(?P<unit_b>{_LENGTH})(?![A-Za-z0-9^²³])", re.I,
)
_SQUARE_TILE = re.compile(rf"(?<![\d.,])(?P<size>{_NUMBER})\s*각(?![A-Za-z0-9])")
_PAINT_RATE = re.compile(rf"(?P<rate>{_NUMBER})\s*(?:㎡|m2|m\^2|제곱미터)\s*/\s*(?:L|리터)(?![A-Za-z0-9])", re.I)
_COATS = re.compile(rf"(?:도장|도포)\s*(?P<after>{_NUMBER})\s*회|(?P<before>{_NUMBER})\s*회\s*(?:도장|도포)")
_RATE = re.compile(
    rf"(?P<amount>{_NUMBER})\s*(?P<currency>{_DENOMINATION})?\s*(?:에서|의|에|를|을)?\s*(?P<rate>{_NUMBER})\s*%\s*"
    rf"(?P<action>할인|인하|감소|인상|증가|상승|올리|내리)(?:\s*(?:했을\s*때|후(?:의)?|하(?:면|고|면\s*가격)|한|면|된|받으면|받은))?\s*"
    rf"(?:가격|금액|결과)?(?:은|는|을|이)?{_ASK}",
)
_RATE_FROM_VALUES = re.compile(
    rf"(?P<before>{_NUMBER})\s*(?P<before_unit>{_DENOMINATION})?\s*에서\s*(?P<after>{_NUMBER})\s*"
    rf"(?P<after_unit>{_DENOMINATION})?\s*(?:으?로|이|가)?\s*(?:(?:올랐|내렸|늘었|줄었|변했)\s*(?:을\s*때|어|는데)?\s*)?"
    rf"(?P<action>증가율|감소율|인상률|할인율|변화율)(?:이|은|는|을)?\s*(?:몇\s*%)?{_ASK}",
)
_PERCENT_OF = re.compile(
    rf"(?P<amount>{_NUMBER})\s*(?P<unit>{_DENOMINATION}|{_UNIT})?\s*의\s*(?P<rate>{_NUMBER})\s*%"
    rf"(?:는|가|이|를|의\s*값은)?{_ASK}", re.I,
)
_PERCENT_ENDING = r"(?:이야|야|예요|인가요|인지)?"
_PART_PERCENT = re.compile(
    rf"(?P<total>{_NUMBER})\s*(?:중(?:에서)?|에\s*대한)\s*(?P<part>{_NUMBER})(?:개|명)?(?:은|는|이|가)?"
    rf"\s*(?:몇\s*%{_PERCENT_ENDING}|비율(?:은|을)?){_ASK}",
)
_PART_OF = re.compile(rf"(?P<part>{_NUMBER})(?:은|는|이|가)\s*(?P<total>{_NUMBER})\s*의\s*몇\s*%{_PERCENT_ENDING}{_ASK}")
_VAT_AMOUNT = re.compile(rf"(?<![\w.,])(?P<amount>{_NUMBER})\s*(?P<unit>{_DENOMINATION})")
_PERCENT_NUMBER = re.compile(rf"(?P<rate>{_NUMBER})\s*%")


def _amount(number: str, unit: str | None) -> tuple[Fraction, str]:
    value = _number(number)
    if unit and unit.endswith("원"):
        multiplier = {"억": 100_000_000, "만": 10_000, "천": 1000}.get(unit.strip()[0], 1)
        return _bounded(value * multiplier), "원"
    return value, _UNITS[unit.casefold()].name if unit else ""


def _written(amount: Fraction, unit: str = "", places: int = 12) -> str:
    return decimal_text(amount, places, grouped=True) + unit


def material_allowance_clause(question: str) -> bool:
    return bool(_MATERIAL_EXTRA.fullmatch(normalize_query(question).rstrip(".!?。")))


def revise_material_allowance(question: str, previous: str) -> str | None:
    change = _MATERIAL_EXTRA.search(question)
    result = numeric_calculation(previous)
    if change is None or result is None or result.operation not in {"material_quantity", "material_packages"} or result.status != "success":
        return None
    return f"{_MATERIAL_EXTRA.sub(' ', previous)} {change.group()}"


def _rate_result(match: re.Match[str]) -> CalculationResult:
    before, unit = _amount(match["amount"], match["currency"])
    rate = _number(match["rate"])
    decrease = match["action"] in {"할인", "인하", "감소", "내리"}
    if rate < 0 or (decrease and rate > 100) or before < 0:
        raise CalculationInputError("invalid_percentage")
    difference = _bounded(before * rate / 100)
    after = before - difference if decrease else before + difference
    label = "할인액" if match["action"] == "할인" else "감소액" if decrease else "증가액"
    return CalculationResult(
        operation="discount" if decrease else "increase",
        answer=f"{_written(before, unit)}에서 {decimal_text(rate)}% {match['action']}하면 {_written(after, unit)}입니다. {label}은 {_written(difference, unit)}입니다.",
        values={"original": decimal_text(before), "result": decimal_text(after), "difference": decimal_text(difference),
                "percent": decimal_text(rate), "unit": unit},
    )


def _percentage_result(text: str) -> CalculationResult | None:
    if match := _RATE.fullmatch(text):
        return _rate_result(match)
    if match := _RATE_FROM_VALUES.fullmatch(text):
        before, before_unit = _amount(match["before"], match["before_unit"] or match["after_unit"])
        after, _ = _amount(match["after"], match["after_unit"] or match["before_unit"])
        if not before:
            raise CalculationInputError("division_by_zero")
        if before < 0 or after < 0:
            raise CalculationInputError("invalid_percentage")
        percent = _bounded((after - before) / before * 100)
        direction = "증가" if percent > 0 else "감소" if percent < 0 else "변화 없음"
        label = match["action"]
        if label in {"감소율", "할인율"} and percent <= 0:
            measure = -percent
        elif label in {"증가율", "인상률"} and percent >= 0:
            measure = percent
        else:
            label, measure = "변화율", percent
        value = decimal_text(measure)
        return CalculationResult(operation="change_percent",
                                 answer=f"{_written(before, before_unit)}에서 {_written(after, before_unit)}으로 바뀐 {label}은 {value}%입니다. ({direction})",
                                 values={"percent": value, "direction": direction, "signed_change_percent": decimal_text(percent)})
    if match := _PERCENT_OF.fullmatch(text):
        amount, unit = _amount(match["amount"], match["unit"])
        rate = _number(match["rate"])
        result = _bounded(amount * rate / 100)
        return CalculationResult(operation="percent_of", answer=f"{_written(amount, unit)}의 {decimal_text(rate)}%는 {_written(result, unit)}입니다.",
                                 values={"result": decimal_text(result), "unit": unit})
    if match := _PART_PERCENT.fullmatch(text) or _PART_OF.fullmatch(text):
        part, total = _number(match["part"]), _number(match["total"])
        if not total:
            raise CalculationInputError("division_by_zero")
        percent = decimal_text(_bounded(part / total * 100))
        return CalculationResult(operation="percent_ratio", answer=f"{decimal_text(part)}은 {decimal_text(total)}의 {percent}%입니다.",
                                 values={"percent": percent})
    return None


def _vat_result(text: str) -> CalculationResult | None:
    if not _VAT.search(text) or _VAT_NONCALC.search(text):
        return None
    amounts = list(_VAT_AMOUNT.finditer(text))
    rates = list(_PERCENT_NUMBER.finditer(text))
    if len(amounts) != 1 or len(rates) > 1:
        if amounts or any(char.isdigit() for char in text):
            raise CalculationInputError("invalid_percentage")
        return None
    amount, _ = _amount(amounts[0]["amount"], amounts[0]["unit"])
    rate = _number(rates[0]["rate"]) if rates else Fraction(10)
    if amount < 0 or rate < 0:
        raise CalculationInputError("invalid_percentage")
    included = bool(_VAT_GROSS_INPUT.search(text))
    supply = _bounded(amount / (1 + rate / 100)) if included else amount
    tax = _bounded(supply * rate / 100)
    total = amount if included else _bounded(supply + tax)
    rate_label = f"세율 {decimal_text(rate)}%" if rates else "일반 세율 10%"
    return CalculationResult(
        operation="vat_included" if included else "vat_added",
        answer=(f"{_written(amount, '원')}을 {'부가세 포함 금액' if included else '공급가액'}으로 계산했습니다. ({rate_label}) "
                f"공급가액 {_written(supply, '원')}, 부가가치세 {_written(tax, '원')}, 합계 {_written(total, '원')}입니다."),
        values={"supply_price": decimal_text(supply), "vat": decimal_text(tax), "total": decimal_text(total),
                "percent": decimal_text(rate), "unit": "원"},
    )


def _conversion_result(text: str) -> CalculationResult | None:
    if not (match := _CONVERSION.fullmatch(text)):
        return None
    source, target = (_UNITS[match[key].casefold()] for key in ("source", "target"))
    if source.dimension != target.dimension:
        raise CalculationInputError("incompatible_units")
    amount = _number(match["amount"])
    converted = _bounded(amount * source.factor / target.factor)
    result = decimal_text(converted, 6)
    approximate = "약 " if Fraction(result) != converted else ""
    return CalculationResult(operation="unit_conversion", answer=f"{_written(amount, source.name)}는 {approximate}{_written(converted, target.name, 6)}입니다.",
                             values={"result": result, "unit": target.name})


@dataclass(frozen=True, slots=True)
class _MaterialSize:
    value: Fraction
    dimension: str
    role: str | None
    rectangle: bool = False


def _material_role(text: str, hit: re.Match[str], dimension: str) -> str | None:
    before, after = text[max(0, hit.start() - 36):hit.start()], text[hit.end():hit.end() + 32]
    if dimension == "area" and (_PROPERTY_PREFIX.search(before) or _PROPERTY_SUFFIX.match(after)):
        return "property"
    if _PIECE_PREFIX.search(before) or re.match(r"\s*(?:인\s*)?(?:타일|장판|마루|합판|벽지|판재|보드)(?:로|으로|\s*(?:규격|사이즈))", after):
        return "piece"
    if _SITE_PREFIX.search(before) or re.match(r"\s*(?:바닥|공간|벽면|시공\s*면적)", after):
        return "site"
    return None


def _material_sizes(text: str, ignored: tuple[int, int] | None = None) -> list[_MaterialSize]:
    sizes: list[tuple[int, _MaterialSize]] = []
    occupied = [ignored] if ignored else []
    for hit in _RECTANGLE.finditer(text):
        first = _number(hit["a"]) * _UNITS[(hit["unit_a"] or hit["unit_b"]).casefold()].factor
        second = _number(hit["b"]) * _UNITS[hit["unit_b"].casefold()].factor
        if min(first, second) <= 0:
            raise CalculationInputError("material_inputs")
        role = _material_role(text, hit, "area")
        if role != "property":
            sizes.append((hit.start(), _MaterialSize(_bounded(first * second), "area", role, True)))
        occupied.append(hit.span())
    if "타일" in text:
        for hit in _SQUARE_TILE.finditer(text):
            length = _number(hit["size"]) / 1000
            if length <= 0:
                raise CalculationInputError("material_inputs")
            sizes.append((hit.start(), _MaterialSize(_bounded(length * length), "area", "piece", True)))
            occupied.append(hit.span())
    for hit in _MEASURE.finditer(text):
        if any(hit.start() < end and hit.end() > start for start, end in occupied):
            continue
        unit = _UNITS[hit["unit"].casefold()]
        role = _material_role(text, hit, unit.dimension)
        if role != "property":
            sizes.append((hit.start(), _MaterialSize(_number(hit["amount"]) * unit.factor, unit.dimension, role)))
    return [size for _, size in sorted(sizes, key=lambda item: item[0])]


def _assign_material_sizes(sizes: list[_MaterialSize], *, packing: bool) -> tuple[_MaterialSize, _MaterialSize]:
    if not sizes:
        raise CalculationInputError("material_pack_total" if packing else "material_inputs")
    if len(sizes) == 1:
        raise CalculationInputError("material_site" if sizes[0].role == "piece" else "material_piece")
    if (len(sizes) != 2 or sizes[0].dimension != sizes[1].dimension
            or (sizes[0].role is not None and sizes[0].role == sizes[1].role) or any(size.value <= 0 for size in sizes)):
        raise CalculationInputError("material_inputs")
    first, second = sizes
    if first.role == "piece" or second.role == "site" or (first.rectangle and not second.rectangle and not first.role and not second.role):
        return second, first
    return first, second


def _paint_litres(text: str, sizes: list[_MaterialSize], rate: re.Match[str] | None, waste: Fraction) -> CalculationResult | None:
    if "페인트" not in text or not any(size.dimension == "area" for size in sizes):
        return None
    if rate is None or not (coats := _COATS.search(text)):
        raise CalculationInputError("material_paint")
    areas = [size for size in sizes if size.dimension == "area"]
    if len(areas) != 1 or areas[0].value <= 0:
        raise CalculationInputError("material_site")
    coverage, passes = _number(rate["rate"]), _number(coats["after"] or coats["before"])
    if coverage <= 0 or passes <= 0 or passes.denominator != 1:
        raise CalculationInputError("material_paint")
    total = areas[0].value
    litres = _bounded(total * passes / coverage * (1 + waste / 100))
    values: dict[str, str | int] = {"total": decimal_text(total), "coverage_per_piece": decimal_text(coverage), "coverage_unit": "㎡",
                                    "quantity": decimal_text(litres, 6), "unit": "L", "coats": int(passes),
                                    "allowance_percent": decimal_text(waste)}
    answer = f"{_written(total, '㎡')}를 {int(passes)}회 도장하고 여유분 {decimal_text(waste)}%를 반영하면 약 {_written(litres, 'L', 6)}가 필요합니다."
    if re.search(r"몇\s*통|통\s*수량", text):
        cans = [size for size in sizes if size.dimension == "volume" and size.role == "piece" and size.value > 0]
        if len(cans) != 1:
            raise CalculationInputError("material_can")
        count = math.ceil(_bounded(litres / cans[0].value))
        values.update(quantity=count, unit="통", required_litres=decimal_text(litres, 6), can_litres=decimal_text(cans[0].value))
        answer += f" 한 통이 {_written(cans[0].value, 'L')}이면 {count:,}통이 필요합니다."
    return CalculationResult(operation="material_quantity", answer=answer, values=values)


def _pack_values(quantity: int, unit: str, packing: re.Match[str]) -> tuple[dict[str, str | int], str]:
    capacity = int(_number(packing["count"]))
    if capacity <= 0 or packing["unit"] != unit:
        raise CalculationInputError("material_pack")
    boxes = (quantity + capacity - 1) // capacity
    values = {"pieces_per_box": capacity, "box_quantity": boxes, "piece_quantity": quantity, "piece_unit": unit}
    return values, f"한 박스에 {capacity:,}{unit}이면 {boxes:,}박스가 필요합니다."


def material_packing_followup(text: str, previous: CalculationResult, previous_question: str) -> CalculationResult | None:
    normalized = normalize_query(text)
    if not _BOX_REQUEST.search(normalized) or not (packing := _PACK_SIZE.search(normalized)):
        return None
    material, previous_material = _MATERIAL.search(normalized), _MATERIAL.search(previous_question)
    if material and previous_material and material[0] != previous_material[0]:
        return None
    quantity = previous.values.get("piece_quantity", previous.values.get("quantity"))
    unit = previous.values.get("piece_unit", previous.values.get("unit"))
    if previous.operation != "material_quantity" or previous.status != "success" or not isinstance(quantity, int) or not isinstance(unit, str):
        return None
    try:
        values, answer = _pack_values(quantity, unit, packing)
    except CalculationInputError as error:
        return calculation_error("material_quantity", str(error))
    values.update(quantity=values["box_quantity"], unit="박스")
    return CalculationResult(operation="material_quantity", answer=f"앞서 계산한 {quantity:,}{unit} 기준으로 {answer}", values=values)


def _material_result(text: str) -> CalculationResult | None:
    material = _MATERIAL.search(text)
    allowance = _MATERIAL_EXTRA.search(text)
    wants_quantity = _MATERIAL_REQUEST.search(text)
    implicit = not _MATERIAL_METHOD.search(text) and (allowance or text.endswith("시공"))
    packing = _PACK_SIZE.search(text)
    wants_boxes = bool(_BOX_REQUEST.search(text))
    if not ((material and (wants_quantity or implicit)) or (packing and wants_boxes)):
        return None
    if packing and wants_boxes:
        counts = [hit for hit in _PIECE_COUNT.finditer(text) if not packing.start() <= hit.start() < packing.end()]
        if len(counts) == 1:
            quantity = int(_number(counts[0]["count"]))
            values, answer = _pack_values(quantity, counts[0]["unit"], packing)
            values.update(quantity=values["box_quantity"], unit="박스")
            return CalculationResult(operation="material_quantity", answer=f"{quantity:,}{counts[0]['unit']} 기준으로 {answer}", values=values)
    waste = _number(allowance["following"] or allowance["preceding"]) if allowance else Fraction(0)
    if waste < 0:
        raise CalculationInputError("material_inputs")
    rate = _PAINT_RATE.search(text)
    sizes = _material_sizes(text, rate.span() if rate else None)
    if paint := _paint_litres(text, sizes, rate, waste):
        return paint
    if _MATERIAL_PATTERN.search(text) and allowance is None:
        raise CalculationInputError("material_pattern")
    site, piece = _assign_material_sizes(sizes, packing=packing is not None)
    total, per_piece = site.value, piece.value
    unit_label = {"area": "㎡", "length": "m", "volume": "L"}[site.dimension]
    required = _bounded(total / per_piece * (1 + waste / 100))
    count = math.ceil(required)
    match_unit = re.search(r"몇\s*(장|개|롤|포|통|박스|상자)", text)
    default_unit = "롤" if material and material[0] in {"벽지", "장판"} else "장"
    count_unit = packing["unit"] if packing else match_unit[1] if match_unit else default_unit
    if wants_boxes and packing is None and not re.search(r"(?:한|1)\s*(?:박스|상자)|박스당", text):
        raise CalculationInputError("material_pack")
    if wants_boxes and packing is None:
        count_unit = "박스"
    particle = "이" if count_unit in {"장", "롤", "통"} else "가"
    values = {"total": decimal_text(total), "coverage_per_piece": decimal_text(per_piece), "coverage_unit": unit_label,
              "quantity": count, "unit": count_unit, "allowance_percent": decimal_text(waste)}
    additional = ""
    if packing:
        packaged, explanation = _pack_values(count, count_unit, packing)
        values.update(packaged)
        if wants_boxes:
            values.update(quantity=packaged["box_quantity"], unit="박스")
        additional = f" {explanation}"
    displayed_total = _written(total, unit_label, 5)
    if Fraction(decimal_text(total, 5)) != total:
        displayed_total = "약 " + displayed_total
    return CalculationResult(
        operation="material_quantity",
        answer=(f"전체 {displayed_total}를 한 {count_unit}당 {_written(per_piece, unit_label)}로 나누고 "
                f"여유분 {decimal_text(waste)}%를 적용하면, 올림 기준 {count:,}{count_unit}{particle} 필요합니다.{additional} "
                "실제 구매량은 배치와 절단 손실에 따라 달라질 수 있습니다."),
        values=values,
    )


def _arithmetic(text: str) -> CalculationResult | None:
    expression = _MATH_SUFFIX.sub("", text).strip()
    for word, operator in _MATH_WORDS.items():
        expression = expression.replace(word, operator)
    expression = expression.translate(str.maketrans({"×": "*", "÷": "/", "−": "-"}))
    expression = re.sub(r"(?<=[0-9)])\s*[xX]\s*(?=[0-9(])", "*", expression)
    expression = expression.removeprefix("계산 ").strip()
    if expression != text and "계산" in text and re.match(r"[A-Za-z_]\w*\(", expression):
        raise CalculationInputError("invalid_expression")
    if _DATE_ONLY.fullmatch(expression) or not re.search(r"[+*/-]", expression) or not re.search(r"[0-9]", expression):
        return None
    if not re.fullmatch(r"[0-9\s(),.+*/-]+", expression):
        if expression != text and "계산" in text and re.match(r"[0-9(+-]|[A-Za-z_]+\(", expression):
            raise CalculationInputError("invalid_expression")
        return None
    if len(expression) > _EXPRESSION_LENGTH:
        raise CalculationInputError("calculation_limit")
    answer = _Expression(expression).parse()
    value = decimal_text(answer)
    if Fraction(value) != answer:
        description = f"{expression} = 약 {_written(answer)}입니다. (소수점 이하 12자리 반올림)"
    else:
        description = f"{expression} = {_written(answer)}입니다."
    return CalculationResult(operation="arithmetic", answer=description, values={"result": value})


def numeric_calculation(question: str) -> CalculationResult | None:
    text = normalize_query(question).rstrip(" ?!。")
    if text.endswith("."):
        text = text[:-1].rstrip()
    text = re.sub(r"(?<=[0-9몇])\s*(?:퍼센트|프로)", "%", text)
    operations = (("material_quantity", _material_result), ("vat", _vat_result), ("percentage", _percentage_result),
                  ("unit_conversion", _conversion_result), ("arithmetic", _arithmetic))
    for operation, run in operations:
        try:
            if result := run(text):
                return result
        except CalculationInputError as error:
            return calculation_error(operation, str(error))
    return None
