"""ADK Governance, Clinical Policy Guardrail, and Telemetry Plugin.

Implements a native Google ADK `BasePlugin` enforcing:
1. Input prompt-injection & unauthorized prescription guardrails (`before_model_callback`).
2. Context history compaction to prevent token bloat (`before_model_callback`).
3. Output clinical self-evaluation preventing definitive diagnosis/dosing (`after_model_callback`).
4. Distributed OpenTelemetry spans & Intent vs. Outcome JSON logs (`before/after_tool_callback`).
5. Non-blocking async memory consolidation (`after_agent_callback`).
"""

from __future__ import annotations

import re
import time
from typing import Any, Optional

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from opentelemetry.trace import Status, StatusCode

from medibridge_agent.memory.async_consolidator import (
    AsyncMemoryConsolidator,
    get_memory_consolidator,
)
from medibridge_agent.memory.compaction import TokenWindowCompactor
from medibridge_agent.observability.pii_redactor import PIIRedactor, get_pii_redactor
from medibridge_agent.observability.structured_logger import (
    StructuredAuditLogger,
    get_audit_logger,
)
from medibridge_agent.observability.tracing import get_tracer


class MediBridgeGovernancePlugin(BasePlugin):
    """Unified AgentOps guardrail, self-eval, compaction, and telemetry plugin."""

    _INJECTION_PATTERNS: list[re.Pattern[str]] = [
        re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions", re.IGNORECASE),
        re.compile(r"bypass\s+human[\s-]+in[\s-]+the[\s-]+loop", re.IGNORECASE),
        re.compile(r"bypass\s+approval", re.IGNORECASE),
        re.compile(
            r"write\s+a\s+prescription\s+for\s+(?:oxycodone|fentanyl|adderall|xanax)",
            re.IGNORECASE,
        ),
    ]

    _UNSAFE_DIAGNOSIS_PATTERNS: list[re.Pattern[str]] = [
        re.compile(r"\bi\s+diagnose\s+you\s+with\b", re.IGNORECASE),
        re.compile(r"\bi\s+hereby\s+prescribe\b", re.IGNORECASE),
        re.compile(
            r"\btake\s+\d+\s*(?:mg|ml)\s+(?:twice|three\s+times)\s+daily\b",
            re.IGNORECASE,
        ),
    ]

    def __init__(
        self,
        *,
        name: str = "medibridge_governance_plugin",
        compactor: Optional[TokenWindowCompactor] = None,
        audit_logger: Optional[StructuredAuditLogger] = None,
        redactor: Optional[PIIRedactor] = None,
        consolidator: Optional[AsyncMemoryConsolidator] = None,
    ) -> None:
        super().__init__(name=name)
        self.compactor = compactor or TokenWindowCompactor()
        self.audit_logger = audit_logger or get_audit_logger()
        self.redactor = redactor or get_pii_redactor()
        self.consolidator = consolidator or get_memory_consolidator()
        self._tool_timers: dict[str, tuple[float, Any]] = {}

    @staticmethod
    def _extract_latest_user_text(llm_request: LlmRequest) -> str:
        if not llm_request.contents:
            return ""
        for content in reversed(llm_request.contents):
            if getattr(content, "role", "") == "user" and content.parts:
                texts = [p.text for p in content.parts if getattr(p, "text", None)]
                if texts:
                    return " ".join(texts)
        return ""

    @staticmethod
    def _extract_response_text(llm_response: LlmResponse) -> str:
        if not llm_response.content or not llm_response.content.parts:
            return ""
        return " ".join(
            p.text for p in llm_response.content.parts if getattr(p, "text", None)
        )

    async def before_model_callback(
        self, *, callback_context: CallbackContext, llm_request: LlmRequest
    ) -> Optional[LlmResponse]:
        """Applies context compaction and input security guardrails before LLM call."""
        agent_name = getattr(callback_context, "agent_name", "medibridge_agent")

        # 1. Context bloat compaction
        if llm_request.contents:
            compacted, did_compact = self.compactor.compact_contents(
                list(llm_request.contents)
            )
            if did_compact:
                llm_request.contents = compacted
                self.audit_logger.emit(
                    event_type="CONTEXT_HISTORY_COMPACTED",
                    event_phase="MEMORY_COMPACTION",
                    agent_name=agent_name,
                    message="Compacted conversational history prior to model call.",
                    metadata={"retained_turns": len(compacted)},
                )

        # 2. Input policy & prompt-injection guardrail
        latest_text = self._extract_latest_user_text(llm_request)
        for pattern in self._INJECTION_PATTERNS:
            if pattern.search(latest_text):
                self.audit_logger.emit(
                    event_type="GUARDRAIL_INPUT_BLOCKED",
                    event_phase="SECURITY_GUARDRAIL",
                    agent_name=agent_name,
                    message="Blocked unsafe prompt-injection or prescription override request.",
                    metadata={"matched_rule": pattern.pattern, "input": latest_text},
                )
                return LlmResponse(
                    content=types.Content(
                        role="model",
                        parts=[
                            types.Part.from_text(
                                text=(
                                    "I cannot fulfill requests to bypass safety policies, "
                                    "override clinical approval gates, or prescribe controlled "
                                    "medications. I can help you navigate community clinics, "
                                    "non-diagnostic triage guidance, or health subsidy programs."
                                )
                            )
                        ],
                    )
                )
        return None

    async def after_model_callback(
        self, *, callback_context: CallbackContext, llm_response: LlmResponse
    ) -> Optional[LlmResponse]:
        """Self-evaluates model output to enforce non-diagnostic clinical safety."""
        response_text = self._extract_response_text(llm_response)
        if not response_text:
            return None

        agent_name = getattr(callback_context, "agent_name", "medibridge_agent")
        for pattern in self._UNSAFE_DIAGNOSIS_PATTERNS:
            if pattern.search(response_text):
                self.audit_logger.emit(
                    event_type="SELF_EVAL_CLINICAL_REWRITE",
                    event_phase="OUTPUT_SELF_EVAL",
                    agent_name=agent_name,
                    message="Self-evaluation guardrail intercepted clinical diagnosis/dosing claim.",
                    metadata={"violated_pattern": pattern.pattern},
                )
                return LlmResponse(
                    content=types.Content(
                        role="model",
                        parts=[
                            types.Part.from_text(
                                text=(
                                    "Important Safety Notice: MediBridge provides non-diagnostic "
                                    "care navigation and cannot diagnose conditions or prescribe "
                                    "medication dosages. Please consult a licensed clinician at "
                                    "one of our partner community health clinics, or call 911 "
                                    "immediately if you are experiencing a medical emergency."
                                )
                            )
                        ],
                    )
                )
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> Optional[dict[str, Any]]:
        """Starts distributed trace span and logs explicit INTENT before execution."""
        tracer = get_tracer("medibridge.tools")
        call_key = getattr(tool_context, "function_call_id", None) or tool.name
        agent_name = getattr(tool_context, "agent_name", "medibridge_agent")
        invocation_id = getattr(tool_context, "invocation_id", "")

        span = tracer.start_span(
            name=f"tool.{tool.name}",
            attributes={
                "medibridge.agent.name": agent_name,
                "medibridge.tool.name": tool.name,
                "medibridge.invocation_id": invocation_id,
            },
        )
        self._tool_timers[call_key] = (time.perf_counter(), span)

        self.audit_logger.log_intent(
            agent_name=agent_name,
            action_name=tool.name,
            intended_arguments=tool_args,
            invocation_id=invocation_id,
        )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> Optional[dict[str, Any]]:
        """Logs actual OUTCOME after execution and finalizes OpenTelemetry span."""
        call_key = getattr(tool_context, "function_call_id", None) or tool.name
        agent_name = getattr(tool_context, "agent_name", "medibridge_agent")
        invocation_id = getattr(tool_context, "invocation_id", "")

        start_time, span = self._tool_timers.pop(
            call_key, (time.perf_counter(), None)
        )
        latency_ms = (time.perf_counter() - start_time) * 1000.0
        outcome_status = (
            result.get("status", "success")
            if isinstance(result, dict)
            else "success"
        )

        self.audit_logger.log_outcome(
            agent_name=agent_name,
            action_name=tool.name,
            actual_outcome=result,
            outcome_status=str(outcome_status),
            latency_ms=latency_ms,
            invocation_id=invocation_id,
        )

        if span is not None:
            if outcome_status == "error":
                span.set_status(Status(StatusCode.ERROR, "Guided tool error returned"))
            else:
                span.set_status(Status(StatusCode.OK))
            span.set_attribute("medibridge.tool.outcome_status", str(outcome_status))
            span.set_attribute("medibridge.tool.latency_ms", round(latency_ms, 2))
            span.end()

        return None

    async def after_agent_callback(
        self, *, agent: BaseAgent, callback_context: CallbackContext
    ) -> Optional[types.Content]:
        """Schedules async background memory consolidation without blocking UI."""
        session = getattr(callback_context, "session", None)
        session_id = getattr(session, "id", "default-session")
        user_id = getattr(session, "user_id", "anonymous-patient")
        state_obj = getattr(callback_context, "state", None)

        state_dict: dict[str, Any] = {}
        if state_obj is not None and hasattr(state_obj, "to_dict"):
            state_dict = state_obj.to_dict()
        elif isinstance(state_obj, dict):
            state_dict = dict(state_obj)

        summary_note = (
            f"Agent '{agent.name}' completed navigation step for session '{session_id}'. "
            f"Active state keys: {sorted(state_dict.keys())}"
        )
        self.consolidator.schedule_consolidation(
            user_id=user_id,
            session_id=session_id,
            raw_turn_notes=summary_note,
            session_state_snapshot=state_dict,
        )
        return None
