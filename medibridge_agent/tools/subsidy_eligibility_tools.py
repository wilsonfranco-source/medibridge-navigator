"""Community health grant eligibility calculation and HITL voucher pre-authorization tools."""

import json
import uuid
from pathlib import Path
from typing import Any, Optional

from google.adk.tools.tool_context import ToolContext
from pydantic import ValidationError

from medibridge_agent.guardrails.hitl import get_human_approval_gate
from medibridge_agent.schemas import (
    GuidedToolError,
    MatchedSubsidyProgram,
    SubsidyEligibilityInput,
    SubsidyEligibilityOutput,
    SubsidyPreauthInput,
)

_DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def _load_subsidies() -> dict[str, Any]:
    with open(_DATA_DIR / "community_subsidies.json", encoding="utf-8") as handle:
        return json.load(handle)


def verify_community_subsidy_eligibility(
    household_size: int,
    annual_household_income_usd: float,
    is_currently_uninsured: bool,
    required_specialty: str,
    tool_context: ToolContext = None,
) -> dict[str, Any]:
    """Calculates Federal Poverty Level (FPL) ratio and matches health subsidy grants.

    Evaluates household size, annual gross income, insurance status, and target
    clinical specialty against synthetic community health grant rules to identify
    copay reductions and annual voucher benefits.

    Args:
        household_size: Total number of adults and dependents in the household
            (must be between `1` and `20`).
        annual_household_income_usd: Gross annual household income in USD
            (`0.0` up to `1000000.0`).
        is_currently_uninsured: `True` if the individual has no active coverage.
        required_specialty: Clinical specialty to verify benefit coverage against
            (for example, `'Endocrinology & Community Internal Medicine'`).
        tool_context: Optional Google ADK `ToolContext` storing matched subsidy IDs.

    Returns:
        Strict JSON dictionary conforming to `SubsidyEligibilityOutput`, or
        `GuidedToolError` with recovery instructions if parameters are invalid.
    """
    try:
        validated = SubsidyEligibilityInput.model_validate(
            {
                "household_size": household_size,
                "annual_household_income_usd": annual_household_income_usd,
                "is_currently_uninsured": is_currently_uninsured,
                "required_specialty": required_specialty.strip(),
            }
        )
    except ValidationError as exc:
        return GuidedToolError(
            error_code="INVALID_SUBSIDY_ELIGIBILITY_INPUT",
            message=f"Subsidy input validation error: {exc.errors()[0]['msg']}",
            recovery_instructions=(
                "Verify that `household_size` is at least 1, `annual_household_income_usd` "
                "is non-negative, and `required_specialty` matches a valid clinic specialty "
                "returned by `evaluate_symptom_urgency_protocol`."
            ),
            suggested_next_tool="evaluate_symptom_urgency_protocol",
        ).model_dump()

    catalog = _load_subsidies()
    meta = catalog["metadata"]
    fpl_baseline = meta["base_annual_poverty_guideline_single"] + (
        (validated.household_size - 1) * meta["per_additional_household_member"]
    )
    fpl_pct = round((validated.annual_household_income_usd / fpl_baseline) * 100.0, 2)

    matched_programs: list[MatchedSubsidyProgram] = []
    req_spec_lower = validated.required_specialty.lower()

    for prog in catalog.get("programs", []):
        if fpl_pct > prog["max_fpl_percentage"]:
            continue
        if prog["eligible_uninsured_only"] and not validated.is_currently_uninsured:
            continue

        specialty_covered = any(
            req_spec_lower in cov.lower() or cov.lower() in req_spec_lower
            for cov in prog["covered_services"]
        )
        if not specialty_covered:
            continue

        matched_programs.append(
            MatchedSubsidyProgram(
                program_id=prog["program_id"],
                program_name=prog["program_name"],
                copay_usd=prog["copay_usd"],
                coverage_percentage=prog["coverage_percentage"],
                max_annual_benefit_usd=prog["max_annual_benefit_usd"],
                required_documents=prog["required_documents"],
            )
        )

    matched_programs.sort(key=lambda p: p.coverage_percentage, reverse=True)
    recommended = matched_programs[0] if matched_programs else None

    if tool_context is not None and getattr(tool_context, "state", None) is not None:
        tool_context.state["calculated_fpl_percentage"] = fpl_pct
        if recommended:
            tool_context.state["recommended_subsidy_id"] = recommended.program_id

    return SubsidyEligibilityOutput(
        calculated_fpl_percentage=fpl_pct,
        eligible=recommended is not None,
        recommended_program=recommended,
        alternative_programs=matched_programs[1:],
    ).model_dump()


