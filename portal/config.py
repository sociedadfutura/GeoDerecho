"""Configuración compartida del portal: lee .env una sola vez."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

EN_VERCEL = bool(os.environ.get("VERCEL"))

BASE = os.environ["SUPABASE_URL"].rstrip("/")
BUCKET = os.environ.get("SUPABASE_STORAGE_BUCKET", "hechos-medios")
SECRET = os.environ["SUPABASE_SECRET_KEY"]
DB_CONNINFO = (
    f"host={os.environ['SUPABASE_DB_HOST']} "
    f"port={os.environ.get('SUPABASE_DB_PORT', '5432')} "
    f"user={os.environ['SUPABASE_DB_USER']} "
    f"password={os.environ['SUPABASE_DB_PASSWORD']} "
    f"dbname=postgres sslmode=require connect_timeout=20"
)
STATIC = Path(__file__).parent / "static"
DATA = Path("/tmp/geoderecho") if EN_VERCEL else (ROOT / "data")
THUMBS = DATA / "cache" / "thumbs"
try:
    THUMBS.mkdir(parents=True, exist_ok=True)
except OSError:
    pass
STORAGE_HEADERS = {"apikey": SECRET, "User-Agent": "curl/8.7.1"}

# Turnstile (captcha del formulario público): opcional.
TURNSTILE_SITE_KEY = os.environ.get("TURNSTILE_SITE_KEY", "")
TURNSTILE_SECRET_KEY = os.environ.get("TURNSTILE_SECRET_KEY", "")
