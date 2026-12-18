"""Ubicación aproximada: barrio (polígono) → municipio → departamento → Nominatim."""
from __future__ import annotations

import json
import re
import time
from typing import Any

import requests
from psycopg import Connection

from pipeline import http
from pipeline.texto import normalizar

NOMINATIM = "https://nominatim.openstreetmap.org"
_ultima_consulta = 0.0

# Nombres de lugares que también son palabras comunes o de otros países:
# solo se aceptan si el texto dice «Nicaragua» o un departamento.
AMBIGUOS = {"san jose", "la libertad", "buenos aires", "san juan", "santiago",
            "granada", "leon", "rivas", "la paz", "concepcion", "san pedro",
            "el rosario", "san francisco", "santa maria", "san marcos",
            "la concepcion", "san carlos", "valencia", "cordoba"}

PAISES_AJENOS = {"costa rica", "honduras", "el salvador", "guatemala", "panama",
                 "mexico", "colombia", "venezuela", "ecuador", "peru", "bolivia",
                 "chile", "argentina", "uruguay", "paraguay", "brasil", "cuba",
                 "haiti", "republica dominicana", "estados unidos", "espana",
                 "alemania", "francia", "italia", "portugal", "reino unido",
                 "inglaterra", "rusia", "ucrania", "china", "japon", "india",
                 "miami", "madrid", "nueva york", "los angeles", "canada"}

AMBIGUOS_DEPTO = {"leon", "granada", "rivas"}

# Nombres de uso corriente que no coinciden con el valor guardado en la base.
ALIAS_DEPTO = {
    "caribe sur": "RACCS", "costa caribe sur": "RACCS",
    "region autonoma caribe sur": "RACCS", "caribe sur de nicaragua": "RACCS",
    "caribe norte": "RACCN", "costa caribe norte": "RACCN",
    "region autonoma caribe norte": "RACCN",
    "las segovias": "Nueva_Segovia",
}

# De nombre de polígono a precisión.
PRECISION_NOMINATIM = {
    "neighbourhood": "barrio", "suburb": "barrio", "quarter": "barrio",
    "city_district": "barrio", "residential": "barrio",
    "city": "municipio", "town": "municipio", "village": "municipio",
    "municipality": "municipio", "administrative": "municipio",
    "state": "departamento", "department": "departamento", "county": "departamento",
}


def _menciona(texto: str, palabras) -> bool:
    return any(re.search(rf"\b{re.escape(p)}\b", texto) for p in palabras)


def _mejor_mencion(texto: str, nombres: list[str]) -> str | None:
    """El nombre mencionado más temprano en el texto (empate: el más largo)."""
    mejor: tuple[tuple[int, int], str] | None = None
    for nombre in nombres:
        n = normalizar(nombre)
        if not n:
            continue
        m = re.search(rf"\b{re.escape(n)}\b", texto)
        if not m:
            continue
        clave = (m.start(), -len(n))
        if mejor is None or clave < mejor[0]:
            mejor = (clave, nombre)
    return mejor[1] if mejor else None


