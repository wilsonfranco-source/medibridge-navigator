"""Asynchronous Memory Consolidation Pipeline.

Executes expensive post-turn memory summarization, PII scrubbing, embedding
calculation, and database persistence as non-blocking `asyncio` background tasks
so conversational UI responses never stall on storage I/O.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Optional

from medibridge_agent.memory.persistent_store import (
    PersistentCareMemoryStore,
    get_persistent_memory_store,
)
from medibridge_agent.observability.structured_logger import (
    StructuredAuditLogger,
    get_audit_logger,
)


class AsyncMemoryConsolidator:
    """Schedules and executes non-blocking background memory consolidation tasks."""

    def __init__(
        self,
        store: Optional[PersistentCareMemoryStore] = None,
        audit_logger: Optional[StructuredAuditLogger] = None,
    ) -> None:
        self.store = store or get_persistent_memory_store()
        self.audit_logger = audit_logger or get_audit_logger()
        self._pending_tasks: set[asyncio.Task[dict[str, Any]]] = set()

    async def _consolidate_worker(
        self,
        *,
        user_id: str,
        session_id: str,
        raw_turn_notes: str,
        session_state_snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """Background coroutine offloading disk/Firestore writes via thread pool."""
        memory_id = f"MEM-{uuid.uuid4().hex[:10].upper()}"

        # Offload synchronous SQLite / Firestore + DLP operations off the event loop
        persisted_state = await asyncio.to_thread(
            self.store.upsert_session_state,
            session_id=session_id,
            user_id=user_id,
            state=session_state_snapshot,
        )
        stored_memory = await asyncio.to_thread(
            self.store.store_semantic_memory,
            memory_id=memory_id,
            user_id=user_id,
            session_id=session_id,
            summary_text=raw_turn_notes,
            metadata={"state_keys": sorted(persisted_state.keys())},
        )
        self.audit_logger.emit(
            event_type="ASYNC_MEMORY_CONSOLIDATED",
            event_phase="BACKGROUND_MEMORY",
            agent_name="async_memory_consolidator",
            message=f"Consolidated memory '{memory_id}' asynchronously for session '{session_id}'.",
            metadata={"memory_id": memory_id, "session_id": session_id},
        )
        return stored_memory

    def schedule_consolidation(
        self,
        *,
        user_id: str,
        session_id: str,
        raw_turn_notes: str,
        session_state_snapshot: dict[str, Any],
    ) -> Optional[asyncio.Task[dict[str, Any]]]:
        """Fires-and-forgets background consolidation without blocking UI latency."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None

        task = loop.create_task(
            self._consolidate_worker(
                user_id=user_id,
                session_id=session_id,
                raw_turn_notes=raw_turn_notes,
                session_state_snapshot=dict(session_state_snapshot),
            ),
            name=f"medibridge-mem-{session_id}",
        )
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)
        return task

    async def flush_pending(self) -> list[dict[str, Any]]:
        """Awaits all currently scheduled background memory tasks (useful in tests/shutdown)."""
        if not self._pending_tasks:
            return []
        tasks_snapshot = list(self._pending_tasks)
        results = await asyncio.gather(*tasks_snapshot, return_exceptions=False)
        return list(results)


_DEFAULT_CONSOLIDATOR: Optional[AsyncMemoryConsolidator] = None


def get_memory_consolidator() -> AsyncMemoryConsolidator:
    """Returns the singleton async memory consolidator."""
    global _DEFAULT_CONSOLIDATOR
    if _DEFAULT_CONSOLIDATOR is None:
        _DEFAULT_CONSOLIDATOR = AsyncMemoryConsolidator()
    return _DEFAULT_CONSOLIDATOR
