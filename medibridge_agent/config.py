"""Runtime configuration and Google Cloud Secret Manager integration.

Ensures zero hardcoded API keys or credentials in source code by resolving
sensitive configuration dynamically from Google Cloud Secret Manager, with
graceful environment-variable fallback for local offline evaluation suites.
"""

from __future__ import annotations

import functools
import os
from dataclasses import dataclass
from typing import Optional

from google.cloud import secretmanager


class SecretResolutionError(RuntimeError):
    """Raised when a required secret cannot be retrieved safely."""


class SecretManagerResolver:
    """Fetches versioned secrets from Google Cloud Secret Manager."""

    def __init__(self, project_id: Optional[str] = None) -> None:
        self.project_id = project_id or os.getenv("GOOGLE_CLOUD_PROJECT", "")
        self._client: Optional[secretmanager.SecretManagerServiceClient] = None

    def _get_client(self) -> secretmanager.SecretManagerServiceClient:
        if self._client is None:
            self._client = secretmanager.SecretManagerServiceClient()
        return self._client

    @functools.lru_cache(maxsize=32)
    def get_secret(
        self,
        secret_id: str,
        version: str = "latest",
        env_fallback_var: Optional[str] = None,
    ) -> str:
        """Resolves a secret value from Secret Manager without hardcoding keys.

        Args:
            secret_id: Name of the secret in Google Cloud Secret Manager.
            version: Secret version identifier (defaults to 'latest').
            env_fallback_var: Optional environment variable checked first when
                running in Cloud Run secret-mounted mode or local CI tests.

        Returns:
            Decoded UTF-8 secret payload string.

        Raises:
            SecretResolutionError: If neither environment injection nor Secret
                Manager can resolve the requested secret.
        """
        if env_fallback_var:
            injected_val = os.getenv(env_fallback_var)
            if injected_val:
                return injected_val.strip()

        if not self.project_id:
            raise SecretResolutionError(
                f"Cannot resolve secret '{secret_id}': GOOGLE_CLOUD_PROJECT is unset "
                f"and fallback variable '{env_fallback_var}' was not provided."
            )

        resource_name = (
            f"projects/{self.project_id}/secrets/{secret_id}/versions/{version}"
        )
        try:
            response = self._get_client().access_secret_version(
                request={"name": resource_name}
            )
            return response.payload.data.decode("utf-8").strip()
        except Exception as exc:  # pragma: no cover - defensive cloud boundary
            raise SecretResolutionError(
                f"Failed to access Secret Manager resource '{resource_name}': {exc}"
            ) from exc


@dataclass(frozen=True)
class MediBridgeSettings:
    """Immutable runtime settings for the MediBridge multi-agent system."""

    project_id: str
    location: str
    fast_model: str
    reasoning_model: str
    firestore_collection: str
    vector_datastore_id: str
    local_db_path: str
    enable_cloud_persistence: bool
    enable_cloud_trace: bool
    enable_cloud_dlp: bool
    otel_service_name: str
    webhook_secret_id: str

    @classmethod
    def from_env(cls) -> "MediBridgeSettings":
        """Loads non-sensitive settings from environment variables."""
        return cls(
            project_id=os.getenv("GOOGLE_CLOUD_PROJECT", "medibridge-synthetic-demo"),
            location=os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1"),
            fast_model=os.getenv("MEDIBRIDGE_FAST_MODEL", "gemini-2.5-flash"),
            reasoning_model=os.getenv("MEDIBRIDGE_REASONING_MODEL", "gemini-2.5-pro"),
            firestore_collection=os.getenv(
                "MEDIBRIDGE_FIRESTORE_COLLECTION", "medibridge_patient_sessions"
            ),
            vector_datastore_id=os.getenv(
                "MEDIBRIDGE_VECTOR_DATASTORE_ID", "medibridge-care-knowledge-store"
            ),
            local_db_path=os.getenv(
                "MEDIBRIDGE_LOCAL_DB_PATH", "./local_state/medibridge_memory.sqlite3"
            ),
            enable_cloud_persistence=os.getenv(
                "MEDIBRIDGE_ENABLE_CLOUD_PERSISTENCE", "false"
            ).lower()
            == "true",
            enable_cloud_trace=os.getenv(
                "MEDIBRIDGE_ENABLE_CLOUD_TRACE", "false"
            ).lower()
            == "true",
            enable_cloud_dlp=os.getenv("MEDIBRIDGE_ENABLE_CLOUD_DLP", "false").lower()
            == "true",
            otel_service_name=os.getenv(
                "MEDIBRIDGE_OTEL_SERVICE_NAME", "medibridge-community-navigator"
            ),
            webhook_secret_id=os.getenv(
                "MEDIBRIDGE_WEBHOOK_SECRET_ID", "medibridge-hitl-webhook-signing-key"
            ),
        )

    def resolve_hitl_signing_secret(
        self, resolver: Optional[SecretManagerResolver] = None
    ) -> str:
        """Retrieves the HITL signing secret via Secret Manager or ephemeral test token."""
        secret_resolver = resolver or SecretManagerResolver(project_id=self.project_id)
        try:
            return secret_resolver.get_secret(
                secret_id=self.webhook_secret_id,
                env_fallback_var="MEDIBRIDGE_WEBHOOK_SIGNING_SECRET",
            )
        except SecretResolutionError:
            if not self.enable_cloud_persistence:
                return "ephemeral-local-dev-hitl-verification-secret"
            raise