class Lugares:
    """Nombres y centroides de departamentos/municipios tomados de los hechos."""

    def __init__(self, conn: Connection):
        with conn.cursor() as cur:
            cur.execute("""
                select departamento, municipio,
                       st_y(st_centroid(st_collect(geom))) as lat,
                       st_x(st_centroid(st_collect(geom))) as lon,
                       count(*) as n
                from public.eventos
                where geom is not null and departamento is not null
                  and eliminado_en is null
                  and lower(departamento) not in ('otro', 'other', 'sin dato', 'desconocido', 'ninguno')
                  and (municipio is null or lower(municipio) not in ('otro', 'other', 'sin dato', 'desconocido', 'ninguno'))
                group by 1, 2
            """)
            self.municipios: list[dict] = cur.fetchall()
            cur.execute("""
                select departamento,
                       st_y(st_centroid(st_collect(geom))) as lat,
                       st_x(st_centroid(st_collect(geom))) as lon
                from public.eventos
                where geom is not null and departamento is not null
                  and eliminado_en is null
                  and lower(departamento) not in ('otro', 'other', 'sin dato', 'desconocido', 'ninguno')
                group by 1
            """)
            self.departamentos: list[dict] = cur.fetchall()
        self._barrios: dict[str, list[str]] = {}

    # -- identificación de menciones ---------------------------------------
    def identificar(self, texto_norm: str, titulo_norm: str = "") -> dict[str, Any]:
        vacio = {"departamento": None, "municipio": None, "lat": None, "lon": None}
        if not texto_norm:
            return vacio
        # Si el titular sitúa el hecho en otro país, no se hereda un lugar de Nicaragua.
        if _menciona(titulo_norm, PAISES_AJENOS):
            return vacio

        extranjero = ("nicaragua" not in texto_norm
                      and _menciona(texto_norm, PAISES_AJENOS))

        # Departamento: la mención más temprana; si la nota es de otro país,
        # nombres ambiguos (León, Granada, Rivas) no cuentan.
        depto_nombre = None
        for alias, oficial in ALIAS_DEPTO.items():
            if (re.search(rf"\b{re.escape(alias)}\b", texto_norm)
                    and any(d["departamento"] == oficial for d in self.departamentos)):
                depto_nombre = oficial
                break
        if not depto_nombre:
            depto_nombre = _mejor_mencion(
                texto_norm, [d["departamento"] for d in self.departamentos if d["departamento"]])
        if depto_nombre and extranjero and normalizar(depto_nombre) in AMBIGUOS_DEPTO:
            depto_nombre = None
        depto = next((d for d in self.departamentos
                      if d["departamento"] == depto_nombre), None)
        if extranjero and not depto:
            return vacio

        candidatos = [m for m in self.municipios
                      if m["municipio"] and (not depto or m["departamento"] == depto["departamento"])]
        muni_nombre = _mejor_mencion(texto_norm, [m["municipio"] for m in candidatos])
        if (muni_nombre and not depto
                and normalizar(muni_nombre) in AMBIGUOS
                and "nicaragua" not in texto_norm):
            muni_nombre = None
        muni = next((m for m in candidatos if m["municipio"] == muni_nombre), None)
        if muni and not depto:
            depto = next((d for d in self.departamentos
                          if d["departamento"] == muni["departamento"]), None)

        elegido = muni or depto
        return {
            "departamento": depto["departamento"] if depto else None,
            "municipio": muni["municipio"] if muni else None,
            "lat": elegido["lat"] if elegido else None,
            "lon": elegido["lon"] if elegido else None,
        }

    def barrios_conocidos(self, conn: Connection, municipio: str | None) -> list[str]:
        if not municipio:
            return []
        if municipio not in self._barrios:
            with conn.cursor() as cur:
                cur.execute("""
                    select distinct barrio from public.eventos
                    where municipio = %s and barrio is not null
                    order by 1 limit 400
                """, (municipio,))
                self._barrios[municipio] = [r["barrio"] for r in cur.fetchall()]
        return self._barrios[municipio]


# ---------------------------------------------------------------------------
# Polígonos de barrio
# ---------------------------------------------------------------------------
def _poligono_barrio(conn: Connection, barrio: str,
                     punto: tuple[float, float] | None) -> dict | None:
    normalizado = normalizar(barrio).upper()
    if not normalizado:
        return None
    orden = ""
    params: list[Any] = [normalizado]
    if punto:
        orden = ("order by geom <-> st_transform(st_setsrid(st_makepoint(%s, %s), 4326), "
                 "st_srid(geom))")
    for tabla in ("public.gd_mv_barrio", "public.NIC_BARRIO_COM"):
        try:
            with conn.cursor() as cur:
                cur.execute(f"""
                    select st_y(st_transform(st_pointonsurface(geom), 4326)) as lat,
                           st_x(st_transform(st_pointonsurface(geom), 4326)) as lon
                    from {tabla}
                    where regexp_replace(
                            btrim(regexp_replace(
                              upper(translate(nom_barrio,
                                'áéíóúüñÁÉÍÓÚÜÑ', 'aeiouunAEIOUUN')),
                              '[^A-Z0-9]+', ' ', 'g')),
                            '^BARRIO ', '') = %s
                    {orden}
                    limit 1
                """, (*params, *(punto or ())))
                fila = cur.fetchone()
            if fila and fila["lat"] is not None:
                return {"lat": fila["lat"], "lon": fila["lon"],
                        "fuente": "barrio", "precision": "barrio", "score": 0.9}
        except Exception:  # noqa: BLE001 - si la capa no existe, seguir con el respaldo
            conn.rollback()
    return None


