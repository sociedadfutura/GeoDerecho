"""HTTP con user-agent propio, timeout y reintentos."""
from __future__ import annotations

import os

import requests
from tenacity import (retry, retry_if_exception_type, stop_after_attempt,
                      wait_exponential)

AGENTE = os.environ.get(
    "PIPELINE_USER_AGENT",
    "GeoDerecho/0.3 (+uso interno; contacto@ejemplo.org)",
)
_sesion = requests.Session()
_sesion.headers.update({
    "User-Agent": AGENTE,
    "Accept-Language": "es-NI,es;q=0.9,en;q=0.5",
})


@retry(retry=retry_if_exception_type(requests.RequestException),
       stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=15),
       reraise=True)
def texto(url: str, timeout: int = 30) -> str:
    r = _sesion.get(url, timeout=timeout)
    r.raise_for_status()
    r.encoding = r.apparent_encoding or r.encoding
    return r.text


@retry(retry=retry_if_exception_type(requests.RequestException),
       stop=stop_after_attempt(2), wait=wait_exponential(min=1, max=6),
       reraise=True)
def binario(url: str, timeout: int = 60, max_bytes: int = 8_000_000) -> bytes:
    with _sesion.get(url, timeout=timeout, stream=True) as r:
        r.raise_for_status()
        partes: list[bytes] = []
        total = 0
        for trozo in r.iter_content(64 * 1024):
            total += len(trozo)
            if total > max_bytes:
                raise requests.RequestException(f"archivo mayor a {max_bytes} bytes")
            partes.append(trozo)
        return b"".join(partes)
