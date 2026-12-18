"""
Recomprime las fotos ya migradas y genera miniaturas locales.

- Lee los originales de `data/staging/attachments` (no gasta egress).
- WebP/JPEG calidad 80, máximo 1.600 px, conservando el original si ya es menor.
- Sobrescribe el objeto en Supabase con el resultado y actualiza `evento_medios`.
- Genera miniaturas de 400 px en `data/cache/thumbs` para los listados.

Uso:
  python scripts/optimize_media.py --dry-run --limit 60
  python scripts/optimize_media.py --limit 500 --workers 8
  python scripts/optimize_media.py                  # todo lo pendiente
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import psycopg
import requests
from dotenv import load_dotenv
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipeline.media import mime_original, optimizar  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STAGING = ROOT / "data" / "staging"
THUMBS = ROOT / "data" / "cache" / "thumbs"
load_dotenv(ROOT / ".env")

DB = dict(
    host=os.environ["SUPABASE_DB_HOST"],
    port=5432,
    user=os.environ["SUPABASE_DB_USER"],
    password=os.environ["SUPABASE_DB_PASSWORD"],
    dbname="postgres",
    sslmode="require",
    connect_timeout=30,
)
BASE = os.environ["SUPABASE_URL"].rstrip("/")
BUCKET = os.environ.get("SUPABASE_STORAGE_BUCKET", "hechos-medios")
HEADERS = {"apikey": os.environ["SUPABASE_SECRET_KEY"], "User-Agent": "curl/8.7.1"}

_local = threading.local()

UPDATE_SQL = """
update public.evento_medios
set mime = %(mime)s,
    bytes = %(bytes)s,
    hash = %(hash)s,
    bytes_original = coalesce(bytes_original, %(bytes_original)s),
    mime_original = coalesce(mime_original, %(mime_original)s),
    optimizado = true,
    optimizado_at = now()
