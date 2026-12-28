"""Shared pytest fixtures for BizLens."""

from __future__ import annotations

from pathlib import Path

import pytest

from bizlens.db import get_connection, init_db


@pytest.fixture()
def temp_db_path(tmp_path: Path) -> Path:
    db_file = tmp_path / "test_bizlens.db"
    init_db(db_file)
    return db_file


@pytest.fixture()
def db_conn(temp_db_path: Path):
    conn = get_connection(temp_db_path)
    try:
        yield conn
    finally:
        conn.close()
