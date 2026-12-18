"""
GeoDerecho · Geoportal de hechos.

Backend local que expone:
  · /api/eventos        → GeoJSON filtrable para el mapa
  · /api/eventos/{id}   → ficha completa con fotos
  · /api/stats, /api/filtros
  · /media/{id}         → proxy de fotos del bucket privado
  · /api/eventos/{id}/revisar → control de calidad (aprobar/corregir/rechazar)

La secret key nunca llega al navegador: solo la usa este servidor.
Escucha en 127.0.0.1 por defecto (uso local).
"""
from __future__ import annotations

import threading
from contextlib import asynccontextmanager
from typing import Annotated, Any, Iterator
from urllib.parse import urlparse

import requests
from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from pipeline.media import miniatura
from portal import storage
from portal.api_gestion import router as gestion_router
from portal.api_publico import router as publico_router
from portal.auth import registrar_bitacora, requiere
from portal.cache import cache
from portal.config import BASE, BUCKET, STATIC, THUMBS
from portal.constantes import COLORES, TIPOS
from portal.db import abrir_pool, cerrar_pool, execute, query

pool = None
session = requests.Session()
thumb_lock = threading.Lock()


@asynccontextmanager
async def lifespan(app: FastAPI):
    abrir_pool()
    yield
    cerrar_pool()
    session.close()


app = FastAPI(title="GeoDerecho · Geoportal", version="1.0", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1024)


