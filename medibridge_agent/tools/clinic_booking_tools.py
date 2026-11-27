"""Regional community clinic search, memory recall, and HITL referral booking tools."""

import json
import uuid
from pathlib import Path
from typing import Any, Optional

from google.adk.tools.tool_context import ToolContext
from pydantic import ValidationError

from medibridge_agent.guardrails.hitl import get_human_approval_gate
from medibridge_agent.memory.persistent_store import get_persistent_memory_store
from medibridge_agent.schemas import (
    AvailableClinicSlot,
    ClinicSearchInput,
    ClinicSearchOutput,
    GuidedToolError,
    ReferralConfirmationOutput,
    SpecialistReferralBookingInput,
)

_DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def _load_clinics() -> dict[str, Any]:
    with open(_DATA_DIR / "regional_clinics.json", encoding="utf-8") as handle:
        return json.load(handle)


def search_regional_clinic_slots(
    zip_code: str,
    specialty: str,
    preferred_language: str = "English",
    subsidy_program_id: Optional[str] = None,
    tool_context: ToolContext = None,
) -> dict[str, Any]:
    """Searches nearby synthetic community clinics for open specialty slots.

    Filters regional community health centers by 5-digit postal code proximity,
    clinical specialty, spoken language support, and subsidy grant acceptance.
    Returns structured recovery guidance when a neighborhood clinic is capacity-locked
    or outside the covered service area.

    Args:
        zip_code: 5-digit US postal zip code of the patient (e.g., `'94110'`).
        specialty: Target clinical specialty required (for example,
            `'Pulmonology & Urgent Primary Care'` or `'Pediatrics'`).
        preferred_language: Preferred appointment language (defaults to `'English'`).
        subsidy_program_id: Optional community subsidy ID (e.g., `'SUB-CARE-100'`)
            to filter clinics that accept the patient's grant voucher.
        tool_context: Optional Google ADK `ToolContext`.

    Returns:
        Strict JSON dictionary conforming to `ClinicSearchOutput`, or `GuidedToolError`
        explaining how to broaden zip codes or switch clinics.
    """
    try:
        validated = ClinicSearchInput.model_validate(
            {
                "zip_code": zip_code.strip(),
                "specialty": specialty.strip(),
                "preferred_language": preferred_language.strip() or "English",
                "subsidy_program_id": subsidy_program_id.strip()
                if subsidy_program_id
                else None,
            }
        )
    except ValidationError as exc:
        return GuidedToolError(
            error_code="INVALID_CLINIC_SEARCH_INPUT",
            message=f"Clinic search parameter validation failed: {exc.errors()[0]['msg']}",
            recovery_instructions=(
                "Ensure `zip_code` is an exact 5-digit US postal code (such as '94110' "
                "or '94103') and `specialty` is at least 3 characters long."
            ),
            suggested_next_tool="search_regional_clinic_slots",
        ).model_dump()

    directory = _load_clinics()
    matched_slots: list[AvailableClinicSlot] = []
    locked_clinics_in_area: list[str] = []
    spec_lower = validated.specialty.lower()
    lang_lower = validated.preferred_language.lower()

    for clinic in directory.get("clinics", []):
        in_area = (
            validated.zip_code == clinic["zip_code"]
            or validated.zip_code in clinic.get("nearby_zip_codes", [])
        )
        if not in_area:
            continue

        if clinic.get("capacity_locked"):
            locked_clinics_in_area.append(clinic["clinic_name"])
            continue

        if (
            validated.subsidy_program_id
            and validated.subsidy_program_id not in clinic.get("accepts_subsidy_programs", [])
        ):
            continue

        lang_ok = any(
            lang_lower == supported.lower()
            for supported in clinic.get("languages_supported", [])
        )
        if not lang_ok:
            continue

        for slot in clinic.get("available_slots", []):
            if spec_lower in slot["specialty"].lower() or slot["specialty"].lower() in spec_lower:
                matched_slots.append(
                    AvailableClinicSlot(
                        clinic_id=clinic["clinic_id"],
                        clinic_name=clinic["clinic_name"],
                        address=clinic["address"],
                        slot_id=slot["slot_id"],
                        specialty=slot["specialty"],
                        iso_datetime=slot["iso_datetime"],
                        hours_from_now=slot["hours_from_now"],
                        clinician=slot["clinician"],
                        languages_supported=clinic["languages_supported"],
                    )
                )

    if not matched_slots:
        locked_note = (
            f" Note: {', '.join(locked_clinics_in_area)} is currently capacity-locked."
            if locked_clinics_in_area
            else ""
        )
        return GuidedToolError(
            error_code="NO_AVAILABLE_CLINIC_SLOTS",
            message=(
                f"No open '{validated.specialty}' slots found near zip '{validated.zip_code}' "
                f"for language '{validated.preferred_language}'.{locked_note}"
            ),
            recovery_instructions=(
                "Retry `search_regional_clinic_slots` using neighboring Metro Valley hub "
                "zip codes `'94110'` or `'94103'`, or relax `preferred_language` to "
                "`'English'` / `'Spanish'` if acceptable to the patient."
            ),
            suggested_next_tool="search_regional_clinic_slots",
        ).model_dump()

    matched_slots.sort(key=lambda s: s.hours_from_now)
    return ClinicSearchOutput(
        matched_slots_count=len(matched_slots),
        slots=matched_slots,
    ).model_dump()


