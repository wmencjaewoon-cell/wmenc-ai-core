"""Reviewed, operator-managed guides with explicit applicability and image provenance."""

import re
from datetime import date
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.as_analysis.analysis_schema import Operation, SelfRepairManual
from app.as_analysis.repair_validation import ManualValidationError, contains_unsafe_work, validate_specifications
from app.as_analysis.targets import TARGET_BY_ID, compact, mentions_target, target_identity
from app.repair_schema import RepairPhase
from app.search_results import public_url

AssetKind = Literal["tool", "part", "target", "repair_step", "before_after"]
SourceKind = Literal["manufacturer", "reviewed_guide", "internal"]
_SOURCE_ORDER = {"manufacturer": 0, "reviewed_guide": 1, "internal": 2}
_UNCERTAIN = re.compile(r"모르|미확인|불확실|아니|아닌|아닙|않|없|못|확인\s*안|(?:파손|손상)\s*됐")


def public_https(url: str) -> str:
    if public_url(url) is None or urlsplit(url).scheme != "https":
        raise ValueError("A public HTTPS URL is required")
    parts = urlsplit(url)
    if "/object/sign/" in parts.path or any(
        re.search(r"token|signature|^sign$|^key$|^x-amz-", key, re.IGNORECASE) for key, _ in parse_qsl(parts.query)
    ):
        raise ValueError("An unsigned public URL is required")
    return url


class ReviewedImage(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    image_url: str = Field(max_length=2000)
    source_url: str = Field(max_length=2000)
    description: str = Field(min_length=2, max_length=200)
    kind: AssetKind
    phase: RepairPhase
    step_number: int | None = Field(default=None, ge=1, le=7)
    item: str | None = Field(default=None, max_length=80)

    @field_validator("image_url", "source_url")
    @classmethod
    def verify_url(cls, url: str) -> str:
        return public_https(url)


class ProcedureStepNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    precautions: str = Field(min_length=2, max_length=140)
    completion_check: str = Field(min_length=2, max_length=140)


class ReviewedGuide(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    id: str = Field(pattern=r"^[a-z0-9_-]{1,64}$")
    status: Literal["published"]
    reviewed_at: date
    source: SourceKind
    target_id: str
    operation: Operation
    applicability: list[str] = Field(min_length=1, max_length=6)
    manual: SelfRepairManual
    images: list[ReviewedImage] = Field(default_factory=list, max_length=12)
    source_url: str | None = Field(default=None, max_length=2000)
    general_procedure: bool = False
    required_confirmation: Literal["lighting_bulb"] | None = None
    step_notes: list[ProcedureStepNote] = Field(default_factory=list, max_length=7)

    @model_validator(mode="after")
    def verify_procedure(self) -> "ReviewedGuide":
        if self.source_url:
            public_https(self.source_url)
        if self.general_procedure and (self.source_url is None or len(self.step_notes) != len(self.manual.repair_steps)):
            raise ValueError("General procedures require a public source and notes for each step")
        if self.required_confirmation and (not self.general_procedure or self.target_id != "replaceable_bulb"):
            raise ValueError("Lighting confirmation applies only to the reviewed, user-replaceable bulb procedure")
        return self

    @field_validator("target_id")
    @classmethod
    def known_target(cls, value: str) -> str:
        if value not in TARGET_BY_ID:
            raise ValueError("An approved component ID is required")
        return value

    @field_validator("applicability")
    @classmethod
    def explicit_conditions(cls, values: list[str]) -> list[str]:
        if any(not 5 <= len(compact(value)) <= 100 for value in values):
            raise ValueError("Each applicability entry must name a specific observation")
        return values


class ReviewedGuides(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    guides: list[ReviewedGuide] = Field(default_factory=list, max_length=100)

    @classmethod
    def load(cls, path: Path | None) -> "ReviewedGuides":
        bundled = cls._load(Path(__file__).with_name("reviewed_procedures.json"))
        if path is None:
            return bundled
        custom = cls._load(path)
        by_id = {guide.id: guide for guide in (*bundled.guides, *custom.guides)}
        return custom.model_copy(update={"guides": list(by_id.values())})

    @classmethod
    def _load(cls, path: Path) -> "ReviewedGuides":
        try:
            with path.open("rb") as file:
                content = file.read(1_000_001)
            if len(content) > 1_000_000:
                raise ValueError("Guide catalog is too large")
            result = cls.model_validate_json(content)
            if len({guide.id for guide in result.guides}) != len(result.guides):
                raise ValueError("Duplicate guide ID")
            return result
        except (OSError, ValidationError, ValueError):
            raise ValueError("검토 가이드 카탈로그(AS_REVIEWED_GUIDES_FILE)의 형식을 확인해 주세요.") from None

    def applicable(self, scope: list[dict], text: str, answer: dict[str, str] | None) -> list[ReviewedGuide]:
        permissions = {(target_identity(item["target"]).id, item["operation"]) for item in scope}
        if len(permissions) != 1 or (answer or {}).get("value") == "unknown":
            return []
        # Use observed facts only. Model-generated preconditions and diagnosis do not confirm applicability.
        observations = [text.split("사용자 설명:", 1)[-1], (answer or {}).get("label", "")]
        clauses = [clause for value in observations for clause in re.split(r"[.!?。\n]", value) if clause]
        evidence = [compact(clause) for clause in clauses if not _UNCERTAIN.search(clause)]
        return sorted((guide for guide in self.guides
                       if guide.required_confirmation is None and (guide.target_id, guide.operation) in permissions
                       and any(mentions_target(clause, TARGET_BY_ID[guide.target_id]) for clause in clauses)
                       and all(any(compact(condition) in clause for clause in evidence) for condition in guide.applicability)),
                      key=lambda guide: _SOURCE_ORDER[guide.source])


def validate_guide_notes(guide: ReviewedGuide) -> None:
    notes = [*guide.applicability, *(note.precautions for note in guide.step_notes),
             *(note.completion_check for note in guide.step_notes)]
    if any(contains_unsafe_work(note) for note in notes):
        raise ManualValidationError("가이드 조건이나 주의사항을 검증해 주세요.", code="unsafe_procedure_notes")
    validate_specifications("\n".join(notes), "")
