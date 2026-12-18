"""
Carga la migración de Hechos en Supabase.

  1. Upsert de eventos (origen, origen_id).
  2. Subida idempotente de imágenes al bucket hechos-medios.
  3. Registro de evento_medios.

Uso:
  python migration/load_supabase.py                # todo
  python migration/load_supabase.py --skip-upload   # solo eventos
  python migration/load_supabase.py --verify-only
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import psycopg
import requests
from dotenv import load_dotenv
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parents[1]
STAGING = ROOT / "data" / "staging"
load_dotenv(ROOT / ".env")

DB = dict(
    host=os.environ["SUPABASE_DB_HOST"],
    port=int(os.environ.get("SUPABASE_DB_PORT", "5432")),
    user=os.environ["SUPABASE_DB_USER"],
    password=os.environ["SUPABASE_DB_PASSWORD"],
    dbname="postgres",
    sslmode="require",
    connect_timeout=30,
)
BASE = os.environ["SUPABASE_URL"].rstrip("/")
BUCKET = os.environ.get("SUPABASE_STORAGE_BUCKET", "hechos-medios")
SECRET = os.environ["SUPABASE_SECRET_KEY"]
HEADERS = {"apikey": SECRET, "User-Agent": "curl/8.7.1"}

EVENT_SQL = """
insert into public.eventos (
  origen, origen_id, titulo, tipo_suceso, subtipo, gravedad, detalle,
  fecha_evento, fecha_precision, direccion_texto, departamento, municipio,
  barrio, pais, lat, lon, geo_valida, geocode_status, geocode_fuente,
  geocode_precision, geocode_score, geocode_raw, victimas, muertes, heridos,
  victimas_nombres, victimarios_nombres, fuente_url, datos
) values (
  %(origen)s, %(origen_id)s, %(titulo)s, %(tipo_suceso)s, %(subtipo)s,
  %(gravedad)s, %(detalle)s, %(fecha_evento)s, %(fecha_precision)s,
  %(direccion_texto)s, %(departamento)s, %(municipio)s, %(barrio)s, %(pais)s,
  %(lat)s, %(lon)s, %(geo_valida)s, %(geocode_status)s, %(geocode_fuente)s,
  %(geocode_precision)s, %(geocode_score)s, %(geocode_raw)s, %(victimas)s,
  %(muertes)s, %(heridos)s, %(victimas_nombres)s, %(victimarios_nombres)s,
  %(fuente_url)s, %(datos)s
)
on conflict (origen, origen_id) do update set
  titulo = excluded.titulo,
  tipo_suceso = excluded.tipo_suceso,
  subtipo = excluded.subtipo,
  gravedad = excluded.gravedad,
  detalle = excluded.detalle,
  fecha_evento = excluded.fecha_evento,
  fecha_precision = excluded.fecha_precision,
  direccion_texto = excluded.direccion_texto,
  departamento = excluded.departamento,
  municipio = excluded.municipio,
  barrio = excluded.barrio,
  pais = excluded.pais,
  lat = excluded.lat,
  lon = excluded.lon,
  geo_valida = excluded.geo_valida,
  geocode_status = excluded.geocode_status,
  geocode_fuente = excluded.geocode_fuente,
  geocode_precision = excluded.geocode_precision,
  geocode_score = excluded.geocode_score,
  geocode_raw = excluded.geocode_raw,
  victimas = excluded.victimas,
  muertes = excluded.muertes,
  heridos = excluded.heridos,
  victimas_nombres = excluded.victimas_nombres,
  victimarios_nombres = excluded.victimarios_nombres,
  fuente_url = excluded.fuente_url,
  datos = excluded.datos,
  updated_at = now()
"""

MEDIA_SQL = """
insert into public.evento_medios
  (evento_id, origen_id, orden, storage_path, tipo, mime, bytes, hash, descripcion, creditos)
values
  (%(evento_id)s, %(origen_id)s, %(orden)s, %(storage_path)s, 'imagen',
   %(mime)s, %(bytes)s, %(hash)s, %(descripcion)s, 'Survey123 / GeoDerecho')
on conflict (evento_id, origen_id) do update set
  orden = excluded.orden,
  storage_path = excluded.storage_path,
  mime = excluded.mime,
  bytes = excluded.bytes,
  hash = excluded.hash,
  descripcion = excluded.descripcion