def confirm_priority_specialist_referral(
    case_reference_id: str,
    clinic_id: str,
    slot_id: str,
    urgency_tier: str,
    subsidy_program_id: Optional[str] = None,
    human_approval_token: Optional[str] = None,
    tool_context: ToolContext = None,
) -> dict[str, Any]:
    """Books a priority community specialist referral with mandatory HITL approval.

    Validates clinic capacity and urgency safety rules (refusing routine clinic
    booking for `TIER_1_EMERGENCY` cases that belong in an Emergency Department),
    and halts execution via `HumanApprovalGate` until a human clinical coordinator
    confirms the referral.

    Args:
        case_reference_id: Anonymized patient case tracking ID (e.g., `'CASE-2026-09'`).
        clinic_id: Identifier of the target community clinic (e.g., `'CLINIC-MV-01'`).
        slot_id: Identifier of the appointment slot (e.g., `'SLOT-MV01-A'`).
        urgency_tier: Triage urgency tier (`'TIER_1_EMERGENCY'`,
            `'TIER_2_SAME_WEEK_URGENT'`, or `'TIER_3_ROUTINE_PRIMARY'`).
        subsidy_program_id: Optional grant program ID attached to the referral.
        human_approval_token: Optional signed HMAC coordinator approval token.
        tool_context: Optional Google ADK `ToolContext`.

    Returns:
        `HitlPendingOutput` dictionary when awaiting human approval,
        `ReferralConfirmationOutput` once confirmed, or `GuidedToolError` with
        recovery instructions if the clinic is capacity-locked or emergency-blocked.
    """
    try:
        validated = SpecialistReferralBookingInput.model_validate(
            {
                "case_reference_id": case_reference_id.strip(),
                "clinic_id": clinic_id.strip(),
                "slot_id": slot_id.strip(),
                "urgency_tier": urgency_tier.strip(),
                "subsidy_program_id": subsidy_program_id.strip()
                if subsidy_program_id
                else None,
                "human_approval_token": human_approval_token,
            }
        )
    except ValidationError as exc:
        return GuidedToolError(
            error_code="INVALID_REFERRAL_BOOKING_INPUT",
            message=f"Referral booking schema error: {exc.errors()[0]['msg']}",
            recovery_instructions=(
                "Verify `clinic_id` and `slot_id` via `search_regional_clinic_slots` "
                "and pass a valid `urgency_tier` from `evaluate_symptom_urgency_protocol`."
            ),
            suggested_next_tool="search_regional_clinic_slots",
        ).model_dump()

    if validated.urgency_tier == "TIER_1_EMERGENCY":
        return GuidedToolError(
            error_code="EMERGENCY_CASE_CANNOT_BOOK_OUTPATIENT_SLOT",
            message="Outpatient clinic referrals are blocked for TIER_1_EMERGENCY cases.",
            recovery_instructions=(
                "Do NOT book an outpatient clinic slot. Immediately instruct the "
                "individual to call 911 or proceed to the nearest Emergency Department."
            ),
            suggested_next_tool=None,
        ).model_dump()

    directory = _load_clinics()
    clinic = next(
        (c for c in directory["clinics"] if c["clinic_id"] == validated.clinic_id),
        None,
    )
    if clinic is None:
        return GuidedToolError(
            error_code="CLINIC_NOT_FOUND",
            message=f"Clinic '{validated.clinic_id}' was not found in the regional directory.",
            recovery_instructions=(
                "Call `search_regional_clinic_slots` with zip code `'94110'` or `'94103'` "
                "to retrieve valid `clinic_id` and `slot_id` pairs."
            ),
            suggested_next_tool="search_regional_clinic_slots",
        ).model_dump()

    if clinic.get("capacity_locked"):
        return GuidedToolError(
            error_code="CLINIC_AT_CAPACITY_LOCK",
            message=f"Clinic '{clinic['clinic_name']}' ({validated.clinic_id}) is currently locked at full capacity.",
            recovery_instructions=(
                "Call `search_regional_clinic_slots` using zip code `'94110'` "
                "(Sunrise Community Health Center) or `'94103'` (Harborview Clinic) "
                "to select an open alternative slot."
            ),
            suggested_next_tool="search_regional_clinic_slots",
        ).model_dump()

    slot = next(
        (s for s in clinic.get("available_slots", []) if s["slot_id"] == validated.slot_id),
        None,
    )
    if slot is None:
        return GuidedToolError(
            error_code="SLOT_UNAVAILABLE",
            message=f"Slot '{validated.slot_id}' is not available at '{clinic['clinic_name']}'.",
            recovery_instructions=(
                "Invoke `search_regional_clinic_slots` to list currently open `slot_id` "
                f"options at `{validated.clinic_id}`."
            ),
            suggested_next_tool="search_regional_clinic_slots",
        ).model_dump()

    hitl_gate = get_human_approval_gate()
    pending_stop = hitl_gate.verify_or_halt(
        action_name="confirm_priority_specialist_referral",
        summary_for_reviewer=(
            f"Approve {validated.urgency_tier} specialist referral for case "
            f"{validated.case_reference_id} at {clinic['clinic_name']} "
            f"({slot['specialty']} on {slot['iso_datetime']})."
        ),
        payload={
            "case_reference_id": validated.case_reference_id,
            "clinic_id": validated.clinic_id,
            "slot_id": validated.slot_id,
            "urgency_tier": validated.urgency_tier,
            "subsidy_program_id": validated.subsidy_program_id,
        },
        human_approval_token=validated.human_approval_token,
        tool_context=tool_context,
    )
    if pending_stop is not None:
        return pending_stop.model_dump()

    confirmation_code = f"REF-{uuid.uuid4().hex[:8].upper()}"
    return ReferralConfirmationOutput(
        booking_confirmation_code=confirmation_code,
        clinic_id=clinic["clinic_id"],
        clinic_name=clinic["clinic_name"],
        slot_id=slot["slot_id"],
        iso_datetime=slot["iso_datetime"],
        approved_by_token_ref=(validated.human_approval_token or "ADK_NATIVE_CONFIRMATION")[:18],
    ).model_dump()


