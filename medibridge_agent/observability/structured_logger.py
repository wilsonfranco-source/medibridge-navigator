"""Structured JSON Audit Logger with explicit Intent vs. Outcome capture.

Replaces raw `print` calls with structured JSON records enriched with
OpenTelemetry trace/span identifiers and automatic PII scrubbing.
"""

from __future__ import annotations

import logging
import sys
from typing import Any, Optional

from pythonjsonlogger.json import JsonFormatter

from medibridge_agent.observability.pii_redactor import PIIRedactor, get_pii_redactor
from medibridge_agent.observability.tracing import get_current_trace_identifiers


class StructuredAuditLogger:
    """Emits PII-scrubbed structured JSON logs capturing Intent vs. Outcome."""

    def __init__(
        self,
        name: str = "medibridge.audit",
        redactor: Optional[PIIRedactor] = None,
        level: int = logging.INFO,
    ) -> None:
        self.redactor = redactor or get_pii_redactor()
        self.records_buffer: list[dict[str, Any]] = []
        self._logger = logging.getLogger(name)
        self._logger.setLevel(level)
        self._logger.propagate = False

        if not self._logger.handlers:
            stream_handler = logging.StreamHandler(sys.stdout)
            formatter = JsonFormatter(
                "%(asctime)s %(levelname)s %(name)s %(message)s"
            )
            stream_handler.setFormatter(formatter)
            self._logger.addHandler(stream_handler)

    def emit(
        self,
        event_type: str,
        message: str,
        *,
        event_phase: str = "SYSTEM",
        agent_name: str = "root_coordinator",
        metadata: Optional[dict[str, Any]] = None,
        level: int = logging.INFO,
    ) -> dict[str, Any]:
        """Emits a structured JSON log record after active PII redaction."""
        trace_id, span_id = get_current_trace_identifiers()
        safe_message = self.redactor.redact_text(message)
        safe_metadata = self.redactor.redact_payload(metadata or {})

        structured_fields: dict[str, Any] = {
            "event_type": event_type,
            "event_phase": event_phase,
            "agent_name": agent_name,
            "logging.googleapis.com/trace": trace_id,
            "logging.googleapis.com/spanId": span_id,
            "metadata": safe_metadata,
        }
        record_snapshot = {"message": safe_message, **structured_fields}
        self.records_buffer.append(record_snapshot)
        self._logger.log(level, safe_message, extra=structured_fields)
        return record_snapshot

    def log_intent(
        self,
        *,
        agent_name: str,
        action_name: str,
        intended_arguments: dict[str, Any],
        invocation_id: str = "",
    ) -> dict[str, Any]:
        """Explicitly logs the agent's intended tool/model action BEFORE execution."""
        return self.emit(
            event_type="AGENT_ACTION_INTENT",
            event_phase="INTENT",
            agent_name=agent_name,
            message=f"Agent '{agent_name}' intends to invoke '{action_name}'.",
            metadata={
                "invocation_id": invocation_id,
                "action_name": action_name,
                "intended_arguments": intended_arguments,
            },
        )

    def log_outcome(
        self,
        *,
        agent_name: str,
        action_name: str,
        actual_outcome: Any,
        outcome_status: str,
        latency_ms: float,
        invocation_id: str = "",
    ) -> dict[str, Any]:
        """Explicitly logs the actual execution outcome AFTER tool/model completion."""
        return self.emit(
            event_type="AGENT_ACTION_OUTCOME",
            event_phase="OUTCOME",
            agent_name=agent_name,
            message=(
                f"Action '{action_name}' completed with status='{outcome_status}' "
                f"in {latency_ms:.2f}ms."
            ),
            metadata={
                "invocation_id": invocation_id,
                "action_name": action_name,
                "outcome_status": outcome_status,
                "latency_ms": round(latency_ms, 2),
                "actual_outcome": actual_outcome,
            },
        )


_DEFAULT_AUDIT_LOGGER: Optional[StructuredAuditLogger] = None


def get_audit_logger() -> StructuredAuditLogger:
    """Returns the shared structured JSON audit logger."""
    global _DEFAULT_AUDIT_LOGGER
    if _DEFAULT_AUDIT_LOGGER is None:
        _DEFAULT_AUDIT_LOGGER = StructuredAuditLogger()
    return _DEFAULT_AUDIT_LOGGER
