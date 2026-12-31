"""Ollama의 두 단계 출력 계약. 외부 API의 report 형식과 독립적이다."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, field_validator

from app.as_analysis.targets import approved_targets
from app.as_analysis.decision import Decision, decision_schema


Hazard = Literal[
    "electrical", "gas", "electrical_leak", "hidden_pipe", "structural", "major_leak", "heating",
]
GuideKey = Literal["furniture_felt_pad", "cabinet_knob"]
Assessment = Literal[
    "self_repair", "self_replace", "complex", "expert_required", "safety_uncertain",
    "clarify_diagnosis", "clarify_safety", "emergency",
]
Operation = Literal["adjust", "clean", "restore", "replace"]
ManualKind = Literal["self_repair", "self_replace", "complex", "expert_required", "restricted_expert"]
DETACHMENT_OPERATIONS = {"clean", "restore", "replace"}
MAX_VISUAL_INPUTS = 8

ShortText = Annotated[str, StringConstraints(min_length=1, max_length=120)]
Detail = Annotated[str, StringConstraints(min_length=8, max_length=280)]
Target = Annotated[str, StringConstraints(min_length=1, max_length=60)]
SearchTerm = Annotated[str, StringConstraints(min_length=2, max_length=40)]
ItemName = Annotated[str, StringConstraints(min_length=1, max_length=80)]


class StructuredOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


def unique_text_entries(value: object) -> object:
    """Remove empty slots and duplicates before checking list bounds. Never edit work steps."""
    if not isinstance(value, list):
        return value
    seen = set()
    result = []
    for item in value:
        if item is None:
            continue
        if isinstance(item, str):
            key = " ".join(item.split()).casefold()
            if not key or key in seen:
                continue
            seen.add(key)
        result.append(item)  # Keep non-text values for strict validation.
    return result


class ClarificationOption(StructuredOutput):
    value: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    label: ShortText


class Clarification(StructuredOutput):
    question: Annotated[str, StringConstraints(min_length=5, max_length=200)]
    options: Annotated[list[ClarificationOption], Field(min_length=2, max_length=4)]


class RepairPermission(StructuredOutput):
    target: Target
    operation: Operation


class AssessmentFields(StructuredOutput):
    """Internal judgments shared by the chat and specialist decoders, never API inputs."""
    decision: Decision | None = None
    purpose: Literal["diagnose", "replace", "install", "clean", "maintain", "use", "recommend", "inquiry"] | None = None
    information: Literal["sufficient", "missing"] | None = None
    risk_level: Literal["low", "medium", "high", "unknown"] | None = None
    difficulty: Literal["easy", "moderate", "hard", "unknown"] | None = None

    @classmethod
    def generation_schema(cls) -> dict:
        # Request independent judgments on new generations, still read older JSON without them.
        schema = cls.model_json_schema()
        for name in AssessmentFields.model_fields:
            if name == "decision":
                continue
            prop = schema["properties"][name]
            if "anyOf" in prop:
                schema["properties"][name] = next(choice for choice in prop["anyOf"] if choice["type"] != "null")
            if name not in schema["required"]:
                schema["required"].append(name)
        return decision_schema(schema)


class DiagnosisOutput(AssessmentFields):
    _clean_lists = field_validator(
        "observations", "possible_causes", "preconditions", "limitations", mode="before",
    )(unique_text_entries)

    issue_area: ShortText
    problem_summary: Detail
    observations: Annotated[list[ShortText], Field(max_length=8)]
    possible_causes: Annotated[list[Detail], Field(max_length=4)]
    hazards: Annotated[list[Hazard], Field(max_length=7)]
    safety_evidence: Annotated[list[ShortText], Field(max_length=3)]
    safety_basis: Detail
    clarification: Clarification | None
    allowed_scope: Annotated[list[RepairPermission], Field(max_length=3)]
    preconditions: Annotated[list[ShortText], Field(max_length=4)]
    assessment: Assessment
    reason: Detail
    limitations: Annotated[list[Detail], Field(max_length=4)]
    guide_key: GuideKey | None


class RepairStep(StructuredOutput):
    phase: Literal["prepare", "compatibility", "remove", "repair", "verify"]
    target: Target | None
    title: Annotated[str, StringConstraints(min_length=2, max_length=45)]
    detail: Annotated[str, StringConstraints(min_length=24, max_length=530)]


class PurchaseSearch(StructuredOutput):
    item: ItemName
    store_types: Annotated[list[SearchTerm], Field(min_length=1, max_length=4)]


class ManualUnavailable(StructuredOutput):
    status: Literal["cannot_generate"]
    reason: Literal["missing_information", "safety", "generation_error"] | None = None
    clarification: Clarification | None = None


class ManualOutput(StructuredOutput):
    _clean_lists = field_validator(
        "limitations", "tools", "parts", "stop_conditions", "professional_checks", "likely_parts",
        "safe_checks", "repair_overview", "professional_tools", mode="before", check_fields=False,
    )(unique_text_entries)

    status: Literal["ok"]
    service_search: Annotated[list[SearchTerm], Field(max_length=4)]
    limitations: Annotated[list[Detail], Field(max_length=3)]


class SelfRepairManual(ManualOutput):
    repair_steps: Annotated[list[RepairStep], Field(min_length=3, max_length=7)]
    stop_conditions: Annotated[list[Detail], Field(min_length=1, max_length=6)]
    tools: Annotated[list[ItemName], Field(max_length=8)]
    parts: Annotated[list[ItemName], Field(max_length=6)]
    purchase_search: Annotated[list[PurchaseSearch], Field(max_length=6)]


class SelfReplaceManual(SelfRepairManual):
    parts: Annotated[list[ItemName], Field(min_length=1, max_length=6)]
    repair_steps: Annotated[list[RepairStep], Field(min_length=4, max_length=7)]


class RestrictedExpertManual(ManualOutput):
    professional_checks: Annotated[list[Detail], Field(min_length=1, max_length=6)]
    likely_parts: Annotated[list[ItemName], Field(max_length=6)]


class ExpertManual(RestrictedExpertManual):
    safe_checks: Annotated[list[Detail], Field(max_length=5)]
    purchase_search: Annotated[list[PurchaseSearch], Field(max_length=6)]


class ComplexManual(ExpertManual):
    professional_checks: Annotated[list[Detail], Field(min_length=2, max_length=6)]
    repair_overview: Annotated[list[Detail], Field(min_length=3, max_length=5)]
    professional_tools: Annotated[list[ItemName], Field(max_length=6)]


MANUAL_MODELS = {
    "self_repair": SelfRepairManual,
    "self_replace": SelfReplaceManual,
    "complex": ComplexManual,
    "expert_required": ExpertManual,
    "restricted_expert": RestrictedExpertManual,
}
MANUAL_ADAPTERS = {kind: TypeAdapter(model | ManualUnavailable) for kind, model in MANUAL_MODELS.items()}


def get_manual_kind(report: dict) -> ManualKind:
    if report["recommended_action"] == "self_repair":
        if report["repairability"] == "replacement_possible":
            return "self_replace"
        return "self_repair"
    if report["hazards"] or report["safety_uncertain"] or report["risk_level"] in {"high", "unknown"}:
        return "restricted_expert"
    if report["recommended_action"] == "complex":
        return "complex"
    return "expert_required"


def manual_response_schema(kind: ManualKind, allowed_scope: list[dict]) -> dict:
    if kind not in {"self_repair", "self_replace"}:
        return MANUAL_MODELS[kind].model_json_schema()
    schema = MANUAL_ADAPTERS[kind].json_schema()
    refusal = schema["$defs"]["ManualUnavailable"]
    refusal["required"] = ["status", "reason", "clarification"]
    refusal["properties"]["reason"] = {"type": "string", "enum": ["missing_information", "safety", "generation_error"]}
    # Generate the actual action before the optional search metadata.
    manual = schema["$defs"][MANUAL_MODELS[kind].__name__]
    for group in ("limitations", "service_search", "purchase_search"):
        manual["properties"][group] = manual["properties"].pop(group)
    manual["required"] = list(manual["properties"])
    targets = list(dict.fromkeys(permission["target"] for permission in allowed_scope))
    step_properties = schema["$defs"]["RepairStep"]["properties"]
    step_properties["target"] = {"enum": [None, *targets, *approved_targets(allowed_scope)]}
    phases = step_properties["phase"]["enum"]
    if kind == "self_repair":
        phases.remove("compatibility")
    if not any(permission["operation"] in DETACHMENT_OPERATIONS for permission in allowed_scope):
        phases.remove("remove")
    # The model previously saw null as a valid target even for compatibility and repair.
    # Constrain each phase at generation time. The independent validator remains authoritative.
    options = []
    for stage in phases:
        if stage in {"prepare", "verify"}:
            target = {"type": "null"}
        else:
            permitted = [item for item in allowed_scope if stage == "repair"
                         or stage == "compatibility" and item["operation"] == "replace"
                         or stage == "remove" and item["operation"] in DETACHMENT_OPERATIONS]
            if not permitted:
                continue
            target = {"type": "string", "enum": list(approved_targets(permitted))}
        options.append({
            "type": "object", "additionalProperties": False, "required": list(step_properties),
            "properties": {**step_properties, "phase": {"type": "string", "const": stage}, "target": target},
        })
    manual["properties"]["repair_steps"]["items"] = {"anyOf": options}
    return schema
