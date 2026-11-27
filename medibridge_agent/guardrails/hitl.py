"""Human-in-the-Loop (HITL) Confirmation Gate for High-Stakes Actions.

Enforces explicit human coordinator/social-worker approval before executing
high-impact state mutations (priority clinical referrals or grant vouchers),
integrating both Google ADK's native `ToolContext.request_confirmation` hook
and cryptographic HMAC-SHA256 approval tokens backed by Secret Manager.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from typing import Any, Optional

from google.adk.tools.tool_context import ToolContext

from medibridge_agent.config import MediBridgeSettings
from medibridge_agent.schemas import HitlPendingOutput


class HumanApprovalGate:
    """Manages pending human confirmation stops and verifies signed approvals."""

    def __init__(self, settings: Optional[MediBridgeSettings] = None) -> None:
        self.settings = settings or MediBridgeSettings.from_env()
        self._pending_requests: dict[str, dict[str, Any]] = {}

    def _signing_key(self) -> bytes:
        return self.settings.resolve_hitl_signing_secret().encode("utf-8")

    def _compute_signature(self, approval_request_id: str, action_name: str) -> str:
        msg = f"{approval_request_id}:{action_name}".encode("utf-8")
        return hmac.new(self._signing_key(), msg, hashlib.sha256).hexdigest()[:24]

    def issue_approval_token(
        self, approval_request_id: str, reviewer_id: str = "clinical_coordinator"
    ) -> str:
        """Called by an authorized human reviewer UI/CLI to approve a paused action."""
        record = self._pending_requests.get(approval_request_id)
        if not record:
            raise KeyError(
                f"Unknown or expired approval_request_id '{approval_request_id}'."
            )
        sig = self._compute_signature(approval_request_id, record["action_name"])
        record["approved_by"] = reviewer_id
        return f"HITL-{approval_request_id}-{sig}"

    def verify_or_halt(
        self,
        *,
        action_name: str,
        summary_for_reviewer: str,
        payload: dict[str, Any],
        human_approval_token: Optional[str] = None,
        tool_context: Optional[ToolContext] = None,
    ) -> Optional[HitlPendingOutput]:
        """Halts execution unless explicit human confirmation has been granted.

        Args:
            action_name: Name of the high-stakes tool being gated.
            summary_for_reviewer: Clear explanation presented to the human reviewer.
            payload: Redacted action parameters subject to review.
            human_approval_token: Optional signed token from `issue_approval_token`.
            tool_context: Optional Google ADK `ToolContext` for native confirmation.

        Returns:
            `None` if human approval is verified (execution may proceed), or a
            `HitlPendingOutput` pausing the action for human confirmation.
        """
        # 1. Check ADK native `ToolContext.tool_confirmation` if resumed via ADK UI
        if tool_context is not None:
            confirmation = getattr(tool_context, "tool_confirmation", None)
            if confirmation is not None and getattr(confirmation, "confirmed", False):
                return None

        # 2. Check signed HMAC approval token
        if human_approval_token and human_approval_token.startswith("HITL-"):
            parts = human_approval_token.split("-")
            if len(parts) >= 4:
                req_id = f"{parts[1]}-{parts[2]}"
                provided_sig = parts[3]
                expected_sig = self._compute_signature(req_id, action_name)
                if hmac.compare_digest(provided_sig, expected_sig):
                    return None

        # 3. Halt execution and emit explicit HITL confirmation request
        approval_request_id = f"REQ-{uuid.uuid4().hex[:8].upper()}"
        self._pending_requests[approval_request_id] = {
            "action_name": action_name,
            "summary_for_reviewer": summary_for_reviewer,
            "payload": payload,
        }

        if tool_context is not None:
            try:
                tool_context.request_confirmation(
                    hint=summary_for_reviewer,
                    payload={
                        "approval_request_id": approval_request_id,
                        "action_name": action_name,
                        **payload,
                    },
                )
            except Exception:
                # Graceful fallback when invoked outside a live Runner confirmation loop
                pass

        return HitlPendingOutput(
            approval_request_id=approval_request_id,
            action_name=action_name,
            summary_for_reviewer=summary_for_reviewer,
            resume_instructions=(
                f"Execution paused for Human-in-the-Loop review. Present "
                f"approval_request_id='{approval_request_id}' to the clinical "
                f"coordinator and re-invoke '{action_name}' only after receiving a "
                f"verified human_approval_token or ADK confirmation."
            ),
        )


_DEFAULT_HITL_GATE: Optional[HumanApprovalGate] = None


def get_human_approval_gate() -> HumanApprovalGate:
    """Returns the shared Human-in-the-Loop approval gate."""
    global _DEFAULT_HITL_GATE
    if _DEFAULT_HITL_GATE is None:
        _DEFAULT_HITL_GATE = HumanApprovalGate()
    return _DEFAULT_HITL_GATE
