"""Distributed Tracing setup using OpenTelemetry and Google Cloud Trace.

Links parent request spans to coordinator routing, specialized sub-agent turns,
and individual tool executions so every query-to-answer lifecycle is traceable.
"""

from __future__ import annotations

from typing import Optional

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
)
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from medibridge_agent.config import MediBridgeSettings

_TRACER_INITIALIZED = False
_MEMORY_SPAN_EXPORTER = InMemorySpanExporter()


def configure_tracing(
    settings: Optional[MediBridgeSettings] = None,
) -> TracerProvider:
    """Initializes OpenTelemetry TracerProvider with memory + optional Cloud Trace."""
    global _TRACER_INITIALIZED
    cfg = settings or MediBridgeSettings.from_env()

    current_provider = trace.get_tracer_provider()
    if _TRACER_INITIALIZED and isinstance(current_provider, TracerProvider):
        return current_provider

    resource = Resource.create(
        {
            "service.name": cfg.otel_service_name,
            "service.namespace": "medibridge.healthcare.navigation",
            "cloud.region": cfg.location,
        }
    )
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(SimpleSpanProcessor(_MEMORY_SPAN_EXPORTER))

    if cfg.enable_cloud_trace:  # pragma: no cover - enabled in GCP Cloud Run
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

        cloud_exporter = CloudTraceSpanExporter(project_id=cfg.project_id)
        provider.add_span_processor(BatchSpanProcessor(cloud_exporter))

    trace.set_tracer_provider(provider)
    _TRACER_INITIALIZED = True
    return provider


def get_tracer(instrumenting_module_name: str = "medibridge_agent") -> trace.Tracer:
    """Returns an OpenTelemetry tracer ensuring the provider is configured."""
    configure_tracing()
    return trace.get_tracer(instrumenting_module_name)


def get_in_memory_span_exporter() -> InMemorySpanExporter:
    """Exposes captured OpenTelemetry spans for deterministic evaluation tests."""
    configure_tracing()
    return _MEMORY_SPAN_EXPORTER


def get_current_trace_identifiers() -> tuple[str, str]:
    """Extracts hex trace_id and span_id from the active OpenTelemetry context."""
    span = trace.get_current_span()
    ctx = span.get_span_context()
    if ctx and ctx.is_valid:
        return f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}"
    return "0" * 32, "0" * 16
