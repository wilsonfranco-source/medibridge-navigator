"""Persistent Session State & Semantic Vector Store for MediBridge.

Connects to Google Cloud Firestore in cloud deployments and provides a durable
SQLite + cosine-vector local database for offline CI/testing, ensuring patient
navigation state persists across turns with mandatory PII scrubbing.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

from google.cloud import firestore

from medibridge_agent.config import MediBridgeSettings
from medibridge_agent.observability.pii_redactor import PIIRedactor, get_pii_redactor


def _compute_lightweight_embedding(text: str, dims: int = 32) -> list[float]:
    """Computes a normalized bag-of-tokens hashed vector for fast semantic recall."""
    vec = [0.0] * dims
    tokens = [tok.strip(".,:;!?()[]{}\"'").lower() for tok in text.split()]
    for token in tokens:
        if not token:
            continue
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        bucket = digest[0] % dims
        sign = 1.0 if (digest[1] % 2 == 0) else -1.0
        vec[bucket] += sign

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [round(v / norm, 6) for v in vec]
    return vec


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    return sum(a * b for a, b in zip(vec_a, vec_b))


class PersistentCareMemoryStore:
    """Durable session and semantic vector memory backed by Firestore / SQLite."""

    def __init__(
        self,
        settings: Optional[MediBridgeSettings] = None,
        redactor: Optional[PIIRedactor] = None,
        db_path_override: Optional[str] = None,
    ) -> None:
        self.settings = settings or MediBridgeSettings.from_env()
        self.redactor = redactor or get_pii_redactor()
        self.db_path = Path(db_path_override or self.settings.local_db_path)
        self._firestore_client: Optional[firestore.Client] = None
        self._sqlite_initialized = False

    def _ensure_local_sqlite(self) -> None:
        if self._sqlite_initialized and self.db_path.exists():
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS session_state (
                    session_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS semantic_memories (
                    memory_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    summary_text TEXT NOT NULL,
                    embedding_json TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            conn.commit()
        self._sqlite_initialized = True

    def _get_firestore_client(self) -> firestore.Client:
        if self._firestore_client is None:
            self._firestore_client = firestore.Client(project=self.settings.project_id)
        return self._firestore_client

    def upsert_session_state(
        self,
        *,
        session_id: str,
        user_id: str,
        state: dict[str, Any],
    ) -> dict[str, Any]:
        """Persists PII-redacted session state across conversational turns."""
        safe_state = self.redactor.redact_payload(state)
        now_ts = time.time()
        self._ensure_local_sqlite()

        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO session_state (session_id, user_id, state_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (session_id, user_id, json.dumps(safe_state), now_ts),
            )
            conn.commit()

        if self.settings.enable_cloud_persistence:  # pragma: no cover - GCP runtime
            doc_ref = (
                self._get_firestore_client()
                .collection(self.settings.firestore_collection)
                .document(session_id)
            )
            doc_ref.set(
                {
                    "user_id": user_id,
                    "state": safe_state,
                    "updated_at": now_ts,
                },
                merge=True,
            )

        return safe_state

    def get_session_state(self, session_id: str) -> Optional[dict[str, Any]]:
        """Retrieves persisted session state from Firestore or local SQLite."""
        if self.settings.enable_cloud_persistence:  # pragma: no cover - GCP runtime
            snap = (
                self._get_firestore_client()
                .collection(self.settings.firestore_collection)
                .document(session_id)
                .get()
            )
            if snap.exists:
                payload = snap.to_dict() or {}
                return payload.get("state")

        self._ensure_local_sqlite()
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT state_json FROM session_state WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if row:
                return json.loads(row[0])
        return None

    def store_semantic_memory(
        self,
        *,
        memory_id: str,
        user_id: str,
        session_id: str,
        summary_text: str,
        metadata: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Stores a redacted semantic care summary with vector embedding."""
        safe_summary = self.redactor.redact_text(summary_text)
        safe_meta = self.redactor.redact_payload(metadata or {})
        embedding = _compute_lightweight_embedding(safe_summary)
        now_ts = time.time()
        self._ensure_local_sqlite()

        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO semantic_memories
                (memory_id, user_id, session_id, summary_text, embedding_json, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    memory_id,
                    user_id,
                    session_id,
                    safe_summary,
                    json.dumps(embedding),
                    json.dumps(safe_meta),
                    now_ts,
                ),
            )
            conn.commit()

        if self.settings.enable_cloud_persistence:  # pragma: no cover - GCP runtime
            (
                self._get_firestore_client()
                .collection(f"{self.settings.firestore_collection}_memories")
                .document(memory_id)
                .set(
                    {
                        "user_id": user_id,
                        "session_id": session_id,
                        "summary_text": safe_summary,
                        "embedding": embedding,
                        "metadata": safe_meta,
                        "created_at": now_ts,
                    }
                )
            )

        return {
            "memory_id": memory_id,
            "summary_text": safe_summary,
            "metadata": safe_meta,
        }

    def search_semantic_memories(
        self,
        *,
        user_id: str,
        query: str,
        top_k: int = 3,
    ) -> list[dict[str, Any]]:
        """Retrieves the most relevant persisted case memories via vector similarity."""
        query_vec = _compute_lightweight_embedding(query)
        scored: list[tuple[float, dict[str, Any]]] = []
        self._ensure_local_sqlite()

        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT memory_id, session_id, summary_text, embedding_json, metadata_json
                FROM semantic_memories
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchall()

        for memory_id, session_id, summary_text, emb_json, meta_json in rows:
            emb = json.loads(emb_json)
            score = _cosine_similarity(query_vec, emb)
            scored.append(
                (
                    score,
                    {
                        "memory_id": memory_id,
                        "session_id": session_id,
                        "summary_text": summary_text,
                        "similarity_score": round(score, 4),
                        "metadata": json.loads(meta_json),
                    },
                )
            )

        scored.sort(key=lambda item: item[0], reverse=True)
        return [record for _, record in scored[: max(1, top_k)]]


_DEFAULT_STORE: Optional[PersistentCareMemoryStore] = None


def get_persistent_memory_store() -> PersistentCareMemoryStore:
    """Returns the shared persistent care memory store."""
    global _DEFAULT_STORE
    if _DEFAULT_STORE is None:
        _DEFAULT_STORE = PersistentCareMemoryStore()
    return _DEFAULT_STORE
