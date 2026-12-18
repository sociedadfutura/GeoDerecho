"""Descubrimiento de notas por RSS, WP REST o sitemap → public.articulos."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import feedparser
from bs4 import BeautifulSoup
from dateutil import parser as dateparser
from psycopg import Connection

from pipeline import fuentes, http

# Nicaragua no aplica horario de verano: UTC-6 todo el año.
TZ_NI = timezone(timedelta(hours=-6))
PARAMETROS_RUIDO = ("utm_", "fbclid", "gclid", "mc_", "ref", "source")
MAX_POR_FUENTE = 500


# ---------------------------------------------------------------------------
# Ventana de fechas
# ---------------------------------------------------------------------------
def ventana(horas: int = 48, desde: str | None = None,
            hasta: str | None = None) -> tuple[datetime, datetime]:
    """Devuelve [inicio, fin) en UTC a partir de fechas locales de Nicaragua."""
    if hasta and not desde:
        raise ValueError("indica --desde si usas --hasta")
    if desde or hasta:
        d1 = date.fromisoformat(desde)
        d2 = date.fromisoformat(hasta) if hasta else datetime.now(TZ_NI).date()
        if d2 < d1:
            raise ValueError("--hasta no puede ser anterior a --desde")
        inicio = datetime.combine(d1, time.min, tzinfo=TZ_NI)
        fin = datetime.combine(d2, time.min, tzinfo=TZ_NI) + timedelta(days=1)
        return inicio.astimezone(timezone.utc), fin.astimezone(timezone.utc)
    fin = datetime.now(timezone.utc)
    return fin - timedelta(hours=horas), fin


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def url_canonica(url: str) -> str:
    u = urlparse(url.strip())
    host = u.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    consulta = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True)
                if not k.lower().startswith(PARAMETROS_RUIDO)]
    camino = u.path.rstrip("/") or "/"
    return urlunparse((u.scheme or "https", host, camino, "", urlencode(consulta), ""))


def _fecha(valor) -> datetime | None:
    if not valor:
        return None
    if isinstance(valor, datetime):
        fecha = valor
    else:
        try:
            fecha = dateparser.parse(str(valor))
        except (ValueError, OverflowError):
            return None
    if fecha and fecha.tzinfo is None:
        fecha = fecha.replace(tzinfo=TZ_NI)  # los medios publican hora local
    return fecha


def _limpiar_html(texto: str | None) -> str | None:
    if not texto:
        return None
    limpio = BeautifulSoup(texto, "lxml").get_text(" ", strip=True)
    return limpio[:1000] or None


def _urls_existentes(conn: Connection) -> set[str]:
    with conn.cursor() as cur:
        cur.execute("select url, url_canonica from public.articulos")
        vistas: set[str] = set()
        for fila in cur.fetchall():
            vistas.add(fila["url"])
            if fila["url_canonica"]:
                vistas.add(fila["url_canonica"])
        return vistas


def _entrada(url: str, titulo=None, resumen=None, fecha=None, autor=None) -> dict:
    return {"url": url, "url_canonica": url_canonica(url), "titulo": titulo,
            "resumen": resumen, "fecha_publicacion": fecha, "autor": autor}


# ---------------------------------------------------------------------------
# RSS
# ---------------------------------------------------------------------------
def _entradas_rss(fuente: dict) -> list[dict]:
    if not fuente.get("feed_url"):
        return []
    feed = feedparser.parse(http.texto(fuente["feed_url"]))
    salida = []
    for entrada in feed.entries:
        url = (entrada.get("link") or "").strip()
        if not url:
            continue
        salida.append(_entrada(
            url,
            (entrada.get("title") or "").strip()[:300] or None,
            _limpiar_html(entrada.get("summary")),
            _fecha(entrada.get("published") or entrada.get("updated")
                   or (datetime(*entrada.published_parsed[:6], tzinfo=timezone.utc)
                       if entrada.get("published_parsed") else None)),
            (entrada.get("author") or "").strip()[:200] or None,
        ))
    return salida


# ---------------------------------------------------------------------------
# WordPress REST API
# ---------------------------------------------------------------------------
def _entradas_wp(fuente: dict, inicio: datetime, fin: datetime) -> list[dict]:
    api = fuentes.url_api(fuente)
    if not api:
        return []
    salida: list[dict] = []
    for pagina in range(1, 6):  # tope de 500 notas por fuente y corrida
        params = {"after": inicio.isoformat(), "before": fin.isoformat(),
                  "per_page": 100, "page": pagina,
                  "_fields": "link,date,title,excerpt"}
        datos = json.loads(http.texto(f"{api}?{urlencode(params)}"))
        if not isinstance(datos, list) or not datos:
            break
        for item in datos:
            url = item.get("link")
            fecha = _fecha(item.get("date"))
            if not url or (fecha and not (inicio <= fecha < fin)):
                continue
            salida.append(_entrada(
                url,
                _limpiar_html((item.get("title") or {}).get("rendered")),
                _limpiar_html((item.get("excerpt") or {}).get("rendered")),
                fecha,
            ))
        if len(datos) < 100 or len(salida) >= MAX_POR_FUENTE:
            break
    return salida[:MAX_POR_FUENTE]


# ---------------------------------------------------------------------------
# Sitemap
# ---------------------------------------------------------------------------
def _sitemap(url: str, acc: list[tuple[str, str | None]], profundidad: int = 0) -> None:
    if profundidad > 2 or len(acc) >= 2000:
        return
    try:
        raiz = ET.fromstring(http.texto(url))
    except Exception:  # noqa: BLE001 - un sitemap roto no detiene la corrida
        return
    for hijo in raiz:
        tag = hijo.tag.split("}")[-1]
        if tag == "sitemap":
            loc = hijo.find("{*}loc")
            if loc is not None and loc.text:
                _sitemap(loc.text.strip(), acc, profundidad + 1)
        elif tag == "url":
            loc = hijo.find("{*}loc")
            lastmod = hijo.find("{*}lastmod")
            if loc is not None and loc.text:
                acc.append((loc.text.strip(), lastmod.text.strip() if lastmod is not None else None))
        if len(acc) >= 2000:
            return


def _entradas_sitemap(fuente: dict, inicio: datetime, fin: datetime) -> list[dict]:
    urls: list[tuple[str, str | None]] = []
    for sitemap in fuentes.urls_sitemap(fuente):
        _sitemap(sitemap, urls)
        if urls:
            break
    salida = []
    for loc, lastmod in urls:
        fecha = _fecha(lastmod)
        if fecha and inicio <= fecha < fin:
            salida.append(_entrada(loc, None, None, fecha))
        if len(salida) >= MAX_POR_FUENTE:
            break
    return salida


# ---------------------------------------------------------------------------
# Descubrimiento
# ---------------------------------------------------------------------------
def entradas_nuevas(conn: Connection, horas: int = 48, desde: str | None = None,
                    hasta: str | None = None) -> tuple[list[dict], list[str]]:
    """
    Devuelve las entradas de la ventana que no están en la base.
    No escribe nada: el llamador decide guardarlas.
    """
    inicio, fin = ventana(horas, desde, hasta)
    explicito = bool(desde or hasta)
    existentes = _urls_existentes(conn)
    nuevas: list[dict] = []
    errores: list[str] = []

    for fuente in fuentes.activas(conn):
        candidatos: list[dict] = []
        if explicito:
            for metodo, fn in (("WP", lambda: _entradas_wp(fuente, inicio, fin)),
                               ("sitemap", lambda: _entradas_sitemap(fuente, inicio, fin))):
                try:
                    candidatos += fn()
                except Exception as exc:  # noqa: BLE001
                    errores.append(f"{fuente['nombre']} {metodo}: {exc}")
                if candidatos:
                    break
        try:
            candidatos += _entradas_rss(fuente)
        except Exception as exc:  # noqa: BLE001
            errores.append(f"{fuente['nombre']} RSS: {exc}")

        agregadas = 0
        for entrada in candidatos:
            url = entrada["url"]
            canonica = entrada["url_canonica"]
            if url in existentes or canonica in existentes:
                continue
            fecha = entrada.get("fecha_publicacion")
            if fecha and not (inicio <= fecha < fin):
                continue
            if fecha is None and explicito:
                continue
            existentes.add(url)
            existentes.add(canonica)
            entrada.update({"fuente_id": fuente["id"], "fuente": fuente["nombre"]})
            nuevas.append(entrada)
            agregadas += 1
            if agregadas >= MAX_POR_FUENTE:
                errores.append(f"{fuente['nombre']}: corte en {MAX_POR_FUENTE} notas")
                break

    nuevas.sort(key=lambda e: e["fecha_publicacion"]
                or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return nuevas, errores


def guardar_entradas(conn: Connection, entradas: list[dict]) -> int:
    guardadas = 0
    with conn.cursor() as cur:
        for e in entradas:
            cur.execute("""
                insert into public.articulos
                  (fuente_id, url, url_canonica, titulo, resumen, fecha_publicacion,
                   autor, idioma, estado)
                values (%s, %s, %s, %s, %s, %s, %s, 'es', 'nuevo')
                on conflict (url) do nothing
            """, (e["fuente_id"], e["url"], e["url_canonica"], e["titulo"],
                  e["resumen"], e["fecha_publicacion"], e["autor"]))
            guardadas += cur.rowcount
    conn.commit()
    return guardadas
