"""Verifica la conexión con Supabase y el estado del esquema de Hechos."""
import os
import sys

import requests
from dotenv import load_dotenv

load_dotenv()

REST = os.environ.get("SUPABASE_REST_URL", "").rstrip("/")
KEY = os.environ.get("SUPABASE_SECRET_KEY", "")
UA = "curl/8.7.1"  # evita el bloqueo de claves secretas en contextos "navegador"

if not REST or not KEY or "REEMPLAZAR" in KEY:
    sys.exit("Falta SUPABASE_REST_URL o SUPABASE_SECRET_KEY en .env")

H = {"apikey": KEY, "User-Agent": UA}


def main() -> int:
    print(f"Proyecto: {REST}")
    try:
        r = requests.get(REST + "/", headers=H, timeout=30)
    except Exception as e:
        print(f"✗ No se pudo conectar: {e}")
        return 1
    if r.status_code != 200:
        print(f"✗ REST respondió {r.status_code}: {r.text[:200]}")
        return 1

    spec = r.json()
    defs = spec.get("definitions") or spec.get("components", {}).get("schemas") or {}
    tablas = set(defs.keys())
    print(f"✓ REST accesible ({len(tablas)} tablas/vistas existentes)")

    nuevas = ["fuentes", "articulos", "eventos", "evento_medios",
              "geocode_cache", "scrape_runs", "qa_reviews", "eventos_mapa"]
    faltan = [t for t in nuevas if t not in tablas]
    if faltan:
        print("⚠ Esquema de Hechos NO aplicado. Falta: " + ", ".join(faltan))
        print("  → Ejecuta supabase/migrations/001_hechos_schema.sql en el SQL Editor.")
    else:
        print("✓ Esquema de Hechos presente")
        for t in ["eventos", "evento_medios", "fuentes"]:
            rr = requests.get(f"{REST}/{t}", headers={**H, "Prefer": "count=exact", "Range": "0-0"}, timeout=30)
            print(f"  {t}: {rr.headers.get('content-range', rr.status_code)}")

    try:
        rs = requests.get(REST.replace("/rest/v1", "/storage/v1/bucket"), headers=H, timeout=30)
        buckets = [b.get("name") or b.get("id") for b in rs.json()] if rs.ok else rs.status_code
        print(f"Buckets: {buckets if buckets else '(vacío)'}")
    except Exception as e:
        print(f"Storage: no verificado ({e})")

    return 0 if not faltan else 2


if __name__ == "__main__":
    raise SystemExit(main())
