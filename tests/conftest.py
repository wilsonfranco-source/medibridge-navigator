"""Pytest fixtures isolating persistent SQLite state and telemetry per test."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_medibridge_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensures tests use an isolated temporary SQLite store and zero cloud mutations."""
    db_file = tmp_path / "test_medibridge_memory.sqlite3"
    monkeypatch.setenv("MEDIBRIDGE_LOCAL_DB_PATH", str(db_file))
    monkeypatch.setenv("MEDIBRIDGE_ENABLE_CLOUD_PERSISTENCE", "false")
    monkeypatch.setenv("MEDIBRIDGE_ENABLE_CLOUD_TRACE", "false")
    monkeypatch.setenv("MEDIBRIDGE_ENABLE_CLOUD_DLP", "false")
    monkeypatch.setenv(
        "MEDIBRIDGE_WEBHOOK_SIGNING_SECRET", "test-only-ephemeral-signing-key"
    )
    os.environ.pop("GOOGLE_API_KEY", None)
