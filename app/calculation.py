import json
import re
from dataclasses import dataclass

from app.calculation_math import material_allowance_clause, material_packing_followup, numeric_calculation
from app.calculation_values import calculation_error
from app.date_time import date_calculation, date_time_answer
from app.system_context import SystemContext
from app.tool_schema import CalculationResult

_MAX_RESULTS = 4
_MAX_QUESTION = 4000
_SEPARATOR = re.compile(r"(?:[!?。]+|\n+|(?<!\d)\.(?=\s)|(?<!\S)(?:그리고|또한|그\s*다음에|또)\s+)")
_COORDINATED_CALC = re.compile(r"(?P<ending>남았|지났|경과했)고\s+(?=\S)")
_COORDINATED_REQUEST = re.compile(r"(?:계산|환산|변환)해\s*(?:주고|주신\s*다음에)\s+")
_COORDINATED_CONVERSION = re.compile(r"(?P<unit>몇\s*(?:평|㎡|제곱미터|미터|센티미터|리터))이고\s+")
_FENCE = re.compile(r"(?:^|\n)[ \t]*(?:```|~~~)")
_QUOTED_TASK = re.compile(r"(?:번역|맞춤법|문장\s*다듬|(?:코드|프로그램|함수)(?:를|을)?\s*(?:작성|생성|만들))")


@dataclass(frozen=True, slots=True)
class Calculations:
    results: tuple[CalculationResult, ...] = ()
    remainder: str = ""

    @property
    def answer(self) -> str:
        return "\n\n".join(result.answer for result in self.results)

    def system_prompt(self) -> str:
        data = json.dumps([result.model_dump() for result in self.results], ensure_ascii=False, separators=(",", ":"))
        return (
            "서버가 이 요청의 계산을 수행했습니다. 아래 결과의 값, 단위, 날짜와 포함 기준을 사용하세요. "
            "계산에 오류가 있으면 그 결과를 추측하지 마세요. 사용자 메시지에 남은 질문에 답하세요. "
            "서버는 계산 답변을 별도로 표시하므로 같은 계산을 반복해 쓰지 마세요.\n" + data
        )


def _solve(question: str, context: SystemContext, *, include_clock: bool = False) -> CalculationResult | None:
    result = date_calculation(question, context) or numeric_calculation(question)
    if result is not None:
        return result
    if include_clock:
        if answer := date_time_answer(question, context):
            return CalculationResult(operation="date_time", answer=answer)
    return None


def plan_calculations(text: str, context: SystemContext, *, previous_user_turn: str = "") -> Calculations:
    if _FENCE.search(text):
        return Calculations(remainder=text)
    if len(text) > _MAX_QUESTION:
        numeric = bool(re.fullmatch(r"[\d\s.+*/(),=×÷−-]+", text[:_MAX_QUESTION]))
        return (Calculations((calculation_error("calculation", "calculation_limit"),)) if numeric
                else Calculations(remainder=text))
    prepared = _COORDINATED_CALC.sub(r"\g<ending>어? 그리고 ", text)
    prepared = _COORDINATED_REQUEST.sub("계산해 줘? 그리고 ", prepared)
    prepared = _COORDINATED_CONVERSION.sub(r"\g<unit>인가요? 그리고 ", prepared)
    clauses = [part.strip(" ,;\t") for part in _SEPARATOR.split(prepared) if part.strip(" ,;\t")]
    if len(clauses) <= 1:
        if _QUOTED_TASK.search(text):
            return Calculations(remainder=text)
        result = _solve(text, context, include_clock=True)
        if result and result.error_code == "material_pack_total" and 0 < len(previous_user_turn) <= _MAX_QUESTION:
            previous = numeric_calculation(previous_user_turn)
            if previous:
                result = material_packing_followup(text, previous, previous_user_turn) or result
        return Calculations((result,)) if result is not None else Calculations(remainder=text)
    results, remaining = [], []
    ignore_next = False
    for index, clause in enumerate(clauses):
        if ignore_next:
            ignore_next = False
            continue
        if index + 1 < len(clauses) and material_allowance_clause(clauses[index + 1]):
            combined = f"{clause} {clauses[index + 1]}"
            planned = _solve(combined, context)
            if planned is not None and planned.operation == "material_quantity":
                clause = combined
                ignore_next = True
        if _QUOTED_TASK.search(clause) or (result := _solve(clause, context)) is None:
            remaining.append(clause)
            continue
        if len(results) == _MAX_RESULTS:
            return Calculations((calculation_error("calculation", "calculation_limit"),))
        results.append(result)
    return Calculations(tuple(results), ". ".join(remaining) if results else text)