@app.middleware("http")
async def validar_origen(request: Request, call_next):
    """CSRF: en escrituras, si el navegador manda Origin, debe ser el mismo host."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origen = request.headers.get("origin")
        if origen and urlparse(origen).netloc != request.headers.get("host"):
            return JSONResponse({"detail": "Origen no permitido"}, status_code=403)
    return await call_next(request)


app.include_router(gestion_router)
app.include_router(publico_router)



# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
@app.get("/api/filtros")
def filtros(cuenta: Annotated[dict, Depends(requiere("eventos.ver"))]) -> dict[str, Any]:
    if (hit := cache.get("filtros")) is not None:
        return hit
    tipos = query("""
        select coalesce(tipo_suceso, 'otro') as valor, count(*) as n
        from public.eventos where geom is not null and eliminado_en is null
        group by 1 order by 2 desc
    """)
    deptos = query("""
        select departamento as valor, count(*) as n
        from public.eventos
        where geom is not null and departamento is not null and eliminado_en is null
        group by 1 order by 2 desc
    """)
    estados = query("""
        select geocode_status as valor, count(*) as n
        from public.eventos where eliminado_en is null group by 1 order by 2 desc
    """)
    salida = {
        "tipos": [{"valor": r["valor"], "etiqueta": TIPOS.get(r["valor"], r["valor"]),
                   "n": r["n"], "color": COLORES.get(r["valor"], "#64748b")} for r in tipos],
        "departamentos": [r["valor"] for r in deptos],
        "estados": estados,
    }
    cache.set("filtros", salida)
    return salida


@app.get("/api/stats")
def stats(cuenta: Annotated[dict, Depends(requiere("eventos.ver"))]) -> dict[str, Any]:
    if (hit := cache.get("stats")) is not None:
        return hit
    total = query("""
        select count(*) as eventos,
               count(geom) as con_geometria,
               count(*) filter (where geocode_status = 'revisado') as revisados,
               count(*) filter (where geocode_status = 'pendiente') as pendientes,
               count(*) filter (where geocode_status = 'rechazado') as rechazados,
               coalesce(sum(muertes), 0) as muertes,
               count(*) filter (where exists (
                   select 1 from public.evento_medios m where m.evento_id = e.id)) as con_foto
        from public.eventos e
        where e.eliminado_en is null
    """)[0]
    medios = query("select count(*) as n from public.evento_medios")[0]["n"]
    salida = {**total, "fotos": medios}
    cache.set("stats", salida)
    return salida


@app.get("/api/eventos")
def eventos(
    cuenta: Annotated[dict, Depends(requiere("eventos.ver"))],
    tipo: str | None = None,
    gravedad: str | None = None,
    depto: str | None = None,
    estado: str | None = None,
    q: str | None = None,
    con_foto: bool = False,
    multi_fuente: bool = False,
    desde: str | None = None,
    hasta: str | None = None,
    bbox: str | None = None,
) -> dict[str, Any]:
    clave = ("eventos", tipo, gravedad, depto, estado, q, con_foto, multi_fuente,
             desde, hasta, bbox)
    if (hit := cache.get(clave)) is not None:
        return hit

    where = ["e.geom is not null", "e.eliminado_en is null"]
    params: list[Any] = []
    if bbox:
        try:
            oeste, sur, este, norte = (float(v) for v in bbox.split(","))
        except ValueError as exc:
            raise HTTPException(400, "bbox debe ser oeste,sur,este,norte") from exc
        if not (-180 <= oeste < este <= 180 and -90 <= sur < norte <= 90):
            raise HTTPException(400, "bbox fuera de rango")
        where.append("e.geom && extensions.st_makeenvelope(%s, %s, %s, %s, 4326)")
        params.extend([oeste, sur, este, norte])
    if tipo:
        where.append("coalesce(e.tipo_suceso,'otro') = %s")
        params.append(tipo)
    if gravedad:
        where.append("e.gravedad = %s")
        params.append(gravedad)
    if depto:
        where.append("e.departamento = %s")
        params.append(depto)
    if estado:
        where.append("e.geocode_status = %s")
        params.append(estado)
    if q:
        where.append("(e.titulo ilike %s or e.direccion_texto ilike %s "
                     "or e.municipio ilike %s or e.barrio ilike %s)")
        like = f"%{q}%"
        params.extend([like, like, like, like])
    if con_foto:
        where.append("exists (select 1 from public.evento_medios m where m.evento_id = e.id)")
    if multi_fuente:
        where.append("(select count(*) from public.articulos a where a.evento_id = e.id) > 1")
    if desde:
        where.append("e.fecha_evento >= %s")
        params.append(desde)
    if hasta:
        where.append("e.fecha_evento < (%s::date + interval '1 day')")
        params.append(hasta)

    rows = query(f"""
        select e.id,
               coalesce(e.tipo_suceso,'otro') as tipo_suceso,
               e.subtipo, e.gravedad,
               e.fecha_evento, e.titulo,
               e.direccion_texto, e.departamento, e.municipio, e.barrio,
               e.muertes, e.heridos, e.geocode_status, e.geocode_precision,
               e.fuente_url,
               count(m.id) as n_fotos,
               (array_agg(m.id order by m.orden nulls last, m.id))[1] as foto_id,
               (select count(*) from public.articulos a where a.evento_id = e.id) as n_fuentes,
               st_asgeojson(e.geom)::json as geometry
        from public.eventos e
        left join public.evento_medios m on m.evento_id = e.id
        where {' and '.join(where)}
        group by e.id
        order by e.fecha_evento desc nulls last, e.id
        limit 6000
    """, tuple(params))

    features = []
    for r in rows:
        props = {k: v for k, v in r.items() if k != "geometry"}
        props["tipo_etiqueta"] = TIPOS.get(props["tipo_suceso"], props["tipo_suceso"])
        props["color"] = COLORES.get(props["tipo_suceso"], "#64748b")
        features.append({"type": "Feature", "geometry": r["geometry"], "properties": props})

    salida = {
        "type": "FeatureCollection",
        "features": features,
        "total": len(features),
    }
    cache.set(clave, salida)
    return salida


@app.get("/api/eventos/{evento_id}")
def evento(evento_id: int,
           cuenta: Annotated[dict, Depends(requiere("eventos.ver"))]) -> dict[str, Any]:
    rows = query("""
        select e.*, st_asgeojson(e.geom)::json as geometry
        from public.eventos e where e.id = %s
    """, (evento_id,))
    if not rows:
        raise HTTPException(404, "Evento no encontrado")
    ev = rows[0]
    if ev["eliminado_en"]:
        raise HTTPException(410, "Hecho eliminado; se puede restaurar")
    if "eventos.ver_reservado" not in (cuenta["permisos"] or []):
        for campo in ("victimas_nombres", "victimarios_nombres", "geocode_raw", "datos"):
            ev.pop(campo, None)
    else:
        ev["personas"] = query("""
            select id, nombre, rol, condicion, edad, sexo, es_menor, notas, fuente
            from public.evento_personas where evento_id = %s
            order by case condicion
                       when 'fallecido' then 0 when 'herido' then 1 else 2 end,
                     rol, id
        """, (evento_id,))
    ev["tipo_etiqueta"] = TIPOS.get(ev["tipo_suceso"], ev["tipo_suceso"])
    ev["color"] = COLORES.get(ev["tipo_suceso"], "#64748b")
    medios = query("""
        select id, storage_path, mime, bytes, bytes_original, mime_original,
               optimizado, descripcion, creditos, orden
        from public.evento_medios where evento_id = %s
        order by orden nulls last, id
    """, (evento_id,))
    for m in medios:
        m["url"] = f"/media/{m['id']}"
    ev["medios"] = medios
    ev["n_fotos"] = len(medios)
    ev["fuentes_relacionadas"] = query("""
        select a.id, a.url, a.titulo, a.fecha_publicacion, a.estado,
               f.nombre as medio
        from public.articulos a
        left join public.fuentes f on f.id = a.fuente_id
        where a.evento_id = %s
        order by a.fecha_publicacion nulls last, a.id
    """, (evento_id,))
    ev["historial"] = query("""
        select h.id, h.tipo, h.score, h.campos_antes, h.campos_despues,
               h.estado, h.revisado, h.created_at, h.revertido_en,
               a.url as articulo_url, a.titulo as articulo_titulo
        from public.evento_historial h
        left join public.articulos a on a.id = h.articulo_id
        where h.evento_id = %s
        order by h.id desc limit 50
    """, (evento_id,))
    return ev


@app.post("/api/eventos/{evento_id}/revisar")
def revisar(evento_id: int, payload: Annotated[dict, Body()], request: Request,
            cuenta: Annotated[dict, Depends(requiere("eventos.publicar"))]) -> dict[str, Any]:
    decision = payload.get("decision")
    if decision not in ("aprobado", "corregido", "rechazado"):
        raise HTTPException(400, "decision debe ser aprobado, corregido o rechazado")

    rows = query("select id, lat, lon, geocode_status from public.eventos where id = %s",
                 (evento_id,))
    if not rows:
        raise HTTPException(404, "Evento no encontrado")
    antes = rows[0]

    lat = payload.get("lat", antes["lat"])
    lon = payload.get("lon", antes["lon"])
    status = "rechazado" if decision == "rechazado" else "revisado"

    execute("""
        update public.eventos
        set lat = %s, lon = %s,
            geocode_status = %s,
            geocode_fuente = case when %s = 'corregido' then 'manual' else geocode_fuente end,
            updated_at = now()
        where id = %s
    """, (lat, lon, status, decision, evento_id))

    execute("""
        insert into public.qa_reviews
          (evento_id, usuario, decision, lat_anterior, lon_anterior,
           lat_nueva, lon_nueva, comentario)
        values (%s, %s, %s, %s, %s, %s, %s, %s)
    """, (evento_id, cuenta["usuario"], decision,
          antes["lat"], antes["lon"],
          None if decision == "rechazado" else lat,
          None if decision == "rechazado" else lon,
          payload.get("comentario")))

    registrar_bitacora(cuenta, decision, "evento", evento_id,
                       antes={"lat": antes["lat"], "lon": antes["lon"],
                              "geocode_status": antes["geocode_status"]},
                       despues={"lat": lat, "lon": lon, "geocode_status": status},
                       request=request)

    cache.clear()
    return {"ok": True, "evento_id": evento_id, "estado": status,
            "lat": lat, "lon": lon}


@app.get("/media/{media_id}")
def media(media_id: int,
          cuenta: Annotated[dict, Depends(requiere("eventos.ver"))],
          w: int | None = Query(None, ge=64, le=2000)) -> Response:
    rows = query("""
        select m.storage_path, m.mime
        from public.evento_medios m where m.id = %s
    """, (media_id,))
    if not rows or not rows[0]["storage_path"]:
        raise HTTPException(404, "Imagen no encontrada")
    path = rows[0]["storage_path"]
    mime = rows[0]["mime"] or "application/octet-stream"

    # Miniatura local: evita descargar el original en cada listado.
    if w:
        destino = THUMBS / f"{media_id}_{w}.webp"
        if destino.exists():
            return FileResponse(
                destino, media_type="image/webp",
                headers={"Cache-Control": "private, max-age=604800"},
            )
        try:
            data = miniatura(storage.descargar(path), w)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(422, f"No se pudo generar la miniatura: {exc}") from exc
        with thumb_lock:
            if not destino.exists():
                tmp = destino.with_suffix(f".{threading.get_ident()}.tmp")
                tmp.write_bytes(data)
                tmp.replace(destino)
        return FileResponse(
            destino, media_type="image/webp",
            headers={"Cache-Control": "private, max-age=604800"},
        )

    try:
        r = storage.abrir_flujo(path)
    except requests.RequestException as exc:
        raise HTTPException(502, f"Storage no responde: {exc}") from exc
    if r.status_code != 200:
        r.close()
        raise HTTPException(502, f"Storage devolvió {r.status_code}")

    def generar() -> Iterator[bytes]:
        try:
            yield from r.iter_content(chunk_size=64 * 1024)
        finally:
            r.close()

    return StreamingResponse(generar(), media_type=mime,
                             headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/health")
def health() -> dict[str, Any]:
    n = query("select count(*) as n from public.eventos")[0]["n"]
    return {"ok": True, "eventos": n}


# ---------------------------------------------------------------------------
# Frontend
# ---------------------------------------------------------------------------
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/reportar")
def reportar() -> FileResponse:
    return FileResponse(STATIC / "reportar.html")
