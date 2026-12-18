"""Descarga y limpia el contenido de una nota con trafilatura."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from urllib.parse import urljoin, urlparse

import trafilatura
from bs4 import BeautifulSoup
from dateutil import parser as dateparser
from psycopg import Connection

from pipeline import http

# Partes de URL que delatan imágenes que no son del hecho.
DESCARTAR_URL = (
    "logo", "icon", "avatar", "sprite", "pixel", "advert", "banner", "emoji",
    "gravatar", "placeholder", "spacer", "blank.", "doubleclick", "/ads/",
    "/ads.", "analytics", "facebook.com/tr", "wp-includes", "/theme/",
    "favicon", "brand", "site-icon", "header", "footer", "menu", "social",
    "share", "whatsapp", "telegram", "twitter", "instagram", "youtube",
    "/author", "badge",
)

# Contenedores donde suele estar el cuerpo de la nota.
CONTENEDORES = ("article", "[class*='entry-content']", "[class*='post-content']",
                "[class*='article-body']", "[class*='article-content']",
                "[class*='contenido']", "[class*='nota']", "main")


def _url_imagen(src: str | None, base: str) -> str | None:
    if not src:
        return None
    src = src.strip().split(" ")[0]
    if not src or src.startswith(("data:", "blob:", "javascript:")):
        return None
    url = urljoin(base, src)
    p = urlparse(url)
    if p.scheme not in ("http", "https"):
        return None
    if p.path.lower().endswith(".svg"):
        return None
    bajo = url.lower()
    if any(m in bajo for m in DESCARTAR_URL):
        return None
    return url


def _srcset(valor: str, base: str) -> str | None:
    mejor, mejor_peso = None, -1.0
    for parte in valor.split(","):
        trozos = parte.strip().split()
        if not trozos:
            continue
        url = trozos[0]
        peso = 1.0
        if len(trozos) > 1:
            descriptor = trozos[1]
            try:
                peso = float(descriptor[:-1]) if descriptor[-1] in "wx" else float(descriptor)
            except ValueError:
                peso = 1.0
        if peso > mejor_peso:
            mejor, mejor_peso = url, peso
    return _url_imagen(mejor, base)


def imagenes_de(html: str, base: str) -> list[str]:
    """Todas las imágenes plausibles del artículo, sin repetir."""
    soup = BeautifulSoup(html, "lxml")
    urls: list[str | None] = []
    for prop in ("og:image", "og:image:url", "og:image:secure_url",
                 "twitter:image", "twitter:image:src"):
        tag = (soup.find("meta", attrs={"property": prop})
               or soup.find("meta", attrs={"name": prop}))
        if tag and tag.get("content"):
            urls.append(_url_imagen(tag["content"], base))
    for link in soup.find_all("link", rel=True):
        if "image_src" in (link.get("rel") or []):
            urls.append(_url_imagen(link.get("href"), base))

    contenedor = None
    for selector in CONTENEDORES:
        contenedor = soup.select_one(selector)
        if contenedor:
            break
    if contenedor:
        imagenes = contenedor.find_all("img")
    else:
        imagenes = [img for img in soup.find_all("img")
                    if not img.find_parent(["header", "nav", "footer", "aside"])]

    for img in imagenes:
        marca = " ".join(img.get("class") or []) + " " + (img.get("id") or "")
        if any(x in marca.lower() for x in ("logo", "icon", "avatar", "emoji", "badge")):
            continue
        ancho = str(img.get("width") or "")
        alto = str(img.get("height") or "")
        if ancho.isdigit() and int(ancho) < 200:
            continue
        if alto.isdigit() and int(alto) < 150:
            continue
        if img.get("srcset"):
            urls.append(_srcset(img["srcset"], base))
        urls.append(_url_imagen(img.get("src") or img.get("data-src"), base))

    vistas: set[str] = set()
    salida: list[str] = []
    for url in urls:
        if url and url not in vistas:
            vistas.add(url)
            salida.append(url)
    return salida


def _fecha(valor) -> datetime | None:
    if not valor:
        return None
    if isinstance(valor, datetime):
        return valor
    try:
        return dateparser.parse(str(valor))
    except (ValueError, OverflowError):
        return None


def extraer(conn: Connection, articulo: dict, dry: bool = False) -> dict:
    """
    Devuelve el artículo con texto, título, fecha e imágenes.
    Si ya tenía texto en la base, no vuelve a descargar.
    """
    salida = dict(articulo)
    if articulo.get("texto"):
        meta = articulo.get("meta") or {}
        salida["imagen"] = meta.get("imagen")
        salida["imagenes"] = meta.get("imagenes") or ([meta["imagen"]] if meta.get("imagen") else [])
        return salida

    html = http.texto(articulo["url"])
    texto = trafilatura.extract(html, include_comments=False, include_tables=False,
                                favor_precision=True) or ""
    meta = trafilatura.extract_metadata(html)
    titulo = (meta.title if meta else None) or articulo.get("titulo")
    fecha = _fecha(meta.date if meta else None) or articulo.get("fecha_publicacion")
    autor = (meta.author if meta else None) or articulo.get("autor")
    resumen = (meta.description if meta else None) or (texto[:300] if texto else articulo.get("resumen"))
    imagenes = imagenes_de(html, articulo["url"])
    hash_contenido = hashlib.sha256(texto.encode("utf-8")).hexdigest() if texto else None

    salida.update({"texto": texto, "titulo": titulo, "fecha_publicacion": fecha,
                   "autor": autor, "resumen": resumen,
                   "imagen": imagenes[0] if imagenes else None,
                   "imagenes": imagenes, "hash_contenido": hash_contenido})

    if dry:
        return salida

    with conn.cursor() as cur:
        cur.execute("""
            update public.articulos
            set titulo = %s, autor = %s, fecha_publicacion = %s, texto = %s,
                resumen = %s, hash_contenido = %s,
                meta = meta || %s::jsonb,
                estado = %s, updated_at = now()
            where id = %s
        """, (titulo, autor, fecha, texto, resumen, hash_contenido,
              json.dumps({"imagen": salida["imagen"], "imagenes": imagenes}),
              "extraido" if texto else "error", articulo["id"]))
    conn.commit()
    return salida
