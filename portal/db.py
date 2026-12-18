"""Acceso a Postgres con un pool compartido por todo el portal."""
from __future__ import annotations

from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from portal.config import DB_CONNINFO

pool: ConnectionPool | None = None


def abrir_pool(min_size: int = 1, max_size: int = 8) -> ConnectionPool:
    global pool
    pool = ConnectionPool(
        DB_CONNINFO, min_size=min_size, max_size=max_size, open=True,
        kwargs={"row_factory": dict_row},
    )
    return pool


def cerrar_pool() -> None:
    global pool
    if pool is not None:
        pool.close()
        pool = None


def query(sql: str, params: tuple | dict = ()) -> list[dict[str, Any]]:
    assert pool is not None, "el pool no está abierto"
    with pool.connection() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def execute(sql: str, params: tuple | dict = ()) -> int:
    assert pool is not None, "el pool no está abierto"
    with pool.connection() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.rowcount
