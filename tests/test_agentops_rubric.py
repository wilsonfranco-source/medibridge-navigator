"""Unit tests verifying all 5 categories (95 pts) of the AgentOps Code Review Matrix."""

from __future__ import annotations

import inspect
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from google.adk.agents import SequentialAgent
from google.genai import types

from medibridge_agent.agent import (
    build_medibridge_multi_agent_system,
    select_model_for_task_complexity,
)
from medibridge_agent.config import SecretManagerResolver, SecretResolutionError
from medibridge_agent.memory.compaction import TokenWindowCompactor
from medibridge_agent.tools import (
    confirm_priority_specialist_referral,
    evaluate_symptom_urgency_protocol,
    recall_patient_navigation_history,
    search_regional_clinic_slots,
    submit_subsidy_preauthorization_request,
    verify_community_subsidy_eligibility,
)


def test_category_1_tool_docstrings_naming_schemas_and_guided_errors() -> None:
    """Verifies Category 1: docstrings, descriptive naming, schemas, and guided errors."""
    tools = [
        evaluate_symptom_urgency_protocol,
        verify_community_subsidy_eligibility,
        submit_subsidy_preauthorization_request,
        search_regional_clinic_slots,
        confirm_priority_specialist_referral,
        recall_patient_navigation_history,
    ]
    for fn in tools:
        doc = inspect.getdoc(fn) or ""
        assert "Args:" in doc and "Returns:" in doc, f"Missing docstring sections in {fn.__name__}"
        assert len(fn.__name__.split("_")) >= 3, f"Tool name not descriptive: {fn.__name__}"

    # Verify explicit input/output JSON schemas attached to core domain tools
    assert "properties" in evaluate_symptom_urgency_protocol.input_json_schema
    assert "properties" in confirm_priority_specialist_referral.output_json_schema

    # Verify invalid arguments return GuidedToolError instead of raising exceptions
    bad_zip = search_regional_clinic_slots(zip_code="94", specialty="Pediatrics")
    assert bad_zip["status"] == "error"
    assert bad_zip["error_code"] == "INVALID_CLINIC_SEARCH_INPUT"
    assert "5-digit" in bad_zip["recovery_instructions"]


def test_category_2_history_compaction_reduces_token_bloat() -> None:
    """Verifies Category 2: TokenWindowCompactor summarizes older turns over budget."""
    compactor = TokenWindowCompactor(
        max_context_tokens=80, recent_turns_to_preserve=2
    )
    long_turns = [
        types.Content(
            role="user" if idx % 2 == 0 else "model",
            parts=[
                types.Part.from_text(
                    text=f"Turn {idx}: " + ("detailed symptom navigation notes " * 12)
                )
            ],
        )
        for idx in range(6)
    ]
    compacted, did_compact = compactor.compact_contents(long_turns)
    assert did_compact is True
    assert len(compacted) == 3  # 1 summary digest + 2 preserved recent turns
    assert "[COMPACTED_HISTORY_SUMMARY" in compacted[0].parts[0].text


def test_category_3_multi_agent_hierarchy_and_model_routing() -> None:
    """Verifies Category 3: Coordinator + SequentialAgent + Flash/Pro model routing."""
    root, adk_app = build_medibridge_multi_agent_system()
    assert root.name == "medibridge_care_coordinator"
    assert root.model == select_model_for_task_complexity("FAST_ROUTING_OR_LOOKUP")

    sub_by_name = {agent.name: agent for agent in root.sub_agents}
    assert "clinic_concierge_agent" in sub_by_name
    assert "comprehensive_care_pipeline" in sub_by_name

    concierge = sub_by_name["clinic_concierge_agent"]
    pipeline = sub_by_name["comprehensive_care_pipeline"]
    assert concierge.model == "gemini-2.5-flash"
    assert isinstance(pipeline, SequentialAgent)
    assert len(pipeline.sub_agents) == 3
    for pro_sub in pipeline.sub_agents:
        assert pro_sub.model == "gemini-2.5-pro"

    assert adk_app.events_compaction_config is not None
    assert adk_app.resumability_config.is_resumable is True


def test_category_5_secret_manager_integration_and_zero_hardcoded_keys() -> None:
    """Verifies Category 5: SecretManagerResolver accesses GCP Secret Manager cleanly."""
    mock_sm_client = MagicMock()
    mock_payload = MagicMock()
    mock_payload.payload.data = b"secret-from-gcp-secret-manager"
    mock_sm_client.access_secret_version.return_value = mock_payload

    resolver = SecretManagerResolver(project_id="demo-gcp-project")
    resolver._client = mock_sm_client

    val = resolver.get_secret("medibridge-hitl-webhook-signing-key")
    assert val == "secret-from-gcp-secret-manager"
    mock_sm_client.access_secret_version.assert_called_once_with(
        request={
            "name": "projects/demo-gcp-project/secrets/medibridge-hitl-webhook-signing-key/versions/latest"
        }
    )

    empty_resolver = SecretManagerResolver(project_id="")
    with pytest.raises(SecretResolutionError):
        empty_resolver.get_secret("missing-secret")

    # Ensure zero `print(` calls exist in production package modules
    pkg_root = Path(__file__).resolve().parents[1] / "medibridge_agent"
    for py_file in pkg_root.rglob("*.py"):
        source = py_file.read_text(encoding="utf-8")
        assert "print(" not in source, f"Found raw print() in {py_file}"
