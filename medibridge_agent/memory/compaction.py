"""History Compaction & Context Bloat Management for Google ADK.

Combines ADK's native `EventsCompactionConfig` with a deterministic token-aware
sliding window and turn summarizer (`TokenWindowCompactor`) so multi-turn
patient navigation sessions stay within strict context budgets.
"""

from __future__ import annotations

from google.adk.apps.app import EventsCompactionConfig
from google.genai import types


def estimate_token_count(text: str) -> int:
    """Approximates LLM token count (~4 characters per token heuristic)."""
    if not text:
        return 0
    return max(1, len(text) // 4)


def build_adk_compaction_config(
    *,
    compaction_interval: int = 4,
    overlap_size: int = 1,
    token_threshold: int = 6000,
    event_retention_size: int = 6,
) -> EventsCompactionConfig:
    """Creates the native Google ADK `EventsCompactionConfig` for the App."""
    return EventsCompactionConfig(
        compaction_interval=compaction_interval,
        overlap_size=overlap_size,
        token_threshold=token_threshold,
        event_retention_size=event_retention_size,
    )


class TokenWindowCompactor:
    """Compacts `types.Content` history using token thresholds and summarization."""

    def __init__(
        self,
        max_context_tokens: int = 3200,
        recent_turns_to_preserve: int = 4,
        max_summary_chars: int = 900,
    ) -> None:
        self.max_context_tokens = max_context_tokens
        self.recent_turns_to_preserve = recent_turns_to_preserve
        self.max_summary_chars = max_summary_chars

    @staticmethod
    def _extract_content_text(content: types.Content) -> str:
        if not content or not content.parts:
            return ""
        chunks: list[str] = []
        for part in content.parts:
            if getattr(part, "text", None):
                chunks.append(part.text)
        return " ".join(chunks).strip()

    def total_tokens(self, contents: list[types.Content]) -> int:
        """Computes total estimated tokens across a list of GenAI Content turns."""
        return sum(
            estimate_token_count(self._extract_content_text(c)) for c in contents
        )

    def compact_contents(
        self, contents: list[types.Content]
    ) -> tuple[list[types.Content], bool]:
        """Summarizes older turns into a single compact digest when over budget.

        Args:
            contents: Ordered list of conversational `types.Content` objects.

        Returns:
            Tuple of `(compacted_contents, was_compacted)`.
        """
        if len(contents) <= self.recent_turns_to_preserve:
            return contents, False

        if self.total_tokens(contents) <= self.max_context_tokens:
            return contents, False

        split_idx = len(contents) - self.recent_turns_to_preserve
        # Never split a function_call / function_response pair across boundary
        while split_idx > 0 and any(
            getattr(p, "function_response", None) is not None
            for p in (contents[split_idx].parts or [])
        ):
            split_idx -= 1

        if split_idx <= 0:
            return contents, False

        older_turns = contents[:split_idx]
        recent_turns = contents[split_idx:]

        bullet_points: list[str] = []
        for turn in older_turns:
            role = getattr(turn, "role", "user") or "user"
            snippet = self._extract_content_text(turn)
            if snippet:
                trimmed = snippet[:160] + ("..." if len(snippet) > 160 else "")
                bullet_points.append(f"- [{role}] {trimmed}")

        joined_digest = "\n".join(bullet_points)
        if len(joined_digest) > self.max_summary_chars:
            joined_digest = joined_digest[: self.max_summary_chars] + "..."

        summary_turn = types.Content(
            role="user",
            parts=[
                types.Part.from_text(
                    text=(
                        "[COMPACTED_HISTORY_SUMMARY — Earlier navigation turns summarized "
                        "to prevent context bloat]\n"
                        f"{joined_digest}"
                    )
                )
            ],
        )
        return [summary_turn, *recent_turns], True
