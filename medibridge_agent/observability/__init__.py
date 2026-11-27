"""Observability package: PII redaction, OpenTelemetry tracing, and JSON logging."""

from medibridge_agent.observability.pii_redactor import PIIRedactor, get_pii_redactor
from medibridge_agent.observability.structured_logger import (
    StructuredAuditLogger,
    get_audit_logger,
)
from medibridge_agent.observability.tracing import (
    configure_tracing,
    get_in_memory_span_exporter,
    get_tracer,
)

__all__ = [
    "PIIRedactor",
    "StructuredAuditLogger",
    "configure_tracing",
    "get_audit_logger",
    "get_in_memory_span_exporter",
    "get_pii_redactor",
    "get_tracer",
]
