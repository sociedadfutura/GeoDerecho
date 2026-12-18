"""Operaciones con Supabase Storage desde el backend (nunca desde el navegador)."""
from __future__ import annotations

import requests

from portal.config import BASE, BUCKET, STORAGE_HEADERS

_sesion = requests.Session()


def url_objeto(path: str) -> str:
    return f"{BASE}/storage/v1/object/{BUCKET}/{path}"


def descargar(path: str, timeout: int = 120) -> bytes:
    r = _sesion.get(url_objeto(path), headers=STORAGE_HEADERS, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"Storage devolvió {r.status_code} al descargar {path}")
    return r.content


def subir(path: str, data: bytes, mime: str, upsert: bool = True) -> None:
    headers = {**STORAGE_HEADERS, "Content-Type": mime}
    if upsert:
        headers["x-upsert"] = "true"
    r = _sesion.post(url_objeto(path), headers=headers, data=data, timeout=180)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"Storage devolvió {r.status_code} al subir {path}: {r.text[:200]}")


def abrir_flujo(path: str, timeout: int = 60) -> requests.Response:
    return _sesion.get(url_objeto(path), headers=STORAGE_HEADERS,
                       stream=True, timeout=timeout)


def borrar(path: str) -> None:
    r = _sesion.delete(url_objeto(path), headers=STORAGE_HEADERS, timeout=60)
    # 404 = ya no existe; el resto de errores no deben impedir borrar la fila.
    if r.status_code not in (200, 204, 404):
        raise RuntimeError(f"Storage devolvió {r.status_code} al borrar {path}")
