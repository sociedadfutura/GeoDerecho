"""Fotos de la nota: descarga, comprime, deduplica y guarda en Storage."""
from __future__ import annotations

import hashlib
import io
from typing import Any

from PIL import Image
from psycopg import Connection

from pipeline import http
from pipeline.media import extension_para, optimizar
from portal import storage
from portal.config import BUCKET

CUOTA_MB_DEFECTO = 850
MAX_IMAGENES = 20


def _dhash(im: Image.Image, tamano: int = 8) -> str:
    """Huella perceptual sencilla: mismo dibujo aunque cambie tamaño o URL."""
    gris = im.convert("L").resize((tamano + 1, tamano), Image.Resampling.LANCZOS)
    pixeles = list(gris.getdata())
    bits = 0
    for fila in range(tamano):
        for col in range(tamano):
            a = pixeles[fila * (tamano + 1) + col]
            b = pixeles[fila * (tamano + 1) + col + 1]
            bits = (bits << 1) | (1 if a > b else 0)
    return f"{bits:016x}"


def _distancia(a: str, b: str) -> int:
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except (TypeError, ValueError):
        return 99


def _mime(datos: bytes) -> str | None:
    if datos[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if datos[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        return "image/webp"
    if datos[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def _cuota_bytes(conn: Connection) -> int:
    with conn.cursor() as cur:
        cur.execute("select valor from public.ajustes where clave = 'fotos.cuota_mb'")
        fila = cur.fetchone()
    try:
        mb = int(fila["valor"]) if fila else CUOTA_MB_DEFECTO
    except (TypeError, ValueError):
        mb = CUOTA_MB_DEFECTO
    return mb * 1024 * 1024


def _uso_bucket(conn: Connection) -> int:
    with conn.cursor() as cur:
        cur.execute("""
            select coalesce(sum((metadata->>'size')::bigint), 0) as n
            from storage.objects where bucket_id = %s
        """, (BUCKET,))
        return cur.fetchone()["n"]


def guardar_varias(conn: Connection, evento_id: int, urls: list[str],
                   creditos: str | None = None, dry: bool = False) -> dict[str, Any]:
    """Guarda todas las imágenes válidas hasta la cuota del bucket."""
    resumen: dict[str, Any] = {"guardadas": 0, "ids": [], "saltadas": 0,
                              "cuota_alcanzada": False}
    if not urls:
        return resumen

    cuota = _cuota_bytes(conn)
    uso = _uso_bucket(conn)
    vistos: list[str] = []
    with conn.cursor() as cur:
        cur.execute("select coalesce(max(orden), 0) as n from public.evento_medios "
                    "where evento_id = %s", (evento_id,))
        orden = cur.fetchone()["n"]

    for i, url in enumerate(urls[:MAX_IMAGENES]):
        try:
            datos = http.binario(url, max_bytes=8_000_000)
            if not _mime(datos):
                resumen["saltadas"] += 1
                continue
            opt = optimizar(datos, max_px=1600 if i == 0 else 1200, quality=78)
            im = Image.open(io.BytesIO(opt.data))
            im.load()
            ancho, alto = im.size
        except Exception:  # noqa: BLE001 - una imagen rota no detiene la nota
            resumen["saltadas"] += 1
            continue

        # Fuera logos, banners y tiras: no son fotos del hecho.
        proporcion = ancho / max(alto, 1)
        if ancho < 280 or alto < 180 or proporcion > 4 or proporcion < 0.2:
            resumen["saltadas"] += 1
            continue

        phash = _dhash(im)
        with conn.cursor() as cur:
            cur.execute("select phash from public.evento_medios "
                        "where evento_id = %s and phash is not null", (evento_id,))
            existentes = [r["phash"] for r in cur.fetchall()]
        if any(_distancia(phash, otro) <= 6 for otro in existentes + vistos):
            resumen["saltadas"] += 1
            continue

        hash_ = hashlib.sha256(opt.data).hexdigest()
        with conn.cursor() as cur:
            cur.execute("select 1 from public.evento_medios "
                        "where evento_id = %s and hash = %s", (evento_id, hash_))
            if cur.fetchone():
                resumen["saltadas"] += 1
                continue

        if uso + len(opt.data) > cuota:
            resumen["cuota_alcanzada"] = True
            break
        if dry:
            resumen["guardadas"] += 1
            vistos.append(phash)
            continue

        path = f"eventos/{evento_id}/{hash_[:16]}{extension_para(opt.mime)}"
        try:
            storage.subir(path, opt.data, opt.mime)
        except Exception:  # noqa: BLE001
            resumen["saltadas"] += 1
            continue
        orden += 1
        with conn.cursor() as cur:
            cur.execute("""
                insert into public.evento_medios
                  (evento_id, origen_id, orden, storage_path, url_original, tipo,
                   mime, bytes, hash, phash, descripcion, creditos)
                values (%s, %s, %s, %s, %s, 'imagen', %s, %s, %s, %s,
                        'Foto de la nota', %s)
                on conflict (evento_id, origen_id) do nothing
                returning id
            """, (evento_id, f"scraping:{hash_[:16]}", orden, path, url,
                  opt.mime, len(opt.data), hash_, phash, creditos))
            fila = cur.fetchone()
        conn.commit()
        uso += len(opt.data)
        resumen["guardadas"] += 1
        vistos.append(phash)
        if fila:
            resumen["ids"].append(fila["id"])

    resumen["uso_mb"] = round(uso / 1024 / 1024, 1)
    return resumen


def guardar(conn: Connection, evento_id: int, url: str,
            creditos: str | None = None, dry: bool = False) -> dict | None:
    """Compatibilidad: guarda una sola imagen."""
    res = guardar_varias(conn, evento_id, [url], creditos, dry)
    return res if res["guardadas"] else None
