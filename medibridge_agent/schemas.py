"""Strict JSON/Pydantic schemas for all MediBridge tools and state payloads.

Every tool input and output is validated through explicit Pydantic v2 models
with strict field constraints, descriptions, and structured recovery hints so
the LLM receives deterministic schemas and actionable error recovery instructions.
"""

from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class GuidedToolError(BaseModel):
    """Structured error contract providing explicit recovery guidance to the LLM."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["error"] = Field(
        default="error",
        description="Indicates that the tool invocation did not complete normally.",
    )
    error_code: str = Field(
        ...,
        description="Machine-readable error classification code.",
    )
    message: str = Field(
        ...,
        description="Human-readable explanation of what failed during execution.",
    )
    recovery_instructions: str = Field(
        ...,
        description="Step-by-step instructions telling the LLM how to recover.",
    )
    suggested_next_tool: Optional[str] = Field(
        default=None,
        description="Recommended tool name to invoke next to resolve the issue.",
    )


# ------------------------------------------------------------------------------
# 1. Symptom Triage Protocol Schemas
# ------------------------------------------------------------------------------
class SymptomAssessmentInput(BaseModel):
    """Strict input schema for evaluating non-diagnostic community triage urgency."""

    model_config = ConfigDict(extra="forbid")

    reported_symptoms: list[str] = Field(
        ...,
        min_length=1,
        description="List of patient-described symptoms in plain language.",
    )
    patient_age_years: int = Field(
        ...,
        ge=0,
        le=125,
        description="Age of the individual in years (0 for infants under 1 year).",
    )
    duration_hours: int = Field(
        default=24,
        ge=0,
        le=8760,
        description="Approximate duration in hours since symptoms started.",
    )


class SymptomAssessmentOutput(BaseModel):
    """Strict output schema returned by `evaluate_symptom_urgency_protocol`."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success"] = "success"
    protocol_id: str = Field(..., description="Matched synthetic clinical protocol ID.")
    urgency_tier: Literal[
        "TIER_1_EMERGENCY",
        "TIER_2_SAME_WEEK_URGENT",
        "TIER_3_ROUTINE_PRIMARY",
    ] = Field(..., description="Assigned urgency tier based on protocol rules.")
    red_flag_detected: bool = Field(
        ..., description="True if life-threatening emergency indicators were found."
    )
    recommended_specialty: str = Field(
        ..., description="Target clinic specialty appropriate for follow-up."
    )
    max_wait_hours: int = Field(
        ..., description="Maximum recommended hours before clinical evaluation."
    )
    care_navigation_guidance: str = Field(
        ..., description="Non-diagnostic navigation instructions for the patient."
    )
    disclaimer: str = Field(
        default="Non-diagnostic care navigation guidance only. Call 911 for emergencies.",
        description="Mandatory clinical boundary notice.",
    )


# ------------------------------------------------------------------------------
# 2. Community Subsidy Eligibility Schemas
# ------------------------------------------------------------------------------
class SubsidyEligibilityInput(BaseModel):
    """Strict input schema for checking community health grant eligibility."""

    model_config = ConfigDict(extra="forbid")

    household_size: int = Field(
        ...,
        ge=1,
        le=20,
        description="Total number of dependents and adults in the household.",
    )
    annual_household_income_usd: float = Field(
        ...,
        ge=0.0,
        le=1_000_000.0,
        description="Gross annual household income in USD.",
    )
    is_currently_uninsured: bool = Field(
        ...,
        description="Whether the patient currently lacks active health insurance.",
    )
    required_specialty: str = Field(
        ...,
        min_length=3,
        description="Medical specialty service sought (e.g., 'Pediatrics').",
    )


class MatchedSubsidyProgram(BaseModel):
    """Details of a single qualifying community health grant program."""

    model_config = ConfigDict(extra="forbid")

    program_id: str
    program_name: str
    copay_usd: float
    coverage_percentage: int
    max_annual_benefit_usd: float
    required_documents: list[str]


