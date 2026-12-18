from __future__ import annotations

import os
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from portal.config import DB_CONNINFO

pool: ConnectionPool | None = None


def abrir_pool(min_size: int = 1, max_size: int = 8) -> ConnectionPool:
    global pool
    if os.environ.get("VERCEL"):
        min_size, max_size = 0, 2
    pool = ConnectionPool(
        DB_CONNINFO, min_size=min_size, max_size=max_size, open=False,
        kwargs={"row_factory": dict_row},
    )
    # Local: abre de inmediato. Vercel: lazy, conecta en la primera consulta.
    if not os.environ.get("VERCEL"):
        pool.open(wait=True)
    else:
        pool.open(wait=False)
    return pool


def cerrar_pool() -> None:
    global pool
    if pool is not None:
        try:
            pool.close()
        except Exception:
            pass
        pool = None


def _pool() -> ConnectionPool:
    global pool
    if pool is None:
        abrir_pool()
    assert pool is not None
    return pool


def query(sql: str, params: tuple | dict = ()) -> list[dict[str, Any]]:
    with _pool().connection() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def execute(sql: str, params: tuple | dict = ()) -> int:
    with _pool().connection() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.rowcount