def submit_subsidy_preauthorization_request(
    case_reference_id: str,
    program_id: str,
    estimated_voucher_amount_usd: float,
    human_approval_token: Optional[str] = None,
    tool_context: ToolContext = None,
) -> dict[str, Any]:
    """Submits a high-stakes community grant voucher pre-authorization (HITL-gated).

    Disbursing public health grant funds requires explicit Human-in-the-Loop
    review by an authorized social worker. If `human_approval_token` is omitted
    or unverified, execution pauses cleanly and returns `pending_human_approval`.

    Args:
        case_reference_id: Anonymized patient navigation case identifier
            (for example, `'CASE-2026-104'`). Never pass patient PII here.
        program_id: Qualifying grant program identifier returned by
            `verify_community_subsidy_eligibility` (e.g., `'SUB-CARE-100'`).
        estimated_voucher_amount_usd: Requested grant allocation in USD (`> 0`
            and `<= 5000`).
        human_approval_token: Optional signed HMAC approval token provided by a
            social worker after reviewing the paused HITL request.
        tool_context: Optional Google ADK `ToolContext` for confirmation hooks.

    Returns:
        Dictionary representing `HitlPendingOutput` when awaiting human approval,
        a confirmed voucher allocation record when approved, or `GuidedToolError`.
    """
    try:
        validated = SubsidyPreauthInput.model_validate(
            {
                "case_reference_id": case_reference_id.strip(),
                "program_id": program_id.strip(),
                "estimated_voucher_amount_usd": estimated_voucher_amount_usd,
                "human_approval_token": human_approval_token,
            }
        )
    except ValidationError as exc:
        return GuidedToolError(
            error_code="INVALID_SUBSIDY_PREAUTH_INPUT",
            message=f"Voucher pre-authorization schema error: {exc.errors()[0]['msg']}",
            recovery_instructions=(
                "Provide a valid anonymized `case_reference_id` (4+ chars), a valid "
                "`program_id` from `verify_community_subsidy_eligibility`, and a voucher "
                "amount between $1 and $5,000."
            ),
            suggested_next_tool="verify_community_subsidy_eligibility",
        ).model_dump()

    catalog = _load_subsidies()
    program = next(
        (p for p in catalog["programs"] if p["program_id"] == validated.program_id),
        None,
    )
    if program is None:
        valid_ids = [p["program_id"] for p in catalog["programs"]]
        return GuidedToolError(
            error_code="UNKNOWN_SUBSIDY_PROGRAM_ID",
            message=f"Program '{validated.program_id}' does not exist in grant catalog.",
            recovery_instructions=(
                f"Run `verify_community_subsidy_eligibility` first or select one of "
                f"the valid subsidy IDs: {valid_ids}."
            ),
            suggested_next_tool="verify_community_subsidy_eligibility",
        ).model_dump()

    if validated.estimated_voucher_amount_usd > program["max_annual_benefit_usd"]:
        return GuidedToolError(
            error_code="VOUCHER_EXCEEDS_ANNUAL_CAP",
            message=(
                f"Requested amount ${validated.estimated_voucher_amount_usd:.2f} exceeds "
                f"program cap ${program['max_annual_benefit_usd']:.2f}."
            ),
            recovery_instructions=(
                f"Reduce `estimated_voucher_amount_usd` to <= "
                f"${program['max_annual_benefit_usd']:.2f} and retry."
            ),
            suggested_next_tool="submit_subsidy_preauthorization_request",
        ).model_dump()

    hitl_gate = get_human_approval_gate()
    pending_stop = hitl_gate.verify_or_halt(
        action_name="submit_subsidy_preauthorization_request",
        summary_for_reviewer=(
            f"Approve ${validated.estimated_voucher_amount_usd:.2f} grant voucher under "
            f"{program['program_name']} ({validated.program_id}) for case "
            f"{validated.case_reference_id}."
        ),
        payload={
            "case_reference_id": validated.case_reference_id,
            "program_id": validated.program_id,
            "estimated_voucher_amount_usd": validated.estimated_voucher_amount_usd,
        },
        human_approval_token=validated.human_approval_token,
        tool_context=tool_context,
    )
    if pending_stop is not None:
        return pending_stop.model_dump()

    voucher_code = f"VCH-{uuid.uuid4().hex[:8].upper()}"
    return {
        "status": "confirmed",
        "voucher_authorization_code": voucher_code,
        "case_reference_id": validated.case_reference_id,
        "program_id": validated.program_id,
        "approved_amount_usd": validated.estimated_voucher_amount_usd,
    }


verify_community_subsidy_eligibility.input_json_schema = (  # type: ignore[attr-defined]
    SubsidyEligibilityInput.model_json_schema()
)
verify_community_subsidy_eligibility.output_json_schema = (  # type: ignore[attr-defined]
    SubsidyEligibilityOutput.model_json_schema()
)
submit_subsidy_preauthorization_request.input_json_schema = (  # type: ignore[attr-defined]
    SubsidyPreauthInput.model_json_schema()
)
