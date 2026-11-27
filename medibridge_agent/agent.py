"""Multi-Agent Orchestration & Strategic Model Routing for MediBridge.

Implements a proven Coordinator + Sequential Multi-Agent architecture in Google ADK:
- `medibridge_care_coordinator` (Flash): low-latency intent triage & delegation.
- `clinic_concierge_agent` (Flash): fast regional clinic slot lookups & memory recall.
- `comprehensive_care_pipeline` (SequentialAgent):
    1. `clinical_triage_agent` (Pro): protocol-grounded symptom urgency evaluation.
    2. `subsidy_eligibility_agent` (Pro): FPL subsidy matching & HITL-gated booking.
    3. `care_plan_critic_agent` (Pro): self-evaluation safety & policy critic.
"""

from __future__ import annotations

from typing import Literal, Optional

from google.adk.agents import LlmAgent, SequentialAgent
from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps.app import App, ResumabilityConfig
from google.adk.tools.function_tool import FunctionTool

from medibridge_agent.config import MediBridgeSettings
from medibridge_agent.guardrails.policy_plugin import MediBridgeGovernancePlugin
from medibridge_agent.memory.compaction import build_adk_compaction_config
from medibridge_agent.observability.tracing import configure_tracing
from medibridge_agent.prompts import (
    CARE_PLAN_CRITIC_INSTRUCTION,
    CLINICAL_TRIAGE_AGENT_INSTRUCTION,
    CONCIERGE_AGENT_INSTRUCTION,
    COORDINATOR_SYSTEM_INSTRUCTION,
    SUBSIDY_ELIGIBILITY_AGENT_INSTRUCTION,
)
from medibridge_agent.tools import (
    confirm_priority_specialist_referral,
    evaluate_symptom_urgency_protocol,
    recall_patient_navigation_history,
    search_regional_clinic_slots,
    submit_subsidy_preauthorization_request,
    verify_community_subsidy_eligibility,
)


def select_model_for_task_complexity(
    task_tier: Literal["FAST_ROUTING_OR_LOOKUP", "COMPLEX_CLINICAL_OR_POLICY_PLANNING"],
    settings: Optional[MediBridgeSettings] = None,
) -> str:
    """Strategically routes requests between low-latency Flash and deep-reasoning Pro."""
    cfg = settings or MediBridgeSettings.from_env()
    if task_tier == "FAST_ROUTING_OR_LOOKUP":
        return cfg.fast_model
    return cfg.reasoning_model


def build_medibridge_multi_agent_system(
    settings: Optional[MediBridgeSettings] = None,
) -> tuple[LlmAgent, App]:
    """Constructs the MediBridge ADK multi-agent hierarchy and governed `App`."""
    cfg = settings or MediBridgeSettings.from_env()
    configure_tracing(cfg)

    fast_model_id = select_model_for_task_complexity("FAST_ROUTING_OR_LOOKUP", cfg)
    pro_model_id = select_model_for_task_complexity(
        "COMPLEX_CLINICAL_OR_POLICY_PLANNING", cfg
    )

    # 1. Fast Specialist Agent (Gemini Flash) for simple directory & history queries
    clinic_concierge_agent = LlmAgent(
        name="clinic_concierge_agent",
        model=fast_model_id,
        description=(
            "Fast clinic logistics concierge for checking regional appointment "
            "slots, clinic languages, and recalling prior navigation sessions."
        ),
        instruction=CONCIERGE_AGENT_INSTRUCTION,
        tools=[
            FunctionTool(search_regional_clinic_slots),
            FunctionTool(recall_patient_navigation_history),
        ],
    )

    # 2. Sequential Multi-Agent Pipeline (Gemini Pro) for complex triage + grants + HITL
    clinical_triage_agent = LlmAgent(
        name="clinical_triage_agent",
        model=pro_model_id,
        description=(
            "Evaluates reported symptoms against synthetic community triage "
            "protocols and flags emergency red-flag escalations."
        ),
        instruction=CLINICAL_TRIAGE_AGENT_INSTRUCTION,
        output_key="triage_assessment",
        tools=[FunctionTool(evaluate_symptom_urgency_protocol)],
    )

    subsidy_eligibility_agent = LlmAgent(
        name="subsidy_eligibility_agent",
        model=pro_model_id,
        description=(
            "Calculates Federal Poverty Level grant eligibility, finds subsidy-accepting "
            "clinic slots, and initiates HITL-gated referrals or grant vouchers."
        ),
        instruction=SUBSIDY_ELIGIBILITY_AGENT_INSTRUCTION,
        output_key="subsidy_and_booking_plan",
        tools=[
            FunctionTool(verify_community_subsidy_eligibility),
            FunctionTool(search_regional_clinic_slots),
            FunctionTool(submit_subsidy_preauthorization_request),
            FunctionTool(confirm_priority_specialist_referral),
        ],
    )

    care_plan_critic_agent = LlmAgent(
        name="care_plan_critic_agent",
        model=pro_model_id,
        description=(
            "Performs clinical non-diagnosis self-evaluation and verifies HITL "
            "compliance before delivering the final care navigation plan."
        ),
        instruction=CARE_PLAN_CRITIC_INSTRUCTION,
        output_key="verified_care_navigation_plan",
    )

    comprehensive_care_pipeline = SequentialAgent(
        name="comprehensive_care_pipeline",
        description=(
            "End-to-end sequential care pipeline executing symptom urgency triage, "
            "community subsidy calculation, clinic slot matching, and safety critique."
        ),
        sub_agents=[
            clinical_triage_agent,
            subsidy_eligibility_agent,
            care_plan_critic_agent,
        ],
    )

    # 3. Root Coordinator Agent (Gemini Flash) delegating across specialized branches
    coordinator = LlmAgent(
        name="medibridge_care_coordinator",
        model=fast_model_id,
        description=(
            "Root community healthcare navigation coordinator routing queries "
            "between fast clinic lookups and the sequential clinical/subsidy pipeline."
        ),
        instruction=COORDINATOR_SYSTEM_INSTRUCTION,
        tools=[FunctionTool(recall_patient_navigation_history)],
        sub_agents=[
            clinic_concierge_agent,
            comprehensive_care_pipeline,
        ],
    )

    governance_plugin = MediBridgeGovernancePlugin()

    adk_app = App(
        name="medibridge_agent",
        root_agent=coordinator,
        plugins=[governance_plugin],
        events_compaction_config=build_adk_compaction_config(),
        context_cache_config=ContextCacheConfig(
            cache_intervals=10,
            ttl_seconds=1800,
            min_tokens=2048,
        ),
        resumability_config=ResumabilityConfig(is_resumable=True),
    )
    return coordinator, adk_app


root_agent, app = build_medibridge_multi_agent_system()
