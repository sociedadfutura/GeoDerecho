"""
Utilidades de imagen compartidas por la migración y el futuro scraper.

Regla de la Fase 3: una noticia guarda **una sola foto**; esta utilidad la
comprime a WebP/JPEG calidad 80, máximo 1.600 px, y genera la miniatura de
400 px para los listados.
"""
from __future__ import annotations

import io
from dataclasses import dataclass

from PIL import Image, ImageOps

# Evita bombas de descompresión; las fotos de noticias no deberían superarlo.
Image.MAX_IMAGE_PIXELS = 120_000_000


@dataclass
class ImagenOptimizada:
    data: bytes
    mime: str
    width: int
    height: int
    original_bytes: int
    thumb: bytes
    ahorro: int
    reducida: bool


def _abrir(data: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(data))
    im.seek(0)  # primer fotograma en GIF/animated
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        fondo = Image.new("RGB", rgba.size, (255, 255, 255))
        fondo.paste(rgba, mask=rgba.split()[-1])
        return fondo
    return im.convert("RGB")


def _redimensionar(im: Image.Image, max_px: int) -> Image.Image:
    copia = im.copy()
    copia.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
    return copia


def miniatura(data: bytes, px: int = 400) -> bytes:
    """Miniatura WebP para listados (no se sube a Supabase)."""
    im = _redimensionar(_abrir(data), px)
    buf = io.BytesIO()
    im.save(buf, "WEBP", quality=76, method=6)
    return buf.getvalue()


def optimizar(data: bytes, max_px: int = 1600, quality: int = 80) -> ImagenOptimizada:
    """
    Devuelve la mejor versión (WebP o JPEG) sin superar `max_px`.

    Si el original ya es más pequeño que cualquier recodificación, se conserva
    el original para no empeorar la calidad ni aumentar el peso.
    """
    im = _abrir(data)
    redim = _redimensionar(im, max_px)

    candidatos: list[tuple[bytes, str]] = []
    buf = io.BytesIO()
    redim.save(buf, "WEBP", quality=quality, method=6)
    candidatos.append((buf.getvalue(), "image/webp"))

    buf = io.BytesIO()
    redim.save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
    candidatos.append((buf.getvalue(), "image/jpeg"))

    # El original también compite: nunca empeoramos peso ni calidad.
    candidatos.append((data, mime_original(data)))

    mejor_data, mejor_mime = min(candidatos, key=lambda x: len(x[0]))
    original_size = len(data)

    thumb = miniatura(mejor_data, 400)
    ahorro = max(original_size - len(mejor_data), 0)
    return ImagenOptimizada(
        data=mejor_data,
        mime=mejor_mime,
        width=redim.size[0],
        height=redim.size[1],
        original_bytes=original_size,
        thumb=thumb,
        ahorro=ahorro,
        reducida=len(mejor_data) < original_size,
    )


def mime_original(data: bytes) -> str:
    try:
        fmt = Image.open(io.BytesIO(data)).format or "JPEG"
    except Exception:
        return "application/octet-stream"
    return {
        "JPEG": "image/jpeg",
        "PNG": "image/png",
        "GIF": "image/gif",
        "WEBP": "image/webp",
        "BMP": "image/bmp",
        "TIFF": "image/tiff",
    }.get(fmt.upper(), "application/octet-stream")


def extension_para(mime: str) -> str:
    return {
        "image/webp": ".webp",
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/gif": ".gif",
    }.get(mime, ".bin")
