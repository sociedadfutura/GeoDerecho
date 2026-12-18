"""
Extracción conservadora de personas (nombre, edad, rol) desde el texto de una nota.

Es heurística: todo lo extraído queda con `fuente='scraping'` y una nota para
revisión humana. Los nombres son dato reservado y nunca salen en la vista pública.
"""
from __future__ import annotations

import re

from psycopg import Connection

from pipeline.texto import normalizar

NOMBRE = (r"[A-ZÁÉÍÓÚÜÑ][a-záéíóúüñ]+"
          r"(?:\s+(?:de|del|la|los|las|y)?\s*[A-ZÁÉÍÓÚÜÑ][a-záéíóúüñ]+){1,3}")

PATRONES = [
    re.compile(rf"(?P<nombre>{NOMBRE})\s*[,(]\s*(?:de\s+)?(?P<edad>\d{{1,3}})\s*años"),
    re.compile(rf"(?P<nombre>{NOMBRE})\s+de\s+(?P<edad>\d{{1,3}})\s*años"),
    re.compile(rf"(?i:identificad[oa]|conocid[oa])\s+como\s+(?P<nombre>{NOMBRE})"),
    re.compile(rf"(?P<clave>(?i:victima|fallecid[oa]|herid[oa]|detenid[oa]|"
               rf"sospechos[oa]|agresor|acusad[oa]))\s+(?P<nombre>{NOMBRE})"),
]

# Tokens que delatan lugares, instituciones, cargos o fechas, no personas.
NO_PERSONA = {
    "nicaragua", "managua", "masaya", "granada", "leon", "esteli", "rivas",
    "jinotega", "matagalpa", "chinandega", "chontales", "carazo", "boaco",
    "madriz", "juigalpa", "tipitapa", "policia", "ministerio", "hospital",
    "cruz", "roja", "gobierno", "ejercito", "instituto", "universidad",
    "fiscalia", "juzgado", "corte", "suprema", "estados", "unidos", "costa",
    "rica", "mexico", "espana", "colombia", "honduras", "venezuela", "cuba",
    "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
    "septiembre", "octubre", "noviembre", "diciembre", "lunes", "martes",
    "miercoles", "jueves", "viernes", "sabado", "domingo", "barrio",
    "municipio", "departamento", "nacional", "publico", "fiscal", "juez",
    "comision", "mujer", "hombre", "señor", "señora", "don", "doña", "foto",
    "credito", "radio", "television", "periodico", "medios", "redes",
}
STOP_INICIAL = {"el", "la", "los", "las", "un", "una", "este", "esta", "ese",
                "esa", "otro", "otra", "segun", "tras", "cuando", "pero",
                "tambien", "ademas", "ayer", "hoy", "manana", "dos", "tres",
                "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez"}

CONDICION_MARCAS = (
    ("fallecido", ("murio", "falleci", "sin vida", "muert", "cadav", "asesinat")),
    ("herido", ("herid", "lesionad", "hospitalizad")),
    ("desaparecido", ("desaparecid",)),
)
ROL_MARCAS = (
    ("agresor", ("detenid", "capturad", "sospechos", "presunt", "agresor",
                 "acusad", "imputad", "procesad")),
    ("victima", ("victima", "fallecid", "herid", "murio", "asesinat")),
)


def _util(nombre: str) -> bool:
    if not nombre or len(nombre) > 80:
        return False
    partes = normalizar(nombre).split()
    if len(partes) < 2:
        return False
    if partes[0] in STOP_INICIAL:
        return False
    return not any(p in NO_PERSONA for p in partes)


def _condicion(contexto: str) -> str:
    for condicion, marcas in CONDICION_MARCAS:
        if any(m in contexto for m in marcas):
            return condicion
    return "desconocido"


def _rol(clave: str | None, contexto: str) -> str:
    """Solo es agresor si la nota lo presenta explícitamente como tal."""
    if (clave or "").lower().startswith(("detenid", "sospechos", "agresor", "acusad")):
        return "agresor"
    if "detenid" in contexto and "victima" not in contexto:
        return "agresor"
    return "victima"


def extraer(texto: str | None) -> list[dict]:
    """Lista de personas candidatas, sin repetir nombre + rol."""
    if not texto:
        return []
    vistos: dict[tuple[str, str], dict] = {}
    for patron in PATRONES:
        for m in patron.finditer(texto):
            nombre = " ".join(m.group("nombre").split())
            if not _util(nombre):
                continue
            contexto = normalizar(texto[max(0, m.start() - 140):m.end() + 140])
            clave_rol = (m.groupdict() or {}).get("clave")
            edad = None
            if "edad" in (m.groupdict() or {}) and m.group("edad"):
                edad = int(m.group("edad"))
                if not (0 <= edad <= 120):
                    edad = None
            persona = {"nombre": nombre, "rol": _rol(clave_rol, contexto),
                       "condicion": _condicion(contexto), "edad": edad}
            clave = (normalizar(nombre), persona["rol"])
            previa = vistos.get(clave)
            if previa is None:
                vistos[clave] = persona
            else:
                if previa["condicion"] == "desconocido" and persona["condicion"] != "desconocido":
                    previa["condicion"] = persona["condicion"]
                if previa["edad"] is None and persona["edad"] is not None:
                    previa["edad"] = persona["edad"]
    return list(vistos.values())[:10]


def guardar(conn: Connection, evento_id: int, personas: list[dict]) -> int:
    guardadas = 0
    with conn.cursor() as cur:
        for p in personas:
            edad = p.get("edad")
            es_menor = bool(edad is not None and edad < 18)
            cur.execute("""
                insert into public.evento_personas
                  (evento_id, nombre, rol, condicion, edad, es_menor, notas, fuente)
                values (%s, %s, %s, %s, %s, %s,
                        'Extraído automáticamente; revisar', 'scraping')
                on conflict (evento_id, nombre, rol) do update
                set condicion = case when evento_personas.condicion = 'desconocido'
                                     then excluded.condicion else evento_personas.condicion end,
                    edad = coalesce(evento_personas.edad, excluded.edad),
                    es_menor = case
                      when coalesce(evento_personas.edad, excluded.edad) is not null
                      then coalesce(evento_personas.edad, excluded.edad) < 18
                      else evento_personas.es_menor or excluded.es_menor end,
                    notas = coalesce(evento_personas.notas, excluded.notas)
            """, (evento_id, p["nombre"], p["rol"], p["condicion"], edad, es_menor))
            guardadas += cur.rowcount
        _sincronizar_legado(cur, evento_id)
    conn.commit()
    return guardadas


def _sincronizar_legado(cur, evento_id: int) -> None:
    cur.execute("""
        select nombre, rol, condicion from public.evento_personas
        where evento_id = %s order by id
    """, (evento_id,))
    victimas: list[str] = []
    victimarios: list[str] = []
    for f in cur.fetchall():
        if f["rol"] == "victima" or f["condicion"] in ("fallecido", "herido"):
            if f["nombre"] not in victimas:
                victimas.append(f["nombre"])
        if f["rol"] == "agresor" and f["nombre"] not in victimarios:
            victimarios.append(f["nombre"])
    cur.execute("""
        update public.eventos
        set victimas_nombres = %s, victimarios_nombres = %s
        where id = %s
    """, ("\n".join(victimas) or None, "\n".join(victimarios) or None, evento_id))
