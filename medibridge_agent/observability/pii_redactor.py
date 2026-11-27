"""Active PII Redaction pipeline for logs and persistent patient memory.

Combines deterministic local regex scrubbing (always active, zero-latency) with
optional Google Cloud Sensitive Data Protection (`google-cloud-dlp`) inspection
and de-identification so sensitive healthcare identifiers never reach disk or logs.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from google.cloud import dlp_v2

from medibridge_agent.config import MediBridgeSettings


class PIIRedactor:
    """Actively scrubs PII/PHI from strings, dictionaries, and lists before storage."""

    _PATTERNS: list[tuple[str, re.Pattern[str]]] = [
        (
            "[REDACTED_SSN]",
            re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
        ),
        (
            "[REDACTED_MRN]",
            re.compile(r"\bMRN[-:\s]*\d{5,12}\b", re.IGNORECASE),
        ),
        (
            "[REDACTED_EMAIL]",
            re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        ),
        (
            "[REDACTED_PHONE]",
            re.compile(
                r"(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}\b"
            ),
        ),
        (
            "[REDACTED_DOB]",
            re.compile(
                r"\b(?:DOB|Date of Birth)\s*[:=-]?\s*\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b",
                re.IGNORECASE,
            ),
        ),
        (
            "[REDACTED_CARD]",
            re.compile(r"\b(?:\d[ -]*?){13,16}\b"),
        ),
    ]

    _SENSITIVE_FIELD_KEYS = frozenset(
        {
            "ssn",
            "social_security_number",
            "patient_name",
            "full_name",
            "email",
            "phone",
            "phone_number",
            "street_address",
            "date_of_birth",
            "dob",
            "medical_record_number",
            "mrn",
        }
    )

    def __init__(
        self,
        project_id: Optional[str] = None,
        enable_cloud_dlp: bool = False,
        dlp_client: Optional[dlp_v2.DlpServiceClient] = None,
    ) -> None:
        self.project_id = project_id or ""
        self.enable_cloud_dlp = enable_cloud_dlp
        self._dlp_client = dlp_client

    def _get_dlp_client(self) -> dlp_v2.DlpServiceClient:
        if self._dlp_client is None:
            self._dlp_client = dlp_v2.DlpServiceClient()
        return self._dlp_client

    def _scrub_with_cloud_dlp(self, text: str) -> str:
        """Invokes Google Cloud Sensitive Data Protection API when enabled."""
        if not (self.enable_cloud_dlp and self.project_id and text.strip()):
            return text

        parent = f"projects/{self.project_id}/locations/global"
        inspect_config = {
            "info_types": [
                {"name": "EMAIL_ADDRESS"},
                {"name": "PHONE_NUMBER"},
                {"name": "US_SOCIAL_SECURITY_NUMBER"},
                {"name": "PERSON_NAME"},
                {"name": "STREET_ADDRESS"},
                {"name": "MEDICAL_RECORD_NUMBER"},
            ]
        }
        deidentify_config = {
            "info_type_transformations": {
                "transformations": [
                    {
                        "primitive_transformation": {
                            "replace_with_info_type_config": {}
                        }
                    }
                ]
            }
        }
        try:
            response = self._get_dlp_client().deidentify_content(
                request={
                    "parent": parent,
                    "inspect_config": inspect_config,
                    "deidentify_config": deidentify_config,
                    "item": {"value": text},
                }
            )
            return response.item.value
        except Exception:
            # Deterministic regex layer remains enforced even if DLP API is unreachable
            return text

    def redact_text(self, text: str) -> str:
        """Scrubs sensitive PII tokens from raw text."""
        if not text:
            return text

        scrubbed = text
        for replacement, pattern in self._PATTERNS:
            scrubbed = pattern.sub(replacement, scrubbed)

        return self._scrub_with_cloud_dlp(scrubbed)

    def redact_payload(self, payload: Any) -> Any:
        """Recursively scrubs PII across arbitrary JSON-like structures."""
        if isinstance(payload, str):
            return self.redact_text(payload)
        if isinstance(payload, dict):
            cleaned: dict[str, Any] = {}
            for key, value in payload.items():
                normalized_key = str(key).lower().strip()
                if normalized_key in self._SENSITIVE_FIELD_KEYS and value is not None:
                    cleaned[key] = f"[REDACTED_{normalized_key.upper()}]"
                else:
                    cleaned[key] = self.redact_payload(value)
            return cleaned
        if isinstance(payload, list):
            return [self.redact_payload(item) for item in payload]
        if isinstance(payload, tuple):
            return tuple(self.redact_payload(item) for item in payload)
        return payload


_DEFAULT_REDACTOR: Optional[PIIRedactor] = None


def get_pii_redactor() -> PIIRedactor:
    """Returns the singleton PII redactor configured from environment settings."""
    global _DEFAULT_REDACTOR
    if _DEFAULT_REDACTOR is None:
        settings = MediBridgeSettings.from_env()
        _DEFAULT_REDACTOR = PIIRedactor(
            project_id=settings.project_id,
            enable_cloud_dlp=settings.enable_cloud_dlp,
        )
    return _DEFAULT_REDACTOR
