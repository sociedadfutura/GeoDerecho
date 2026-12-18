"""Conexión a Postgres para el pipeline (una conexión por corrida)."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row

from portal.config import DB_CONNINFO


@contextmanager
def conexion() -> Iterator[Connection]:
    with psycopg.connect(DB_CONNINFO, row_factory=dict_row) as conn:
        yield conn
