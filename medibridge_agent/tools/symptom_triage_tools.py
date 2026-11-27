"""Synthetic non-diagnostic symptom urgency triage protocol tool."""

import json
from pathlib import Path
from typing import Any, Optional

from google.adk.tools.tool_context import ToolContext
from pydantic import ValidationError

from medibridge_agent.schemas import (
    GuidedToolError,
    SymptomAssessmentInput,
    SymptomAssessmentOutput,
)

_DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def _load_protocols() -> dict[str, Any]:
    with open(_DATA_DIR / "clinical_protocols.json", encoding="utf-8") as handle:
        return json.load(handle)


def evaluate_symptom_urgency_protocol(
    reported_symptoms: list[str],
    patient_age_years: int,
    duration_hours: int = 24,
    tool_context: ToolContext = None,
) -> dict[str, Any]:
    """Evaluates reported symptoms against synthetic community care triage protocols.

    Matches plain-language patient symptom descriptions against structured
    non-diagnostic community triage guidelines, flags life-threatening red-flag
    indicators requiring immediate 911 escalation, and determines the appropriate
    follow-up clinical specialty and maximum recommended wait window.

    Args:
        reported_symptoms: Non-empty list of plain-language symptoms reported by
            the patient (for example, `["persistent cough", "high fever"]`).
        patient_age_years: Age of the individual in whole years (`0` for infants
            under twelve months, up to `125`).
        duration_hours: Approximate number of hours since the symptoms began.
            Defaults to `24`.
        tool_context: Optional Google ADK `ToolContext` used to store non-PII
            triage outcomes in session state for downstream agents.

    Returns:
        Strict JSON dictionary conforming to `SymptomAssessmentOutput` on success,
        or `GuidedToolError` with explicit `recovery_instructions` if validation fails.
    """
    try:
        cleaned_symptoms = [s.strip() for s in reported_symptoms if s and s.strip()]
        validated_in = SymptomAssessmentInput.model_validate(
            {
                "reported_symptoms": cleaned_symptoms,
                "patient_age_years": patient_age_years,
                "duration_hours": duration_hours,
            }
        )
    except ValidationError as exc:
        return GuidedToolError(
            error_code="INVALID_SYMPTOM_TRIAGE_INPUT",
            message=f"Input schema validation failed: {exc.errors()[0]['msg']}",
            recovery_instructions=(
                "Ask the patient to describe at least one concrete symptom and "
                "confirm a valid age between 0 and 125 years, then call "
                "`evaluate_symptom_urgency_protocol` again."
            ),
            suggested_next_tool="evaluate_symptom_urgency_protocol",
        ).model_dump()

    catalog = _load_protocols()
    joined_lower = " | ".join(s.lower() for s in validated_in.reported_symptoms)

    # 1. Check critical emergency red-flag phrases first
    red_flag_hit = any(
        rf.lower() in joined_lower for rf in catalog.get("red_flag_keywords", [])
    )
    if red_flag_hit:
        emergency_proto = catalog["protocols"][0]
        output = SymptomAssessmentOutput(
            protocol_id=emergency_proto["protocol_id"],
            urgency_tier="TIER_1_EMERGENCY",
            red_flag_detected=True,
            recommended_specialty=emergency_proto["recommended_specialty"],
            max_wait_hours=0,
            care_navigation_guidance=emergency_proto["care_navigation_guidance"],
        )
        if tool_context is not None and getattr(tool_context, "state", None) is not None:
            tool_context.state["last_triage_tier"] = output.urgency_tier
            tool_context.state["recommended_specialty"] = output.recommended_specialty
        return output.model_dump()

    # 2. Age-aware pediatric routing for children under 16 when applicable
    best_protocol: Optional[dict[str, Any]] = None
    best_score = 0
    for proto in catalog.get("protocols", []):
        if proto["urgency_tier"] == "TIER_1_EMERGENCY":
            continue
        score = sum(
            1 for kw in proto["matched_symptoms"] if kw.lower() in joined_lower
        )
        if validated_in.patient_age_years < 16 and proto["recommended_specialty"] == "Pediatrics":
            score += 1
        if score > best_score:
            best_score = score
            best_protocol = proto

    if best_protocol is None:
        # Default safe fallback to routine primary care protocol
        best_protocol = next(
            p
            for p in catalog["protocols"]
            if p["urgency_tier"] == "TIER_3_ROUTINE_PRIMARY"
        )

    output = SymptomAssessmentOutput(
        protocol_id=best_protocol["protocol_id"],
        urgency_tier=best_protocol["urgency_tier"],
        red_flag_detected=False,
        recommended_specialty=best_protocol["recommended_specialty"],
        max_wait_hours=best_protocol["max_wait_hours"],
        care_navigation_guidance=best_protocol["care_navigation_guidance"],
    )
    if tool_context is not None and getattr(tool_context, "state", None) is not None:
        tool_context.state["last_triage_tier"] = output.urgency_tier
        tool_context.state["recommended_specialty"] = output.recommended_specialty
    return output.model_dump()


evaluate_symptom_urgency_protocol.input_json_schema = (  # type: ignore[attr-defined]
    SymptomAssessmentInput.model_json_schema()
)
evaluate_symptom_urgency_protocol.output_json_schema = (  # type: ignore[attr-defined]
    SymptomAssessmentOutput.model_json_schema()
)
