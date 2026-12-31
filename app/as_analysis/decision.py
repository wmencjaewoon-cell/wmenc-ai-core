"""Common decision checks. Language models can defer work, never grant permission."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class QuestionCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    status: Literal["new", "answered", "assumption", "same_action", "none"]
    # Identify the two different consequences of the first two substantive choices.
    paths: list[Literal["stop", "professional", "check_scope", "check_fit", "adjust",
                        "restore", "clean", "replace", "observe"]] = Field(max_length=2)

    @property
    def useful(self) -> bool:
        return self.status == "new" and len(set(self.paths)) == 2


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    subject_quote: str = Field(max_length=60)
    boundary: Literal["surface", "user_serviceable", "unknown", "professional"]
    access: Literal["observed", "conditional", "unknown", "unsafe"]
    access_quote: str = Field(max_length=100)
    question_check: QuestionCheck
    trades: list[str] = Field(max_length=2)

    def catalog(self, evidence: str) -> list[str]:
        from app.as_analysis.rules import SERVICE_TRADES
        from app.as_analysis.targets import compact
        from app.repair_safety import public_text

        subject = compact(self.subject_quote)
        if len(subject) < 2 or not public_text(self.subject_quote, passive=True):
            return []
        if not any(subject in compact(line) for line in evidence.splitlines()):
            return []
        return list(dict.fromkeys(term for term in self.trades if term in SERVICE_TRADES))


def decision_schema(schema: dict) -> dict:
    from app.as_analysis.rules import SERVICE_TRADES

    schema["properties"]["decision"] = {"$ref": "#/$defs/Decision"}
    schema["$defs"]["Decision"]["properties"]["trades"]["items"]["enum"] = list(SERVICE_TRADES)
    if "GuideDraft" in schema["$defs"]:
        from app.product_catalog import RETAIL_TRADES
        schema["$defs"]["PurchaseSearch"]["properties"]["store_types"]["items"]["enum"] = [
            t.label for t in RETAIL_TRADES.values()
        ]
    if "decision" not in schema["required"]:
        schema["required"].append("decision")
    return schema


def focus_schema(card_type) -> dict:
    schema = card_type.model_json_schema()
    schema["properties"]["question_check"] = QuestionCheck.model_json_schema()
    schema["required"].append("question_check")
    return schema


def checked_focus(raw: dict) -> dict | None:
    """Accept legacy cards. An explicit negative assessment vetoes the original too."""
    if not isinstance(raw, dict):
        raise ValueError("invalid_card")
    data = dict(raw)
    if "question_check" in data and not QuestionCheck.model_validate(data.pop("question_check")).useful:
        return None
    return data


def service_choices(decision: Decision | None, evidence: str, established: list[str]) -> list[str]:
    # Preserve verified trades for a known asset. Do not mix unrelated alternatives.
    from app.as_analysis.rules import SERVICE_TRADES
    if not decision or any(term in SERVICE_TRADES for term in established):
        return established
    return decision.catalog(evidence) or established
