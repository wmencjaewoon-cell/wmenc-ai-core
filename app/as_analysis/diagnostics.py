"""Per-analysis telemetry and validated step data. Only the test API serializes this metadata."""

from typing import Literal

from pydantic import BaseModel, Field, computed_field

from app.repair_schema import Difficulty, RepairPhase


class ModelAttempt(BaseModel):
    stage: str
    attempt: int
    num_ctx: int
    num_predict: int
    elapsed_seconds: float
    input_tokens: int | None = None
    output_tokens: int | None = None
    done_reason: str | None = None
    error_code: str | None = None


class ValidatedStep(BaseModel):
    phase: RepairPhase
    target_id: str | None = None
    title: str
    detail: str


class AnalysisTrace(BaseModel):
    model: str
    model_assessment: str | None = None
    diagnosis_type: str = "unavailable"
    difficulty: Difficulty = "unknown"
    information: Literal["missing", "sufficient"] | None = Field(default=None, exclude=True)
    manual_status: Literal["not_requested", "validated", "reviewed_guide", "unavailable"] = "not_requested"
    guide_id: str | None = None
    lighting_flow: bool = Field(default=False, exclude=True)
    attempts: list[ModelAttempt] = Field(default_factory=list)
    validation_failure_codes: list[str] = Field(default_factory=list)
    steps: list[ValidatedStep] = Field(default_factory=list, exclude=True)
    target_ids: list[str] = Field(default_factory=list)
    product_names: dict[str, str] = Field(default_factory=dict, exclude=True)
    target_operations: dict[str, list[str]] = Field(default_factory=dict, exclude=True)

    @computed_field
    @property
    def input_tokens(self) -> int | None:
        counts = [attempt.input_tokens for attempt in self.attempts]
        return None if None in counts else sum(value for value in counts if value is not None)

    @computed_field
    @property
    def output_tokens(self) -> int | None:
        counts = [attempt.output_tokens for attempt in self.attempts]
        return None if None in counts else sum(value for value in counts if value is not None)
