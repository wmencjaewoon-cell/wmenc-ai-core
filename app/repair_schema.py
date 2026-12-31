from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, StringConstraints, computed_field, field_validator

from app.as_analysis.analysis_schema import AssessmentFields, PurchaseSearch, unique_text_entries

RiskLevel = Literal["low", "medium", "high", "unknown"]
Difficulty = Literal["easy", "moderate", "hard", "unknown"]
RepairAction = Literal["self_repair", "needs_more_info", "complex"]
RepairHazard = Literal[
    "electrical", "gas", "structural", "electrical_leak", "hidden_pipe", "major_leak",
    "heating", "heavy_load", "chemical",
]
RepairOperation = Literal["adjust", "clean", "restore", "replace"]
RepairPhase = Literal["prepare", "compatibility", "remove", "repair", "verify"]

Name = Annotated[str, StringConstraints(min_length=2, max_length=65)]
Detail = Annotated[str, StringConstraints(min_length=4, max_length=280)]
OptionValue = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:_[a-z0-9]+)*$", max_length=64)]
SourceIDs = Annotated[list[Annotated[int, Field(ge=1)]], Field(max_length=4)]


class RepairData(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class CauseCandidate(RepairData):
    name: Name
    reason: Detail
    confirming_sign: Detail | None = None
    unverified: Detail


class PossibleCause(CauseCandidate):
    status: Literal["possible"] = "possible"


class ChoiceDraft(RepairData):
    value: OptionValue
    label: Name


class ClarificationDraft(RepairData):
    question: Detail
    options: Annotated[list[ChoiceDraft], Field(min_length=2, max_length=6)]
    photo_requested: bool = False


class ClarificationOption(ChoiceDraft):
    id: str


class Clarification(RepairData):
    id: str
    question: str
    options: list[ClarificationOption]
    photo_requested: bool


class ClarificationSelection(RepairData):
    question_id: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{16,64}$")]
    option_id: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+$", max_length=2400)]


class StepDraft(RepairData):
    phase: RepairPhase
    title: Name
    description: Detail
    precautions: Detail
    completion_check: Detail
    source_ids: SourceIDs = Field(default_factory=list)


class GuideDraft(RepairData):
    _clean_lists = field_validator("tools", "parts", mode="before")(unique_text_entries)

    purchase_search: list[PurchaseSearch] = Field(default_factory=list, max_length=6)
    target: Name
    operation: RepairOperation
    tools: Annotated[list[Name], Field(max_length=5)] = Field(default_factory=list)
    parts: Annotated[list[Name], Field(max_length=5)] = Field(default_factory=list)
    steps: Annotated[list[StepDraft], Field(min_length=3, max_length=6)]


class RepairDraft(AssessmentFields):
    _clean_lists = field_validator(
        "safe_checks", "professional_checks", "likely_parts", "repair_overview", "stop_conditions", mode="before",
    )(unique_text_entries)

    issue_area: Name
    risk_level: RiskLevel
    difficulty: Difficulty
    recommended_action: RepairAction
    possible_causes: Annotated[list[CauseCandidate], Field(max_length=3)] = Field(default_factory=list)
    hazards: Annotated[list[RepairHazard], Field(max_length=5)] = Field(default_factory=list)
    clarification: ClarificationDraft | None = None
    safe_checks: Annotated[list[Detail], Field(max_length=4)] = Field(default_factory=list)
    guide: GuideDraft | None = None
    professional_checks: Annotated[list[Detail], Field(max_length=4)] = Field(default_factory=list)
    likely_parts: Annotated[list[Name], Field(max_length=4)] = Field(default_factory=list)
    repair_overview: Annotated[list[Detail], Field(max_length=3)] = Field(default_factory=list)
    stop_conditions: Annotated[list[Detail], Field(max_length=4)] = Field(default_factory=list)
    source_ids: SourceIDs = Field(default_factory=list)


class ImageLinks(RepairData):
    image_ids: list[int] = Field(default_factory=list)


class RepairItem(ImageLinks):
    name: str
    id: str | None = None
    product_ids: list[int] = Field(default_factory=list)
    purchase_condition: str | None = None


class RepairStep(StepDraft, ImageLinks):
    step_id: str


class RepairSource(RepairData):
    id: int
    title: str
    url: str


class RepairResult(RepairData):
    issue_area: str
    problem_summary: str
    observations: list[str] = Field(default_factory=list)
    possible_causes: list[PossibleCause] = Field(default_factory=list)
    risk_level: RiskLevel
    difficulty: Difficulty
    recommended_action: RepairAction
    analysis_status: Literal["complete", "limited", "unavailable"] = "complete"
    procedure_status: Literal["reviewed", "validated", "validation_failed"] | None = None
    validation_failure_codes: list[str] = Field(default_factory=list)
    applicability: list[str] = Field(default_factory=list)
    hazards: list[RepairHazard] = Field(default_factory=list)
    safe_checks: list[str] = Field(default_factory=list)
    tools: list[RepairItem] = Field(default_factory=list)
    parts: list[RepairItem] = Field(default_factory=list)
    repair_steps: list[RepairStep] = Field(default_factory=list)
    estimated_time: str | None = None
    estimated_cost: str | None = None
    clarification: Clarification | None = None
    professional_checks: list[str] = Field(default_factory=list)
    service_search: list[str] = Field(default_factory=list)
    likely_parts: list[RepairItem] = Field(default_factory=list)
    repair_overview: list[str] = Field(default_factory=list)
    stop_conditions: list[str] = Field(default_factory=list)
    sources: list[RepairSource] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)

    _store_hints: dict[str, list[str]] = PrivateAttr(default_factory=dict)

    @computed_field
    @property
    def purchase_search(self) -> list[PurchaseSearch]:
        if self.recommended_action != "self_repair" or self.hazards or not self.repair_steps:
            return []
        from app.product_catalog import RETAIL_TRADES, verified_item_store_types

        labels = {trade.label for trade in RETAIL_TRADES.values()}
        rows = []
        for name in dict.fromkeys(item.name for item in [*self.parts, *self.tools]):
            hints = [label for label in self._store_hints.get(name, []) if label in labels]
            types = verified_item_store_types(name) or hints
            if types:
                rows.append(PurchaseSearch(item=name, store_types=list(dict.fromkeys(types))[:4]))
        return rows[:6]

    @computed_field
    @property
    def cause_certainty(self) -> Literal["unknown", "possible"]:
        return "possible" if self.possible_causes else "unknown"
