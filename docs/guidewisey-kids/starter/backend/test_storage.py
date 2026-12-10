import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from storage import fetch_published


def test_postgres_catalogue():
    dsn = os.getenv("KIDS_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Disposable PostgreSQL test database required")
    schema = "kids_test_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            isolated = make_conninfo(dsn, options=f"-c search_path={schema}")
            with psycopg.connect(isolated) as setup:
                migration = Path(__file__).parent / "migrations/001_catalogue.sql"
                setup.execute(migration.read_text())
                setup.execute(
                    """INSERT INTO episodes
                    (id,slug,category,titles,duration_seconds,published)
                    VALUES
                    ('a','golu','stories','{"en":"Golu","hi":"गोलू"}',300,true),
                    ('b','draft','stories','{"en":"Draft"}',60,false),
                    ('c','math','maths','{"en":"Math"}',60,true)"""
                )
            rows = fetch_published(isolated, "hi", None, 50, 0)
            assert [row["id"] for row in rows] == ["a", "c"]
            assert rows[0]["title"] == "गोलू"
            fallback = fetch_published(isolated, "nl", "stories", 50, 0)
            assert fallback[0]["locale"] == "en"
            assert fetch_published(isolated, "en", None, 1, 1)[0]["id"] == "c"
        finally:
            conn.execute(
                sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
            )
