"""L1 测试公共夹具：共享 PostgreSQL 测试 schema + Redis 测试库隔离。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
import redis

TEST_DB_URL = os.environ.get(
    "AICODING_TEST_POSTGRES_URL", "postgresql://aicoding:aicoding@127.0.0.1:55432/aicoding"
)
TEST_SCHEMA = "l1_test"
TEST_REDIS_URL = os.environ.get("AICODING_TEST_REDIS_URL", "redis://:aicoding-redis@127.0.0.1:6379/15")
MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"


def ensure_test_schema() -> None:
    import psycopg

    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{TEST_SCHEMA}"')
            cur.execute(
                f'DROP TABLE IF EXISTS "{TEST_SCHEMA}".usage, '
                f'"{TEST_SCHEMA}".api_keys, "{TEST_SCHEMA}".backends, '
                f'"{TEST_SCHEMA}".backend_models, "{TEST_SCHEMA}".backend_headers CASCADE'
            )
            for migration in sorted(MIGRATIONS_DIR.glob("V*__*.sql")):
                sql = migration.read_text(encoding="utf-8").replace("l1.", f"{TEST_SCHEMA}.")
                cur.execute(sql)


@pytest.fixture(scope="session", autouse=True)
def _schema_ready() -> None:
    ensure_test_schema()
    yield
    import psycopg

    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{TEST_SCHEMA}" CASCADE')


@pytest.fixture(autouse=True)
def _clean_state(_schema_ready) -> None:
    import psycopg

    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        conn.execute(
            f'TRUNCATE TABLE "{TEST_SCHEMA}".usage, "{TEST_SCHEMA}".api_keys, '
            f'"{TEST_SCHEMA}".backends, "{TEST_SCHEMA}".backend_models, '
            f'"{TEST_SCHEMA}".backend_headers RESTART IDENTITY CASCADE'
        )
    client = redis.Redis.from_url(TEST_REDIS_URL)
    client.flushdb()
    client.close()
    yield
    from gateway.store.postgres import Store

    for store in list(Store._instances):
        store.close()
    client = redis.Redis.from_url(TEST_REDIS_URL)
    client.flushdb()
    client.close()


@pytest.fixture()
def store():
    from gateway.store.postgres import Store

    store = Store(TEST_DB_URL, schema=TEST_SCHEMA)
    store.verify_schema()
    try:
        yield store
    finally:
        store.close()
