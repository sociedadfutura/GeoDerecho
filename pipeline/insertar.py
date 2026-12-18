"""Inserta hechos, liga cada URL a su evento y fusiona continuidades.

Una noticia posterior sobre el mismo caso no crea otro hecho: se fusiona en el
evento original y se guarda el historial de la fusión para poder revertirla.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from psycopg import Connection

from pipeline.texto import jaccard, normalizar

DETALLE_MAX = 12_000
CAMPOS_NUMERICOS = ("victimas", "muertes", "heridos")

# Nombres que en realidad son instituciones o descriptores, no personas.
NO_PERSONA = ("bombero", "policia", "cruz roja", "hospital", "empresa",
              "gobierno", "alcaldia", "ejercito", "instituto", "universidad",
              "iglesia", "medios", "autoridad", "desconocid", "victima",
              "agresor", "fiscalia", "juez", "medico", "conductor", "tripulante",
              "ocupante", "sospechos", "menor", "persona", "fuga", "pareja",
              "amenaza")
CAMPOS_RELLENO = (
    "tipo_suceso", "subtipo", "gravedad", "fecha_evento", "fecha_precision",
    "direccion_texto", "departamento", "municipio", "barrio",
)


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def _compatible(a: dict, b: dict) -> bool:
    """Mismo municipio si ambos lo tienen; si uno falta, exige más parecido."""
    ma, mb = a.get("municipio"), b.get("municipio")
    if ma and mb:
        return ma == mb
    da, db = a.get("departamento"), b.get("departamento")
    if da and db:
        return da == db
    return True


def _evento_completo(conn: Connection, evento_id: int) -> dict:
    with conn.cursor() as cur:
        cur.execute("select * from public.eventos where id = %s", (evento_id,))
        return cur.fetchone()


def _ligar(conn: Connection, articulo_id: int, evento_id: int,
           estado: str | None = None, meta: dict | None = None) -> None:
    with conn.cursor() as cur:
        cur.execute("""
            update public.articulos
            set evento_id = %s,
                estado = coalesce(%s, estado),
                meta = meta || %s::jsonb,
                updated_at = now()
            where id = %s
        """, (evento_id, estado, json.dumps(meta or {}, ensure_ascii=False),
              articulo_id))
    conn.commit()


# ---------------------------------------------------------------------------
# Duplicados: misma noticia en varios medios, pocos días después.
# ---------------------------------------------------------------------------
def _duplicado(conn: Connection, datos: dict) -> dict | None:
    if not datos.get("fecha_evento"):
        return None
    with conn.cursor() as cur:
        cur.execute("""
            select id, titulo, municipio, departamento, fecha_evento
            from public.eventos
            where fecha_evento between %s - interval '7 days'
                                  and %s + interval '7 days'
              and eliminado_en is null
            order by id desc limit 800
        """, (datos["fecha_evento"], datos["fecha_evento"]))
        candidatos = cur.fetchall()
    for fila in candidatos:
        parecido = jaccard(datos.get("titulo"), fila["titulo"])
        if parecido >= 0.82 and _compatible(datos, fila):
            return fila
        if parecido >= 0.92:
            return fila
    return None


# ---------------------------------------------------------------------------
# Continuidad: el mismo caso tiempo después (sin límite de tiempo).
# ---------------------------------------------------------------------------
def _candidatos(conn: Connection, datos: dict) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute("""
            select e.id, e.titulo, e.fecha_evento, e.municipio, e.departamento,
                   e.barrio,
                   coalesce(array_agg(p.nombre) filter (where p.nombre is not null),
                            '{}') as personas
            from public.eventos e
            left join public.evento_personas p on p.evento_id = e.id
            where e.eliminado_en is null
              and e.geocode_status <> 'rechazado'
              and (e.municipio is not distinct from %s
                   or e.departamento is not distinct from %s
                   or exists (select 1 from public.evento_personas px
                              where px.evento_id = e.id))
            group by e.id
            order by e.fecha_evento desc nulls last
            limit 500
        """, (datos.get("municipio"), datos.get("departamento")))
        return cur.fetchall()


def _menciona(nombre: str, texto_pad: str) -> bool:
    n = normalizar(nombre)
    return bool(n) and f" {n} " in texto_pad


def _nombre_util(nombre: str | None) -> bool:
    """Descarta instituciones, iniciales y descriptores guardados como nombre."""
    n = normalizar(nombre)
    partes = n.split()
    if len(partes) < 2 or all(len(p) <= 1 for p in partes):
        return False
    return not any(x in n for x in NO_PERSONA)


def _aware(valor: datetime | None) -> datetime | None:
    if valor is None:
        return None
    return valor if valor.tzinfo else valor.replace(tzinfo=timezone.utc)


def _continuidad(conn: Connection, datos: dict, articulo: dict
                 ) -> tuple[dict | None, float]:
    texto = normalizar((articulo.get("titulo") or "") + " "
                       + (articulo.get("texto") or "")[:20000])
    texto_pad = f" {texto} "
    fecha = _aware(datos.get("fecha_evento"))
    mejor, mejor_score = None, 0.0
    for cand in _candidatos(conn, datos):
        nombres = [n for n in (cand["personas"] or []) if _nombre_util(n)]
        coincidencias = sum(1 for n in nombres if _menciona(n, texto_pad))
        similitud = jaccard(articulo.get("titulo"), cand["titulo"])
        mismo_municipio = bool(datos.get("municipio")
                               and cand["municipio"] == datos["municipio"])
        mismo_depto = bool(datos.get("departamento")
                           and cand["departamento"] == datos["departamento"])
        mismo_barrio = bool(datos.get("barrio") and cand["barrio"] == datos["barrio"])
        dias = (abs((_aware(cand["fecha_evento"]) - fecha).days)
                if cand["fecha_evento"] and fecha else None)
        fecha_cercana = dias is not None and dias <= 90
        muy_cercana = dias is not None and dias <= 3

        if coincidencias == 0 and similitud < 0.7:
            continue
        if coincidencias and similitud < 0.35 and not (mismo_municipio and fecha_cercana):
            continue
        if coincidencias and not mismo_municipio and similitud < 0.5:
            continue
        if (similitud >= 0.7 and datos.get("municipio") and cand["municipio"]
                and cand["municipio"] != datos["municipio"]):
            continue

        score = min(coincidencias, 2) * 0.5 + similitud * 0.5
        if mismo_municipio:
            score += 0.15
        elif mismo_depto:
            score += 0.05
        if mismo_barrio:
            score += 0.1
        if muy_cercana:
            score += 0.2
        elif fecha_cercana:
            score += 0.1
        if score > mejor_score:
            mejor, mejor_score = cand, score
    if mejor and mejor_score >= 0.65:
        return mejor, round(mejor_score, 4)
    return None, 0.0


# ---------------------------------------------------------------------------
# Fusión con historial
# ---------------------------------------------------------------------------
def _fusionar(conn: Connection, original: dict, articulo: dict, datos: dict,
              geo: dict, score: float, dry: bool = False) -> dict[str, Any]:
    nuevos: dict[str, Any] = {}
    for campo in CAMPOS_RELLENO:
        if original.get(campo) in (None, "") and datos.get(campo) is not None:
            nuevos[campo] = datos[campo]

    if original.get("lat") is None and geo.get("lat") is not None:
        nuevos.update({"lat": geo["lat"], "lon": geo["lon"],
                       "geocode_fuente": geo.get("fuente"),
                       "geocode_precision": geo.get("precision"),
                       "geocode_score": geo.get("score")})

    for campo in CAMPOS_NUMERICOS:
        valor = datos.get(campo)
        if valor is not None and (original.get(campo) is None or valor > original[campo]):
            nuevos[campo] = valor

    detalle = original.get("detalle") or ""
    texto = (articulo.get("texto") or "").strip()
    if texto and normalizar(texto)[:200] not in normalizar(detalle):
        fecha = (datos.get("fecha_evento") or datetime.now()).strftime("%Y-%m-%d")
        nuevos["detalle"] = (detalle + f"\n\nActualización ({fecha}): {texto}").strip()[:DETALLE_MAX]
    elif not detalle and texto:
        nuevos["detalle"] = texto[:DETALLE_MAX]

    if original.get("lat") is not None or nuevos.get("lat") is not None:
        if original.get("geocode_status") in ("revisado", "automatico", "pendiente",
                                              "sin_direccion"):
            nuevos["geocode_status"] = "automatico"

    cambios = {k: v for k, v in nuevos.items() if v != original.get(k)}
    antes = {k: original.get(k) for k in cambios}
    if dry:
        return {"evento_id": original["id"], "fusionado": True, "score": score,
                "campos": list(cambios), "historial_id": None}

    historial_id = None
    with conn.cursor() as cur:
        if cambios:
            sets = ", ".join(f"{k} = %({k})s" for k in cambios)
            cur.execute(f"update public.eventos set {sets}, updated_at = now() "
                        f"where id = %(id)s", {**cambios, "id": original["id"]})
        cur.execute("""
            insert into public.evento_historial
              (evento_id, articulo_id, tipo, score, campos_antes, campos_despues)
            values (%s, %s, 'continuidad', %s, %s::jsonb, %s::jsonb)
            returning id
        """, (original["id"], articulo["id"], score,
              json.dumps(antes, ensure_ascii=False, default=str),
              json.dumps({**cambios, "score": score}, ensure_ascii=False, default=str)))
        historial_id = cur.fetchone()["id"]
    conn.commit()
    return {"evento_id": original["id"], "fusionado": True, "score": score,
            "campos": list(cambios), "historial_id": historial_id}


def anotar_medios(conn: Connection, historial_id: int, medios_ids: list[int]) -> None:
    """Guarda las fotos agregadas a una fusión para poder deshacerlas."""
    if not medios_ids:
        return
    with conn.cursor() as cur:
        cur.execute("""
            update public.evento_historial
            set campos_despues = campos_despues || jsonb_build_object('medios_ids', %s::jsonb)
            where id = %s
        """, (json.dumps(medios_ids), historial_id))
    conn.commit()


# ---------------------------------------------------------------------------
# Inserción principal
# ---------------------------------------------------------------------------
def insertar(conn: Connection, articulo: dict, datos: dict, geo: dict,
             dry: bool = False) -> dict[str, Any]:
    dup = _duplicado(conn, datos)
    if dup:
        if not dry:
            _ligar(conn, articulo["id"], dup["id"], "descartado", {"motivo": "duplicado"})
        return {"id": dup["id"], "duplicado_de": dup["id"]}

    cand, score = _continuidad(conn, datos, articulo)
    if cand:
        original = _evento_completo(conn, cand["id"])
        res = _fusionar(conn, original, articulo, datos, geo, score, dry)
        if not dry:
            _ligar(conn, articulo["id"], original["id"], "extraido",
                   {"fusionado_en": original["id"], "score": score})
        return {"id": original["id"], "estado": "automatico", **res}

    tiene_punto = geo.get("lat") is not None and geo.get("lon") is not None
    if tiene_punto:
        estado = "automatico"
    elif datos.get("municipio") or datos.get("departamento") or datos.get("direccion_texto"):
        estado = "sin_direccion"
    else:
        estado = "pendiente"

    extra = {
        "medio": articulo.get("fuente_nombre"),
        "autor": articulo.get("autor"),
        "imagen_url": articulo.get("imagen"),
        "reglas": {"puntajes": datos.get("puntajes"), "senales": datos.get("senales")},
    }
    if dry:
        return {"dry": True, "id": None, "estado": estado, "lat": geo.get("lat"),
                "lon": geo.get("lon"), "geocode_fuente": geo.get("fuente"),
                "geocode_precision": geo.get("precision")}

    with conn.cursor() as cur:
        cur.execute("""
            insert into public.eventos
              (origen, origen_id, articulo_id, titulo, tipo_suceso, subtipo,
               gravedad, detalle, fecha_evento, fecha_precision,
               direccion_texto, departamento, municipio, barrio, pais,
               lat, lon, geocode_status, geocode_fuente, geocode_precision,
               geocode_score, victimas, muertes, heridos, fuente_url, datos)
            values
              ('scraping', %(origen_id)s, %(articulo_id)s, %(titulo)s,
               %(tipo_suceso)s, %(subtipo)s, %(gravedad)s, %(detalle)s,
               %(fecha_evento)s, %(fecha_precision)s, %(direccion_texto)s,
               %(departamento)s, %(municipio)s, %(barrio)s, 'Nicaragua',
               %(lat)s, %(lon)s, %(estado)s, %(geocode_fuente)s,
               %(geocode_precision)s, %(geocode_score)s,
               %(victimas)s, %(muertes)s, %(heridos)s, %(fuente_url)s,
               %(datos)s::jsonb)
            on conflict (origen, origen_id) do nothing
            returning id
        """, {
            "origen_id": articulo.get("url_canonica") or articulo["url"],
            "articulo_id": articulo["id"],
            "titulo": datos.get("titulo"),
            "tipo_suceso": datos.get("tipo_suceso"),
            "subtipo": datos.get("subtipo"),
            "gravedad": datos.get("gravedad"),
            "detalle": (articulo.get("texto") or "")[:DETALLE_MAX] or None,
            "fecha_evento": datos.get("fecha_evento"),
            "fecha_precision": datos.get("fecha_precision") or "desconocida",
            "direccion_texto": datos.get("direccion_texto"),
            "departamento": datos.get("departamento"),
            "municipio": datos.get("municipio"),
            "barrio": datos.get("barrio"),
            "lat": geo.get("lat"),
            "lon": geo.get("lon"),
            "estado": estado,
            "geocode_fuente": geo.get("fuente"),
            "geocode_precision": geo.get("precision"),
            "geocode_score": geo.get("score"),
            "victimas": datos.get("victimas"),
            "muertes": datos.get("muertes"),
            "heridos": datos.get("heridos"),
            "fuente_url": articulo["url"],
            "datos": json.dumps(extra, ensure_ascii=False, default=str),
        })
        fila = cur.fetchone()
    conn.commit()
    if not fila:
        return {"id": None, "estado": estado, "ya_existia": True}
    _ligar(conn, articulo["id"], fila["id"], "extraido", {"evento_id": fila["id"]})
    return {"id": fila["id"], "estado": estado, "lat": geo.get("lat"),
            "lon": geo.get("lon"), "geocode_fuente": geo.get("fuente"),
            "geocode_precision": geo.get("precision")}