class SubsidyEligibilityOutput(BaseModel):
    """Strict output schema returned by `verify_community_subsidy_eligibility`."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success"] = "success"
    calculated_fpl_percentage: float = Field(
        ..., description="Calculated Federal Poverty Level percentage."
    )
    eligible: bool = Field(
        ..., description="True if at least one community grant program matched."
    )
    recommended_program: Optional[MatchedSubsidyProgram] = Field(
        default=None,
        description="Best matching subsidy program offering highest coverage.",
    )
    alternative_programs: list[MatchedSubsidyProgram] = Field(
        default_factory=list,
        description="Additional qualifying grant options.",
    )


class SubsidyPreauthInput(BaseModel):
    """Strict input schema for HITL-gated grant voucher pre-authorization."""

    model_config = ConfigDict(extra="forbid")

    case_reference_id: str = Field(
        ..., min_length=4, description="Anonymized patient navigation case ID."
    )
    program_id: str = Field(
        ..., description="Identifier of the qualifying subsidy program."
    )
    estimated_voucher_amount_usd: float = Field(
        ..., gt=0, le=5000, description="Requested grant voucher value in USD."
    )
    human_approval_token: Optional[str] = Field(
        default=None,
        description="Explicit human social-worker approval token when resuming HITL.",
    )


# ------------------------------------------------------------------------------
# 3. Regional Clinic Slot Search & Priority Referral Schemas
# ------------------------------------------------------------------------------
class ClinicSearchInput(BaseModel):
    """Strict input schema for finding nearby community clinic appointment slots."""

    model_config = ConfigDict(extra="forbid")

    zip_code: str = Field(
        ...,
        pattern=r"^\d{5}$",
        description="5-digit US postal zip code of the patient.",
    )
    specialty: str = Field(
        ...,
        min_length=3,
        description="Required clinical specialty from triage output.",
    )
    preferred_language: str = Field(
        default="English",
        description="Preferred spoken language for the appointment.",
    )
    subsidy_program_id: Optional[str] = Field(
        default=None,
        description="Optional grant program ID to verify clinic acceptance.",
    )


class AvailableClinicSlot(BaseModel):
    """Single bookable appointment slot at a synthetic community clinic."""

    model_config = ConfigDict(extra="forbid")

    clinic_id: str
    clinic_name: str
    address: str
    slot_id: str
    specialty: str
    iso_datetime: str
    hours_from_now: int
    clinician: str
    languages_supported: list[str]


class ClinicSearchOutput(BaseModel):
    """Strict output schema returned by `search_regional_clinic_slots`."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success"] = "success"
    matched_slots_count: int
    slots: list[AvailableClinicSlot]


class SpecialistReferralBookingInput(BaseModel):
    """Strict input schema for HITL-gated priority specialist referral booking."""

    model_config = ConfigDict(extra="forbid")

    case_reference_id: str = Field(
        ..., min_length=4, description="Anonymized case tracking identifier."
    )
    clinic_id: str = Field(..., description="Target community clinic identifier.")
    slot_id: str = Field(..., description="Target appointment slot identifier.")
    urgency_tier: Literal[
        "TIER_1_EMERGENCY",
        "TIER_2_SAME_WEEK_URGENT",
        "TIER_3_ROUTINE_PRIMARY",
    ] = Field(..., description="Triage urgency tier justifying the referral.")
    subsidy_program_id: Optional[str] = Field(
        default=None, description="Optional grant voucher program ID to attach."
    )
    human_approval_token: Optional[str] = Field(
        default=None,
        description="Explicit clinical coordinator approval token for HITL release.",
    )


class HitlPendingOutput(BaseModel):
    """Structured response emitted when an action pauses for human confirmation."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["pending_human_approval"] = "pending_human_approval"
    approval_request_id: str
    action_name: str
    risk_level: Literal["HIGH_STAKES_CLINICAL_OR_FINANCIAL"] = (
        "HIGH_STAKES_CLINICAL_OR_FINANCIAL"
    )
    summary_for_reviewer: str
    resume_instructions: str


class ReferralConfirmationOutput(BaseModel):
    """Structured confirmation emitted once human approval is verified."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["confirmed"] = "confirmed"
    booking_confirmation_code: str
    clinic_id: str
    clinic_name: str
    slot_id: str
    iso_datetime: str
    approved_by_token_ref: str
