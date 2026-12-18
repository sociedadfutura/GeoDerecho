"""Orquesta una nota: extraer → clasificar → geocodificar → insertar → foto."""
from __future__ import annotations

import json
from typing import Any

from psycopg import Connection

from pipeline import extraer, imagenes, insertar
from pipeline import personas as personas_mod
from pipeline.clasificar import clasificar
from pipeline.geocodificar import Lugares, geocodificar


def pendientes(conn: Connection, limite: int | None = None,
               inicio=None, fin=None) -> list[dict]:
    where = ["a.estado = 'nuevo'"]
    params: list = []
    if inicio:
        where.append("a.fecha_publicacion >= %s")
        params.append(inicio)
    if fin:
        where.append("a.fecha_publicacion < %s")
        params.append(fin)
    sql = f"""
        select a.*, f.nombre as fuente_nombre
        from public.articulos a
        left join public.fuentes f on f.id = a.fuente_id
        where {' and '.join(where)}
        order by coalesce(a.fecha_publicacion, a.created_at) desc, a.id desc
    """
    if limite:
        sql += " limit %s"
        params.append(limite)
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def reprocesables(conn: Connection, inicio=None, fin=None,
                  limite: int | None = None) -> list[dict]:
    """Notas que ya se clasificaron como sin_evento o error, para reintentar."""
    where = ["a.estado in ('sin_evento', 'error')"]
    params: list = []
    if inicio:
        where.append("a.fecha_publicacion >= %s")
        params.append(inicio)
    if fin:
        where.append("a.fecha_publicacion < %s")
        params.append(fin)
    sql = f"""
        select a.*, f.nombre as fuente_nombre
        from public.articulos a
        left join public.fuentes f on f.id = a.fuente_id
        where {' and '.join(where)}
        order by coalesce(a.fecha_publicacion, a.created_at) desc, a.id desc
    """
    if limite:
        sql += " limit %s"
        params.append(limite)
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _marcar(conn: Connection, articulo_id: int, estado: str, meta: dict) -> None:
    with conn.cursor() as cur:
        cur.execute("""
            update public.articulos
            set estado = %s, meta = meta || %s::jsonb, updated_at = now()
            where id = %s
        """, (estado, json.dumps(meta, ensure_ascii=False, default=str), articulo_id))
    conn.commit()


def procesar(conn: Connection, articulo: dict, lugares: Lugares,
             dry: bool = False, con_foto: bool = True) -> dict[str, Any]:
    salida: dict[str, Any] = {
        "url": articulo["url"],
        "titulo": articulo.get("titulo"),
        "resultado": "error",
    }
    try:
        ext = extraer.extraer(conn, articulo, dry)
        salida["titulo"] = ext.get("titulo") or salida["titulo"]
        if not ext.get("texto"):
            if not dry:
                _marcar(conn, articulo["id"], "error", {"motivo": "sin texto extraído"})
            salida["motivo"] = "no se pudo extraer el texto"
            return salida

        cl = clasificar(conn, ext, lugares)
        salida.update({
            "tipo": cl["tipo_suceso"], "subtipo": cl["subtipo"],
            "municipio": cl["municipio"], "departamento": cl["departamento"],
            "barrio": cl["barrio"],
        })
        if not cl["es_hecho"]:
            if not dry:
                _marcar(conn, articulo["id"], "sin_evento", {"motivo": cl["motivo"]})
            salida.update({"resultado": "sin_evento", "motivo": cl["motivo"]})
            return salida

        geo = geocodificar(conn, lugares, cl, dry)
        res = insertar.insertar(conn, ext, {**cl, "titulo": ext.get("titulo")}, geo, dry)
        if res.get("duplicado_de"):
            resultado = "duplicado"
        elif res.get("fusionado"):
            resultado = "fusionado"
        else:
            resultado = "hecho"
        salida.update({
            "resultado": resultado,
            "evento_id": res.get("id") or res.get("duplicado_de"),
            "duplicado_de": res.get("duplicado_de"),
            "fusionado_de": res.get("evento_id") if res.get("fusionado") else None,
            "score": res.get("score"),
            "historial_id": res.get("historial_id"),
            "estado": res.get("estado"),
            "lat": geo.get("lat"), "lon": geo.get("lon"),
            "geocode_fuente": geo.get("fuente"),
            "geocode_precision": geo.get("precision"),
            "imagen": ext.get("imagen"),
            "imagenes": len(ext.get("imagenes") or []),
        })
        if res.get("id") and con_foto and ext.get("imagenes") and not dry:
            try:
                foto = imagenes.guardar_varias(
                    conn, res["id"], ext["imagenes"],
                    ext.get("fuente_nombre"), dry=False)
                salida["foto"] = foto if foto.get("guardadas") else None
                if foto.get("cuota_alcanzada"):
                    salida["foto_error"] = "cuota de almacenamiento de fotos alcanzada"
                if res.get("historial_id") and foto.get("ids"):
                    insertar.anotar_medios(conn, res["historial_id"], foto["ids"])
            except Exception as exc:  # noqa: BLE001 - la foto no invalida el hecho
                salida["foto_error"] = f"{type(exc).__name__}: {exc}"
        if res.get("id"):
            try:
                lista = personas_mod.extraer(ext.get("texto") or "")
                salida["personas"] = len(lista)
                if lista and not dry:
                    personas_mod.guardar(conn, res["id"], lista)
            except Exception as exc:  # noqa: BLE001 - los nombres no invalidan el hecho
                salida["personas_error"] = f"{type(exc).__name__}: {exc}"
        return salida
    except Exception as exc:  # noqa: BLE001 - una nota mala no detiene la corrida
        mensaje = f"{type(exc).__name__}: {exc}"
        temporal = "429" in str(exc) or "Too Many Requests" in str(exc)
        if not dry:
            try:
                # Un límite de peticiones se reintenta en la próxima corrida.
                _marcar(conn, articulo["id"], "nuevo" if temporal else "error",
                        {"motivo": mensaje, "reintentar": temporal})
            except Exception:  # noqa: BLE001
                conn.rollback()
        salida["motivo"] = mensaje
        return salida