# ---------------------------------------------------------------------------
# Nominatim con caché
# ---------------------------------------------------------------------------
def _nominatim(conn: Connection, consulta: str, dry: bool = False) -> dict | None:
    global _ultima_consulta
    norm = normalizar(consulta)[:300]
    if not norm:
        return None
    with conn.cursor() as cur:
        cur.execute("""
            select lat, lon, provider, precision, score
            from public.geocode_cache where consulta_norm = %s
        """, (norm,))
        fila = cur.fetchone()
    if fila:
        if fila["lat"] is None:
            return None
        return {"lat": fila["lat"], "lon": fila["lon"], "fuente": "nominatim",
                "precision": fila["precision"] or "aproximado",
                "score": float(fila["score"] or 0.5)}

    espera = 1.1 - (time.monotonic() - _ultima_consulta)
    if espera > 0:
        time.sleep(espera)
    try:
        r = requests.get(
            f"{NOMINATIM}/search",
            params={"q": consulta, "format": "jsonv2", "limit": 1,
                    "countrycodes": "ni", "addressdetails": 1},
            headers={"User-Agent": http.AGENTE}, timeout=30,
        )
        _ultima_consulta = time.monotonic()
        r.raise_for_status()
        resultados = r.json()
    except requests.RequestException:
        _ultima_consulta = time.monotonic()
        return None

    item = resultados[0] if resultados else None
    lat = float(item["lat"]) if item else None
    lon = float(item["lon"]) if item else None
    tipo = (item or {}).get("type") or ""
    precision = PRECISION_NOMINATIM.get(tipo, "aproximado")
    score = 0.75 if precision in ("barrio", "municipio") else 0.5

    if not dry:
        with conn.cursor() as cur:
            cur.execute("""
                insert into public.geocode_cache
                  (consulta, consulta_norm, pais, lat, lon, provider, precision, score, raw)
                values (%s, %s, 'NI', %s, %s, 'nominatim', %s, %s, %s::jsonb)
                on conflict (consulta_norm) do update
                set lat = excluded.lat, lon = excluded.lon,
                    precision = excluded.precision, score = excluded.score,
                    raw = excluded.raw
            """, (consulta, norm, lat, lon, precision, score,
                  json.dumps(item, ensure_ascii=False) if item else None))
        conn.commit()

    if lat is None:
        return None
    return {"lat": lat, "lon": lon, "fuente": "nominatim",
            "precision": precision, "score": score}


# ---------------------------------------------------------------------------
# Geocodificación de un hecho clasificado
# ---------------------------------------------------------------------------
def geocodificar(conn: Connection, lugares: Lugares, datos: dict,
                 dry: bool = False) -> dict[str, Any]:
    barrio = datos.get("barrio")
    municipio = datos.get("municipio")
    departamento = datos.get("departamento")
    centro = lugares.identificar(normalizar(f"{municipio or ''} {departamento or ''}"))

    punto = None
    if centro["lat"] is not None and centro["lon"] is not None:
        punto = (centro["lon"], centro["lat"])

    if barrio:
        encontrado = _poligono_barrio(conn, barrio, punto)
        if encontrado:
            return encontrado

    if punto:
        precision = "municipio" if municipio else "departamento"
        return {"lat": centro["lat"], "lon": centro["lon"], "fuente": precision,
                "precision": precision, "score": 0.75 if municipio else 0.55}

    consulta = ", ".join(x for x in (barrio, municipio, departamento) if x)
    if not consulta:
        direccion = (datos.get("direccion_texto") or "").strip()
        if not direccion:
            return {"lat": None, "lon": None, "fuente": None,
                    "precision": None, "score": None}
        consulta = direccion
    return _nominatim(conn, consulta + ", Nicaragua", dry) or {
        "lat": None, "lon": None, "fuente": None, "precision": None, "score": None,
    }