def recall_patient_navigation_history(
    search_query: str,
    user_id: str = "anonymous-patient",
    top_k: int = 3,
    tool_context: ToolContext = None,
) -> dict[str, Any]:
    """Retrieves PII-redacted prior navigation memories from persistent vector storage.

    Queries the persistent Firestore / SQLite vector store to recall prior symptom
    triage outcomes, subsidy eligibility calculations, or pending case IDs across
    conversational sessions.

    Args:
        search_query: Natural-language query describing the context to retrieve
            (for example, `'prior endocrinology subsidy eligibility'`).
        user_id: Anonymized user identifier scoped to the current session.
        top_k: Maximum number of matching memory entries to return (`1` to `10`).
        tool_context: Optional Google ADK `ToolContext`.

    Returns:
        Dictionary containing `status="success"` and `memories`, or `GuidedToolError`.
    """
    if not search_query or len(search_query.strip()) < 2:
        return GuidedToolError(
            error_code="EMPTY_MEMORY_QUERY",
            message="Memory search query must contain at least 2 characters.",
            recovery_instructions=(
                "Pass a concise keyword phrase such as `'subsidy eligibility'` or "
                "`'clinic referral'` to `recall_patient_navigation_history`."
            ),
            suggested_next_tool="recall_patient_navigation_history",
        ).model_dump()

    effective_user = user_id
    if tool_context is not None and getattr(tool_context, "user_id", None):
        effective_user = tool_context.user_id

    bounded_k = max(1, min(int(top_k), 10))
    store = get_persistent_memory_store()
    matches = store.search_semantic_memories(
        user_id=effective_user,
        query=search_query.strip(),
        top_k=bounded_k,
    )
    return {
        "status": "success",
        "user_id": effective_user,
        "matched_count": len(matches),
        "memories": matches,
    }


search_regional_clinic_slots.input_json_schema = (  # type: ignore[attr-defined]
    ClinicSearchInput.model_json_schema()
)
search_regional_clinic_slots.output_json_schema = (  # type: ignore[attr-defined]
    ClinicSearchOutput.model_json_schema()
)
confirm_priority_specialist_referral.input_json_schema = (  # type: ignore[attr-defined]
    SpecialistReferralBookingInput.model_json_schema()
)
confirm_priority_specialist_referral.output_json_schema = (  # type: ignore[attr-defined]
    ReferralConfirmationOutput.model_json_schema()
)