"""


def leer_ndjson(path: Path):
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def cargar_eventos(conn, eventos):
    print(f"→ Upsert de {len(eventos):,} eventos…")
    with conn.cursor() as cur:
        for i, ev in enumerate(eventos, 1):
            params = dict(ev)
            params["datos"] = Jsonb(ev["datos"])
            if ev.get("fecha_evento"):
                params["fecha_evento"] = datetime.fromisoformat(ev["fecha_evento"])
            cur.execute(EVENT_SQL, params)
            if i % 500 == 0:
                print(f"  {i:,} eventos")
                conn.commit()
        conn.commit()
    with conn.cursor() as cur:
        cur.execute("select id, origen_id from public.eventos where origen = 'survey123'")
        mapa = {r[1]: r[0] for r in cur.fetchall()}
    print(f"✓ Eventos en BD: {len(mapa):,}")
    return mapa


def ruta_storage(item, evento_id):
    ext = Path(item["att_name"] or "").suffix.lower() or ".jpg"
    return f"eventos/{evento_id}/{item['attachment_id']}{ext}"


def subir_una(item, evento_id):
    path = ruta_storage(item, evento_id)
    url = f"{BASE}/storage/v1/object/{BUCKET}/{path}"
    local = STAGING / item["rel_path"]
    data = local.read_bytes()
    ultimo = None
    for intento in range(3):
        try:
            r = requests.post(
                url,
                headers={**HEADERS, "x-upsert": "true", "Content-Type": item["mime"] or "application/octet-stream"},
                data=data,
                timeout=120,
            )
            if r.status_code in (200, 201):
                return item, evento_id, path, None
            ultimo = f"HTTP {r.status_code}: {r.text[:200]}"
        except Exception as e:
            ultimo = f"{type(e).__name__}: {e}"
        time.sleep(1.5 * (intento + 1))
    return item, evento_id, None, ultimo


def cargar_medios(conn, mapa, workers=8):
    manifest = list(leer_ndjson(STAGING / "attachments.ndjson"))
    with conn.cursor() as cur:
        cur.execute("select evento_id, origen_id from public.evento_medios")
        existentes = {(r[0], r[1]) for r in cur.fetchall()}
        cur.execute("select name from storage.objects where bucket_id = %s", (BUCKET,))
        en_storage = {r[0] for r in cur.fetchall()}
    conn.commit()  # libera el lock antes de la subida (puede durar muchos minutos)
    print(f"→ Adjuntos: {len(manifest):,} · ya registrados: {len(existentes):,} · "
          f"ya en Storage: {len(en_storage):,}")

    pendientes, ya = [], []
    for item in manifest:
        eid = mapa.get(item["evento_origen_id"])
        if eid is None:
            continue
        if (eid, item["attachment_id"]) in existentes:
            continue
        path = ruta_storage(item, eid)
        if path in en_storage:
            ya.append({**item, "evento_id": eid, "storage_path": path})
        else:
            pendientes.append((item, eid))

    print(f"  ya subidos (solo registrar): {len(ya):,} · a subir: {len(pendientes):,}")
    ok, fallos = list(ya), []
    inicio = time.time()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futuros = [pool.submit(subir_una, item, eid) for item, eid in pendientes]
        for n, fut in enumerate(as_completed(futuros), 1):
            item, eid, path, err = fut.result()
            if err:
                fallos.append({**item, "error": err})
            else:
                ok.append({**item, "evento_id": eid, "storage_path": path})
            if n % 250 == 0 or n == len(futuros):
                vel = n / max(time.time() - inicio, 1)
                print(f"  {n:,}/{len(futuros):,}  {vel:.1f} arch/s")

    if fallos:
        (STAGING / "upload_failures.ndjson").write_text(
            "\n".join(json.dumps(f, ensure_ascii=False) for f in fallos), encoding="utf-8")
        print(f"⚠ Fallaron {len(fallos):,} subidas → data/staging/upload_failures.ndjson")
    if not ok:
        return 0

    print(f"→ Registrando {len(ok):,} medios…")
    params = [{
        "evento_id": m["evento_id"],
        "origen_id": m["attachment_id"],
        "orden": m["orden"],
        "storage_path": m["storage_path"],
        "mime": m["mime"],
        "bytes": m["bytes"],
        "hash": m["hash"],
        "descripcion": m["att_name"],
    } for m in ok]
    with conn.cursor() as cur:
        for i in range(0, len(params), 500):
            cur.executemany(MEDIA_SQL, params[i:i + 500])
            conn.commit()
            print(f"  {min(i + 500, len(params)):,} medios")
    print(f"✓ Medios registrados: {len(ok):,}")
    return len(ok)


def verificar(conn):
    print("\n=== VERIFICACIÓN ===")
    with conn.cursor() as cur:
        cur.execute("""
            select count(*) as eventos,
                   count(geom) as con_geometria,
                   count(*) filter (where geo_valida is false) as geo_invalida,
                   count(*) filter (where muertes is not null) as con_muertes,
                   coalesce(sum(muertes),0) as muertes,
                   count(*) filter (where geocode_status='revisado') as revisados
            from public.eventos
        """)
        print("eventos:", cur.fetchone())
        cur.execute("""
            select count(*) as medios, count(distinct evento_id) as eventos_con_medio,
                   coalesce(sum(bytes),0) as bytes
            from public.evento_medios
        """)
        print("medios:", cur.fetchone())
        cur.execute("select count(*) from storage.objects where bucket_id = %s", (BUCKET,))
        print("objetos en storage:", cur.fetchone()[0])
        cur.execute("""
            select tipo_suceso, count(*) from public.eventos
            group by 1 order by 2 desc
        """)
        print("tipos:", cur.fetchall())
        cur.execute("""
            select count(*) from public.eventos e
            where not exists (select 1 from public.evento_medios m where m.evento_id = e.id)
        """)
        print("eventos sin foto:", cur.fetchone()[0])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-events", action="store_true")
    ap.add_argument("--skip-upload", action="store_true")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    with psycopg.connect(**DB) as conn:
        if args.verify_only:
            verificar(conn)
            return 0

        eventos = list(leer_ndjson(STAGING / "eventos.ndjson"))
        mapa = {}
        if not args.skip_events:
            mapa = cargar_eventos(conn, eventos)
        else:
            with conn.cursor() as cur:
                cur.execute("select id, origen_id from public.eventos where origen='survey123'")
                mapa = {r[1]: r[0] for r in cur.fetchall()}

        if not args.skip_upload:
            cargar_medios(conn, mapa, workers=args.workers)

        verificar(conn)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
