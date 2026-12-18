"""Aplica las migraciones SQL en supabase/migrations en orden."""
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

host = os.environ["SUPABASE_DB_HOST"]
port = int(os.environ.get("SUPABASE_DB_PORT", "5432"))
user = os.environ["SUPABASE_DB_USER"]
pwd = os.environ["SUPABASE_DB_PASSWORD"]

if len(sys.argv) > 1:
    files = [ROOT / "supabase" / "migrations" / name for name in sys.argv[1:]]
else:
    files = sorted((ROOT / "supabase" / "migrations").glob("*.sql"))
if not files:
    sys.exit("No hay migraciones.")

with psycopg.connect(host=host, port=port, user=user, password=pwd,
                     dbname="postgres", sslmode="require", connect_timeout=30) as conn:
    for f in files:
        sql = f.read_text(encoding="utf-8")
        print(f"→ Aplicando {f.name} ({len(sql)} bytes)…")
        try:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(sql)
            print(f"✓ {f.name}")
        except Exception as e:
            print(f"✗ {f.name}: {type(e).__name__}: {e}")
            raise

    print("\nVerificación:")
    with conn.cursor() as cur:
        cur.execute("""
            select table_name from information_schema.tables
            where table_schema='public'
              and table_name in ('fuentes','articulos','eventos','evento_medios',
                                 'geocode_cache','scrape_runs','qa_reviews','eventos_mapa',
                                 'cuentas','sesiones','login_intentos','bitacora','ajustes',
                                 'reportes_publicos')
            order by 1
        """)
        print("  tablas:", [r[0] for r in cur.fetchall()])
        cur.execute("select count(*) from public.fuentes")
        print("  fuentes:", cur.fetchone()[0])
        cur.execute("select count(*) from public.eventos")
        print("  eventos:", cur.fetchone()[0])