where id = %(id)s
"""


def sesion() -> requests.Session:
    if not hasattr(_local, "s"):
        _local.s = requests.Session()
    return _local.s


def manifest() -> dict[tuple[str, str], dict]:
    datos: dict[tuple[str, str], dict] = {}
    with open(STAGING / "attachments.ndjson", encoding="utf-8") as fh:
        for linea in fh:
            if not linea.strip():
                continue
            d = json.loads(linea)
            datos[(d["evento_origen_id"], d["attachment_id"])] = d
    return datos


def cargar_medios(conn, limit: int, only: int | None) -> list[dict]:
    where = ["1 = 1"]
    params: list = []
    if only:
        where.append("m.id = %s")
        params.append(only)
    else:
        where.append("m.optimizado = false")
    sql = f"""
        select m.id, m.origen_id, m.storage_path, m.mime, m.bytes,
               e.origen_id as evento_origen_id
        from public.evento_medios m
        join public.eventos e on e.id = m.evento_id
        where {' and '.join(where)}
        order by m.id
    """
    if limit:
        sql += " limit %s"
        params.append(limit)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def subir(storage_path: str, data: bytes, mime: str) -> None:
    url = f"{BASE}/storage/v1/object/{BUCKET}/{storage_path}"
    ultimo = None
    for intento in range(3):
        try:
            r = sesion().post(
                url,
                headers={**HEADERS, "x-upsert": "true", "Content-Type": mime},
                data=data,
                timeout=120,
            )
            if r.status_code in (200, 201):
                return
            ultimo = f"HTTP {r.status_code}: {r.text[:180]}"
        except Exception as exc:  # noqa: BLE001
            ultimo = f"{type(exc).__name__}: {exc}"
        time.sleep(1.2 * (intento + 1))
    raise RuntimeError(ultimo or "subida fallida")


def guardar_miniatura(media_id: int, thumb: bytes) -> None:
    destino = THUMBS / f"{media_id}_400.webp"
    if destino.exists():
        return
    THUMBS.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_suffix(".tmp")
    tmp.write_bytes(thumb)
    tmp.replace(destino)


def procesar(row: dict, man: dict, dry_run: bool) -> dict:
    clave = (row["evento_origen_id"], row["origen_id"])
    entrada = man.get(clave)
    if not entrada:
        raise RuntimeError("sin entrada en el manifiesto")
    local = STAGING / entrada["rel_path"]
    if not local.exists():
        raise RuntimeError(f"no existe {local}")

    original = local.read_bytes()
    opt = optimizar(original, max_px=1600, quality=80)

    if not dry_run:
        guardar_miniatura(row["id"], opt.thumb)

    resultado = {
        "id": row["id"],
        "storage_path": row["storage_path"],
        "original_bytes": len(original),
        "final_bytes": len(opt.data),
        "mime_original": row["mime"] or mime_original(original),
        "mime": opt.mime,
        "reemplazado": opt.reducida,
        "width": opt.width,
        "height": opt.height,
        "thumb_bytes": len(opt.thumb),
    }

    if dry_run:
        return resultado

    if opt.reducida:
        subir(row["storage_path"], opt.data, opt.mime)

    resultado["hash"] = hashlib.sha256(opt.data).hexdigest()
    return resultado


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--only", type=int, default=None)
    args = ap.parse_args()

    man = manifest()
    with psycopg.connect(**DB) as conn:
        rows = cargar_medios(conn, args.limit, args.only)
        if not rows:
            print("No hay medios pendientes de optimizar.")
            return 0

        print(f"→ Medios a procesar: {len(rows):,} · workers: {args.workers}"
              + (" · DRY-RUN" if args.dry_run else ""))
        inicio = time.time()
        ok, errores = [], []
        actualizados = 0

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futuros = {pool.submit(procesar, row, man, args.dry_run): row for row in rows}
            for n, fut in enumerate(as_completed(futuros), 1):
                try:
                    res = fut.result()
                except Exception as exc:  # noqa: BLE001
                    errores.append({"id": futuros[fut]["id"], "error": str(exc)})
                    print(f"  ⚠ {futuros[fut]['id']}: {exc}")
                    continue
                ok.append(res)

                if not args.dry_run:
                    with conn.cursor() as cur:
                        cur.execute(UPDATE_SQL, {
                            "id": res["id"],
                            "mime": res["mime"],
                            "bytes": res["final_bytes"],
                            "hash": res["hash"],
                            "bytes_original": res["original_bytes"],
                            "mime_original": res["mime_original"],
                        })
                    actualizados += 1
                    if actualizados % 50 == 0:
                        conn.commit()

                if n % 100 == 0 or n == len(futuros):
                    seg = max(time.time() - inicio, 1)
                    ahorro = sum(x["original_bytes"] - x["final_bytes"] for x in ok)
                    print(f"  {n:,}/{len(futuros):,} · {n/seg:.1f} img/s · "
                          f"ahorro {ahorro/1024/1024:.1f} MB", flush=True)

        if not args.dry_run:
            conn.commit()

    orig = sum(x["original_bytes"] for x in ok)
    final = sum(x["final_bytes"] for x in ok)
    reemplazados = sum(1 for x in ok if x["reemplazado"])
    resumen = {
        "fecha": datetime.now().isoformat(timespec="seconds"),
        "modo": "dry-run" if args.dry_run else "aplicado",
        "procesados": len(ok),
        "reemplazados": reemplazados,
        "errores": len(errores),
        "bytes_originales": orig,
        "bytes_finales": final,
        "ahorro_bytes": orig - final,
        "ahorro_pct": round((1 - final / orig) * 100, 1) if orig else 0,
    }
    salida = STAGING / ("optimizacion_dryrun.json" if args.dry_run else "optimizacion_resumen.json")
    salida.write_text(json.dumps(resumen, ensure_ascii=False, indent=2), encoding="utf-8")
    if errores:
        (STAGING / "optimizacion_errores.ndjson").write_text(
            "\n".join(json.dumps(e, ensure_ascii=False) for e in errores), encoding="utf-8")

    print("\n=== RESUMEN ===")
    for k, v in resumen.items():
        print(f"  {k}: {v:,}" if isinstance(v, int) else f"  {k}: {v}")
    if args.dry_run:
        print("\nNo se modificó nada. Repite sin --dry-run para aplicar.")
    return 1 if errores else 0


if __name__ == "__main__":
    raise SystemExit(main())
