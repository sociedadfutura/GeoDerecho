"""
API de gestión del geoportal: cuentas, sesiones, formulario de hechos,
fotos, publicación, bitácora, ajustes y moderación de reportes públicos.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlparse

from fastapi import (APIRouter, Body, Depends, File, Form, HTTPException, Query,
                     Request, Response, UploadFile)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from pipeline.media import extension_para, optimizar
from portal import auth, storage
from portal.cache import cache
from portal.config import (BUCKET, ROOT, TURNSTILE_SECRET_KEY,
                           TURNSTILE_SITE_KEY)
from portal.constantes import (COLORES, ESTADOS_QA, GRAVEDADES, PRECISIONES,
                               TIPOS, dentro_de_nicaragua)
from portal.db import execute, query

router = APIRouter(prefix="/api", tags=["gestión"])

USUARIO_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,39}$")

ROLES_PERSONA = ("victima", "agresor", "accidentado", "desaparecido", "testigo", "otro")
CONDICIONES_PERSONA = ("fallecido", "herido", "ileso", "desaparecido", "desconocido")
SEXOS_PERSONA = ("f", "m", "otro", "desconocido")
MAX_PERSONAS = 50

# Campos editables del hecho y cómo se validan.
CAMPOS_EVENTO: dict[str, tuple[str, int | None]] = {
    "titulo": ("texto", 300),
    "tipo_suceso": ("tipo", None),
    "subtipo": ("texto", 120),
    "gravedad": ("gravedad", None),
    "detalle": ("texto", 20000),
    "fecha_evento": ("fecha", None),
    "fecha_precision": ("precision", None),
    "direccion_texto": ("texto", 500),
    "departamento": ("texto", 120),
    "municipio": ("texto", 120),
    "barrio": ("texto", 160),
    "pais": ("texto", 80),
    "lat": ("lat", None),
    "lon": ("lon", None),
    "victimas": ("entero", None),
    "muertes": ("entero", None),
    "heridos": ("entero", None),
    "victimas_nombres": ("texto", 2000),
    "victimarios_nombres": ("texto", 2000),
    "fuente_url": ("url", None),
}


# ---------------------------------------------------------------------------
# Utilidades de validación
# ---------------------------------------------------------------------------
def _texto(valor: Any, campo: str, maxlen: int) -> str | None:
    if valor is None:
        return None
    if not isinstance(valor, str):
        raise HTTPException(422, f"{campo} debe ser texto")
    valor = valor.strip()
    if len(valor) > maxlen:
        raise HTTPException(422, f"{campo} supera {maxlen} caracteres")
    return valor or None


def _entero(valor: Any, campo: str, minimo: int = 0, maximo: int | None = None) -> int | None:
    if valor is None or valor == "":
        return None
    try:
        numero = int(valor)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, f"{campo} debe ser un número entero") from exc
    if numero < minimo or (maximo is not None and numero > maximo):
        tope = f" y {maximo}" if maximo is not None else ""
        raise HTTPException(422, f"{campo} debe estar entre {minimo}{tope}")
    return numero


def _decimal(valor: Any, campo: str, minimo: float, maximo: float) -> float | None:
    if valor is None or valor == "":
        return None
    try:
        numero = float(valor)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, f"{campo} debe ser un número") from exc
    if not (minimo <= numero <= maximo):
        raise HTTPException(422, f"{campo} debe estar entre {minimo} y {maximo}")
    return numero


def _fecha(valor: Any) -> datetime | None:
    if valor is None or valor == "":
        return None
    if isinstance(valor, datetime):
        return valor
    texto = str(valor).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(texto)
    except ValueError:
        try:
            return datetime.strptime(texto[:10], "%Y-%m-%d")
        except ValueError as exc:
            raise HTTPException(422, "fecha_evento no es una fecha válida") from exc


def _url(valor: Any) -> str | None:
    texto = _texto(valor, "fuente_url", 1000)
    if not texto:
        return None
    u = urlparse(texto)
    if u.scheme not in ("http", "https") or not u.netloc:
        raise HTTPException(422, "fuente_url debe iniciar con http:// o https://")
    return texto


def _validar_evento(payload: dict[str, Any]) -> dict[str, Any]:
    """Devuelve solo los campos presentes, normalizados."""
    salida: dict[str, Any] = {}
    for campo, (tipo, maxlen) in CAMPOS_EVENTO.items():
        if campo not in payload:
            continue
        valor = payload[campo]
        if tipo == "texto":
            salida[campo] = _texto(valor, campo, maxlen or 1000)
        elif tipo == "tipo":
            if valor in (None, ""):
                salida[campo] = None
            elif valor in TIPOS:
                salida[campo] = valor
            else:
                raise HTTPException(422, f"tipo_suceso inválido: {valor}")
        elif tipo == "gravedad":
            if valor in (None, ""):
                salida[campo] = None
            elif valor in dict(GRAVEDADES):
                salida[campo] = valor
            else:
                raise HTTPException(422, f"gravedad inválida: {valor}")
        elif tipo == "precision":
            if valor in (None, ""):
                salida[campo] = None
            elif valor in dict(PRECISIONES):
                salida[campo] = valor
            else:
                raise HTTPException(422, f"fecha_precision inválida: {valor}")
        elif tipo == "fecha":
            salida[campo] = _fecha(valor)
        elif tipo == "lat":
            salida[campo] = _decimal(valor, "lat", -90, 90)
        elif tipo == "lon":
            salida[campo] = _decimal(valor, "lon", -180, 180)
        elif tipo == "entero":
            salida[campo] = _entero(valor, campo)
        elif tipo == "url":
            salida[campo] = _url(valor)
    return salida


def _ajuste(clave: str, defecto: Any) -> Any:
    filas = query("select valor from public.ajustes where clave = %s", (clave,))
    return filas[0]["valor"] if filas else defecto


def _ajustes() -> dict[str, Any]:
    return {f["clave"]: f["valor"] for f in query("select clave, valor from public.ajustes")}


def _permisos(valor: Any) -> list[str]:
    if valor is None:
        return []
    if not isinstance(valor, list):
        raise HTTPException(422, "permisos debe ser una lista")
    invalidos = [p for p in valor if p not in auth.PERMISOS]
    if invalidos:
        raise HTTPException(422, f"Permisos desconocidos: {', '.join(map(str, invalidos))}")
    return sorted(set(str(p) for p in valor))


# ---------------------------------------------------------------------------
# Personas del hecho
# ---------------------------------------------------------------------------
def _validar_personas(valor: Any) -> list[dict[str, Any]]:
    if valor is None:
        return []
    if not isinstance(valor, list):
        raise HTTPException(422, "personas debe ser una lista")
    if len(valor) > MAX_PERSONAS:
        raise HTTPException(422, f"Máximo {MAX_PERSONAS} personas por hecho")
    salida: list[dict[str, Any]] = []
    for i, p in enumerate(valor, 1):
        if not isinstance(p, dict):
            raise HTTPException(422, f"persona {i}: formato inválido")
        nombre = _texto(p.get("nombre"), f"persona {i}: nombre", 200)
        if not nombre:
            raise HTTPException(422, f"persona {i}: el nombre es obligatorio")
        rol = p.get("rol") or "victima"
        if rol not in ROLES_PERSONA:
            raise HTTPException(422, f"persona {i}: rol inválido")
        condicion = p.get("condicion") or "desconocido"
        if condicion not in CONDICIONES_PERSONA:
            raise HTTPException(422, f"persona {i}: condición inválida")
        edad = _entero(p.get("edad"), f"persona {i}: edad", 0, 120)
        sexo = p.get("sexo") or None
        if sexo is not None and sexo not in SEXOS_PERSONA:
            raise HTTPException(422, f"persona {i}: sexo inválido")
        marcado = p.get("es_menor")
        if isinstance(marcado, str):
            marcado = marcado.lower() in ("true", "1", "si", "sí", "on")
        if edad is not None:
            es_menor = edad < 18
        else:
            es_menor = False
            if marcado:
                raise HTTPException(422, f"persona {i}: indica la edad del menor")
        notas = _texto(p.get("notas"), f"persona {i}: notas", 500)
        salida.append({
            "nombre": nombre, "rol": rol, "condicion": condicion,
            "edad": edad, "sexo": sexo, "es_menor": es_menor, "notas": notas,
        })
    return salida


def _guardar_personas(evento_id: int, personas: list[dict],
                      fuente: str = "manual") -> None:
    for p in personas:
        execute("""
            insert into public.evento_personas
              (evento_id, nombre, rol, condicion, edad, sexo, es_menor, notas, fuente)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            on conflict (evento_id, nombre, rol) do update
            set condicion = excluded.condicion, edad = excluded.edad,
                sexo = excluded.sexo, es_menor = excluded.es_menor,
                notas = excluded.notas
        """, (evento_id, p["nombre"], p["rol"], p["condicion"], p["edad"],
              p["sexo"], p["es_menor"], p["notas"], fuente))


def _personas_de(evento_id: int) -> list[dict]:
    return query("""
        select nombre, rol, condicion, edad, sexo, es_menor, notas, fuente
        from public.evento_personas where evento_id = %s order by id
    """, (evento_id,))


def _sincronizar_legado(evento_id: int) -> None:
    """Regenera victimas_nombres/victimarios_nombres desde las personas."""
    filas = query("""
        select nombre, rol, condicion from public.evento_personas
        where evento_id = %s order by id
    """, (evento_id,))
    victimas: list[str] = []
    victimarios: list[str] = []
    for f in filas:
        if f["rol"] == "victima" or f["condicion"] in ("fallecido", "herido"):
            if f["nombre"] not in victimas:
                victimas.append(f["nombre"])
        if f["rol"] == "agresor" and f["nombre"] not in victimarios:
            victimarios.append(f["nombre"])
    execute("""
        update public.eventos
        set victimas_nombres = %s, victimarios_nombres = %s
        where id = %s
    """, ("\n".join(victimas) or None, "\n".join(victimarios) or None, evento_id))


def _evento(evento_id: int, incluir_eliminados: bool = False) -> dict[str, Any]:
    filas = query("select * from public.eventos where id = %s", (evento_id,))
    if not filas:
        raise HTTPException(404, "Hecho no encontrado")
    ev = filas[0]
    if ev["eliminado_en"] and not incluir_eliminados:
        raise HTTPException(410, "Hecho eliminado")
    return ev


def _diff(antes: dict, despues: dict, claves: list[str]) -> tuple[dict, dict]:
    a, d = {}, {}
    for k in claves:
        if antes.get(k) != despues.get(k):
            a[k] = antes.get(k)
            d[k] = despues.get(k)
    return a, d


def _cuenta_publica(c: dict) -> dict:
    return {k: c[k] for k in ("id", "usuario", "nombre", "permisos")}


# ---------------------------------------------------------------------------
# Autenticación
# ---------------------------------------------------------------------------
@router.get("/auth/estado")
def auth_estado(request: Request) -> dict[str, Any]:
    cuenta = auth.cuenta_actual(request)
    return {
        "bootstrap": not auth.hay_cuentas(),
        "cuenta": None if not cuenta else {
            **_cuenta_publica(cuenta),
            "debe_cambiar_password": cuenta["debe_cambiar_password"],
        },
        "roles": auth.ROLES,
        "permisos_catalogo": [{"clave": k, "descripcion": v} for k, v in auth.PERMISOS.items()],
    }


@router.post("/auth/bootstrap")
def auth_bootstrap(payload: Annotated[dict, Body()], request: Request,
                   response: Response) -> dict[str, Any]:
    if auth.hay_cuentas():
        raise HTTPException(409, "Ya existe una cuenta: inicia sesión")
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(403, "La primera cuenta solo se crea desde el propio equipo")
    usuario = (payload.get("usuario") or "admin").strip().lower()
    if not USUARIO_RE.fullmatch(usuario):
        raise HTTPException(422, "Usuario inválido: 3-40 caracteres a-z, 0-9, punto, guion o guion bajo")
    nombre = _texto(payload.get("nombre") or usuario, "nombre", 120) or usuario
    password = payload.get("password") or ""
    if len(password) < 8:
        raise HTTPException(422, "La contraseña debe tener al menos 8 caracteres")
    fila = query("""
        insert into public.cuentas
          (usuario, nombre, hash_password, permisos, debe_cambiar_password)
        values (%s, %s, %s, %s, false) returning id
    """, (usuario, nombre, auth.hash_password(password), auth.TODOS))[0]
    auth.crear_sesion(fila["id"], request, response)
    auth.registrar_bitacora({"id": fila["id"], "usuario": usuario},
                            "crear", "cuenta", fila["id"], request=request)
    return {"ok": True, "cuenta": {"id": fila["id"], "usuario": usuario,
                                  "nombre": nombre, "permisos": auth.TODOS}}


@router.post("/auth/login")
def auth_login(payload: Annotated[dict, Body()], request: Request,
               response: Response) -> dict[str, Any]:
    usuario = (payload.get("usuario") or "").strip().lower()
    password = payload.get("password") or ""
    if not usuario or not password:
        raise HTTPException(422, "Usuario y contraseña son obligatorios")
    minutos = auth.bloqueo_minutos(usuario)
    if minutos:
        raise HTTPException(429, f"Demasiados intentos fallidos. Espera {minutos} minuto(s).")
    filas = query("""
        select id, usuario, nombre, hash_password, permisos, activo, debe_cambiar_password
        from public.cuentas where usuario = %s
    """, (usuario,))
    fila = filas[0] if filas else None
    ok = bool(fila and fila["activo"]
              and auth.verificar_password(password, fila["hash_password"]))
    auth.registrar_intento(usuario, request, ok)
    if not ok:
        raise HTTPException(401, "Usuario o contraseña incorrectos")
    execute("update public.cuentas set ultimo_acceso = now() where id = %s", (fila["id"],))
    auth.crear_sesion(fila["id"], request, response)
    return {
        "ok": True,
        "cuenta": {
            **_cuenta_publica(fila),
            "debe_cambiar_password": fila["debe_cambiar_password"],
        },
    }


@router.post("/auth/logout")
def auth_logout(request: Request) -> Response:
    # Response explícita: garantiza que el Set-Cookie de borrado llegue al navegador.
    respuesta = JSONResponse({"ok": True})
    auth.cerrar_sesion(request, respuesta)
    return respuesta


@router.post("/auth/password")
def auth_cambiar_password(payload: Annotated[dict, Body()], request: Request,
                          response: Response,
                          cuenta: Annotated[dict, Depends(auth.cuenta_requerida)]
                          ) -> dict[str, Any]:
    actual = payload.get("actual") or ""
    nueva = payload.get("nueva") or ""
    if len(nueva) < 8:
        raise HTTPException(422, "La contraseña nueva debe tener al menos 8 caracteres")
    if actual == nueva:
        raise HTTPException(422, "La contraseña nueva debe ser distinta")
    fila = query("select hash_password from public.cuentas where id = %s", (cuenta["id"],))[0]
    if not auth.verificar_password(actual, fila["hash_password"]):
        raise HTTPException(403, "La contraseña actual no coincide")
    execute("""
        update public.cuentas
        set hash_password = %s, debe_cambiar_password = false
        where id = %s
    """, (auth.hash_password(nueva), cuenta["id"]))
    execute("delete from public.sesiones where cuenta_id = %s", (cuenta["id"],))
    auth.crear_sesion(cuenta["id"], request, response)
    auth.registrar_bitacora(cuenta, "cambiar_password", "cuenta", cuenta["id"], request=request)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Catálogos del formulario
# ---------------------------------------------------------------------------
@router.get("/catalogos")
def catalogos(cuenta: Annotated[dict, Depends(auth.requiere("eventos.ver"))]
              ) -> dict[str, Any]:
    lugares = query("""
        select departamento, array_agg(distinct municipio order by municipio)
               filter (where municipio is not null) as municipios
        from public.eventos
        where departamento is not null
        group by departamento order by departamento
    """)
    barrios = query("""
        select distinct barrio from public.eventos
        where barrio is not null order by barrio limit 500
    """)
    return {
        "tipos": [{"valor": k, "etiqueta": v, "color": COLORES.get(k, "#64748b")}
                  for k, v in TIPOS.items()],
        "gravedades": [{"valor": k, "etiqueta": v} for k, v in GRAVEDADES],
        "precisiones": [{"valor": k, "etiqueta": v} for k, v in PRECISIONES],
        "estados": [{"valor": k, "etiqueta": v} for k, v in ESTADOS_QA],
        "departamentos": [{"nombre": r["departamento"], "municipios": r["municipios"] or []}
                          for r in lugares],
        "barrios": [r["barrio"] for r in barrios],
        "ajustes": _ajustes(),
        "permisos": cuenta["permisos"],
    }


# ---------------------------------------------------------------------------
# Eventos: crear, editar, eliminar, restaurar, publicar
# ---------------------------------------------------------------------------
@router.post("/eventos")
def crear_evento(payload: Annotated[dict, Body()], request: Request,
                 cuenta: Annotated[dict, Depends(auth.requiere("eventos.crear"))]
                 ) -> dict[str, Any]:
    datos = _validar_evento(payload)
    datos.setdefault("pais", "Nicaragua")
    datos.setdefault("fecha_precision",
                     "dia" if datos.get("fecha_evento") else "desconocida")
    personas = _validar_personas(payload["personas"]) if "personas" in payload else None

    publicar = bool(payload.get("publicar"))
    if publicar:
        if "eventos.publicar" not in (cuenta["permisos"] or []):
            raise HTTPException(403, "Falta el permiso eventos.publicar")
        if datos.get("lat") is None or datos.get("lon") is None:
            raise HTTPException(422, "Para publicar hace falta ubicación (lat/lon)")

    columnas = list(CAMPOS_EVENTO)
    valores = {c: datos.get(c) for c in columnas}
    valores.update({
        "origen_id": secrets.token_hex(16),
        "publicar": publicar,
        "capturado_por": cuenta["id"],
    })
    fila = query(f"""
        insert into public.eventos
          (origen, origen_id, capturado_por, geocode_status, geocode_fuente,
           publicado_en, {', '.join(columnas)})
        values
          ('manual', %(origen_id)s, %(capturado_por)s,
           case when %(publicar)s then 'revisado' else 'pendiente' end,
           'manual',
           case when %(publicar)s then now() end,
           {', '.join(f'%({c})s' for c in columnas)})
        returning id
    """, valores)[0]

    if publicar:
        execute("""
            insert into public.qa_reviews
              (evento_id, usuario, decision, lat_nueva, lon_nueva, comentario)
            values (%s, %s, 'aprobado', %s, %s, 'Alta desde el formulario')
        """, (fila["id"], cuenta["usuario"], datos["lat"], datos["lon"]))

    if personas is not None:
        _guardar_personas(fila["id"], personas)
        _sincronizar_legado(fila["id"])

    auth.registrar_bitacora(
        cuenta, "crear", "evento", fila["id"],
        despues={**datos, "publicar": publicar,
                 **({"personas": personas} if personas is not None else {})},
        request=request)
    cache.clear()
    return {"ok": True, "id": fila["id"], "publicado": publicar,
            "dentro_nicaragua": dentro_de_nicaragua(datos.get("lat"), datos.get("lon"))}


@router.put("/eventos/{evento_id}")
def editar_evento(evento_id: int, payload: Annotated[dict, Body()], request: Request,
                  cuenta: Annotated[dict, Depends(auth.requiere("eventos.editar"))]
                  ) -> dict[str, Any]:
    antes = _evento(evento_id)
    datos = _validar_evento(payload)
    if not datos and "personas" not in payload:
        raise HTTPException(422, "No hay campos que actualizar")
    if "fecha_evento" in datos and datos["fecha_evento"] and not (
            payload.get("fecha_precision") or antes.get("fecha_precision")):
        datos["fecha_precision"] = "dia"

    if datos:
        sets = ", ".join(f"{c} = %({c})s" for c in datos)
        query(f"update public.eventos set {sets}, updated_at = now() where id = %(id)s returning id",
              {**datos, "id": evento_id})

    personas_antes = personas = None
    if "personas" in payload:
        personas_antes = _personas_de(evento_id)
        personas = _validar_personas(payload["personas"])
        execute("delete from public.evento_personas where evento_id = %s", (evento_id,))
        _guardar_personas(evento_id, personas)
        _sincronizar_legado(evento_id)

    a, d = _diff(antes, {**antes, **datos}, list(datos))
    if personas is not None:
        a["personas"] = personas_antes
        d["personas"] = personas
    auth.registrar_bitacora(cuenta, "editar", "evento", evento_id,
                            antes=a, despues=d, request=request)
    cache.clear()
    return {"ok": True, "id": evento_id, "cambiados": list(datos),
            "dentro_nicaragua": dentro_de_nicaragua(
                datos.get("lat", antes["lat"]), datos.get("lon", antes["lon"]))}


@router.delete("/eventos/{evento_id}")
def eliminar_evento(evento_id: int, request: Request,
                    cuenta: Annotated[dict, Depends(auth.requiere("eventos.eliminar"))]
                    ) -> dict[str, Any]:
    ev = _evento(evento_id)
    execute("update public.eventos set eliminado_en = now(), updated_at = now() where id = %s",
            (evento_id,))
    auth.registrar_bitacora(cuenta, "eliminar", "evento", evento_id,
                            antes=ev, request=request)
    cache.clear()
    return {"ok": True, "id": evento_id, "eliminado": True}


@router.post("/eventos/{evento_id}/restaurar")
def restaurar_evento(evento_id: int, request: Request,
                     cuenta: Annotated[dict, Depends(auth.requiere("eventos.eliminar"))]
                     ) -> dict[str, Any]:
    ev = _evento(evento_id, incluir_eliminados=True)
    if not ev["eliminado_en"]:
        raise HTTPException(409, "El hecho no está eliminado")
    execute("update public.eventos set eliminado_en = null, updated_at = now() where id = %s",
            (evento_id,))
    auth.registrar_bitacora(cuenta, "restaurar", "evento", evento_id,
                            despues={"eliminado_en": None}, request=request)
    cache.clear()
    return {"ok": True, "id": evento_id, "restaurado": True}


@router.post("/eventos/{evento_id}/publicar")
def publicar_evento(evento_id: int, request: Request,
                    cuenta: Annotated[dict, Depends(auth.requiere("eventos.publicar"))]
                    ) -> dict[str, Any]:
    ev = _evento(evento_id)
    if ev["lat"] is None or ev["lon"] is None:
        raise HTTPException(422, "El hecho no tiene ubicación; reubícalo antes de publicar")
    execute("""
        update public.eventos
        set geocode_status = 'revisado', publicado_en = coalesce(publicado_en, now()),
            updated_at = now()
        where id = %s
    """, (evento_id,))
    execute("""
        insert into public.qa_reviews
          (evento_id, usuario, decision, lat_anterior, lon_anterior,
           lat_nueva, lon_nueva, comentario)
        values (%s, %s, 'aprobado', %s, %s, %s, %s, 'Publicado desde el portal')
    """, (evento_id, cuenta["usuario"], ev["lat"], ev["lon"], ev["lat"], ev["lon"]))
    auth.registrar_bitacora(cuenta, "publicar", "evento", evento_id,
                            antes={"geocode_status": ev["geocode_status"]},
                            despues={"geocode_status": "revisado"}, request=request)
    cache.clear()
    return {"ok": True, "id": evento_id, "estado": "revisado"}


# ---------------------------------------------------------------------------
# Continuidad: revertir o cerrar una fusión
# ---------------------------------------------------------------------------
CAMPOS_REVERTIBLES = {
    "tipo_suceso", "subtipo", "gravedad", "fecha_evento", "fecha_precision",
    "direccion_texto", "departamento", "municipio", "barrio", "lat", "lon",
    "geocode_status", "geocode_fuente", "geocode_precision", "geocode_score",
    "victimas", "muertes", "heridos", "detalle",
}


def _historial(evento_id: int, historial_id: int) -> dict:
    filas = query("""
        select * from public.evento_historial
        where id = %s and evento_id = %s
    """, (historial_id, evento_id))
    if not filas:
        raise HTTPException(404, "Fusión no encontrada")
    return filas[0]


@router.post("/eventos/{evento_id}/historial/{historial_id}/revertir")
def revertir_fusion(evento_id: int, historial_id: int, request: Request,
                    cuenta: Annotated[dict, Depends(auth.requiere("eventos.editar"))]
                    ) -> dict[str, Any]:
    h = _historial(evento_id, historial_id)
    if h["estado"] == "revertido":
        raise HTTPException(409, "Esa fusión ya fue revertida")

    antes = {k: v for k, v in (h["campos_antes"] or {}).items()
             if k in CAMPOS_REVERTIBLES}
    if antes:
        sets = ", ".join(f"{k} = %({k})s" for k in antes)
        execute(f"update public.eventos set {sets}, updated_at = now() "
                f"where id = %(id)s", {**antes, "id": evento_id})

    medios = [int(m) for m in ((h["campos_despues"] or {}).get("medios_ids") or [])]
    if medios:
        rutas = query("select storage_path from public.evento_medios "
                      "where id = any(%s)", (medios,))
        execute("delete from public.evento_medios where id = any(%s)", (medios,))
        for r in rutas:
            if r["storage_path"]:
                try:
                    storage.borrar(r["storage_path"])
                except Exception:  # noqa: BLE001
                    pass

    if h["articulo_id"]:
        execute("""
            update public.articulos
            set evento_id = null, estado = 'descartado',
                meta = meta || '{"motivo":"fusion revertida"}'::jsonb
            where id = %s
        """, (h["articulo_id"],))

    execute("""
        update public.evento_historial
        set estado = 'revertido', revertido_en = now(), revisado = true
        where id = %s
    """, (historial_id,))
    auth.registrar_bitacora(cuenta, "revertir_fusion", "evento", evento_id,
                            antes=h["campos_despues"], despues=antes, request=request)
    cache.clear()
    return {"ok": True, "evento_id": evento_id, "historial_id": historial_id}


@router.post("/eventos/{evento_id}/historial/{historial_id}/revisar")
def revisar_fusion(evento_id: int, historial_id: int, request: Request,
                   cuenta: Annotated[dict, Depends(auth.requiere("eventos.editar"))]
                   ) -> dict[str, Any]:
    _historial(evento_id, historial_id)
    execute("update public.evento_historial set revisado = true where id = %s",
            (historial_id,))
    auth.registrar_bitacora(cuenta, "revisar_fusion", "evento", evento_id,
                            despues={"historial_id": historial_id}, request=request)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Fotos de un evento
# ---------------------------------------------------------------------------
def _mime_por_magic(datos: bytes) -> str | None:
    if datos[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if datos[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        return "image/webp"
    if datos[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def _procesar_imagen(datos: bytes) -> tuple[bytes, str, str]:
    """Valida por magic bytes y recomprime. Devuelve (bytes, mime, hash)."""
    if not _mime_por_magic(datos):
        raise HTTPException(422, "El archivo no es una imagen válida (JPEG, PNG, WebP o GIF)")
    try:
        opt = optimizar(datos, max_px=1600, quality=80)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(422, f"No se pudo procesar la imagen: {exc}") from exc
    return opt.data, opt.mime, hashlib.sha256(opt.data).hexdigest()


@router.post("/eventos/{evento_id}/medios")
async def subir_medio(
    evento_id: int,
    request: Request,
    archivo: Annotated[UploadFile, File()],
    cuenta: Annotated[dict, Depends(auth.requiere("eventos.editar"))],
    descripcion: Annotated[str, Form()] = "",
    creditos: Annotated[str, Form()] = "",
) -> dict[str, Any]:
    ev = _evento(evento_id)
    max_fotos = int(_ajuste("fotos.max_interno", 10))
    n = query("select count(*) as n from public.evento_medios where evento_id = %s",
              (evento_id,))[0]["n"]
    if n >= max_fotos:
        raise HTTPException(422, f"El hecho ya tiene {n} fotos (máximo {max_fotos})")

    datos = await archivo.read()
    max_bytes = int(_ajuste("fotos.max_bytes", 4_194_304))
    if len(datos) > max_bytes:
        raise HTTPException(413, f"La imagen supera {max_bytes // 1024 // 1024} MB")
    if not datos:
        raise HTTPException(422, "El archivo está vacío")

    contenido, mime, hash_ = await run_in_threadpool(_procesar_imagen, datos)
    path = f"eventos/{evento_id}/{secrets.token_hex(8)}{extension_para(mime)}"
    await run_in_threadpool(storage.subir, path, contenido, mime)

    orden = query("select coalesce(max(orden), 0) + 1 as n from public.evento_medios "
                  "where evento_id = %s", (evento_id,))[0]["n"]
    fila = query("""
        insert into public.evento_medios
          (evento_id, origen_id, orden, storage_path, tipo, mime, bytes, hash,
           descripcion, creditos)
        values (%s, %s, %s, %s, 'imagen', %s, %s, %s, %s, %s)
        returning id
    """, (evento_id, f"form:{secrets.token_hex(8)}", orden, path, mime,
          len(contenido), hash_, descripcion or None, creditos or None))[0]

    auth.registrar_bitacora(cuenta, "subir_foto", "medio", fila["id"],
                            despues={"evento_id": evento_id, "storage_path": path,
                                     "bytes": len(contenido)}, request=request)
    cache.clear()
    return {"ok": True, "id": fila["id"], "url": f"/media/{fila['id']}",
            "bytes": len(contenido), "mime": mime}


@router.delete("/eventos/{evento_id}/medios/{media_id}")
def borrar_medio(evento_id: int, media_id: int, request: Request,
                 cuenta: Annotated[dict, Depends(auth.requiere("eventos.editar"))]
                 ) -> dict[str, Any]:
    filas = query("""
        select id, storage_path, mime, bytes from public.evento_medios
        where id = %s and evento_id = %s
    """, (media_id, evento_id))
    if not filas:
        raise HTTPException(404, "Foto no encontrada")
    medio = filas[0]
    execute("delete from public.evento_medios where id = %s", (media_id,))
    if medio["storage_path"]:
        try:
            storage.borrar(medio["storage_path"])
        except Exception:  # noqa: BLE001 - el objeto huérfano no debe romper el borrado
            pass
    auth.registrar_bitacora(cuenta, "borrar_foto", "medio", media_id,
                            antes=medio, request=request)
    cache.clear()
    return {"ok": True, "id": media_id, "borrado": True}


# ---------------------------------------------------------------------------
# Cuentas y permisos
# ---------------------------------------------------------------------------
@router.get("/cuentas")
def listar_cuentas(cuenta: Annotated[dict, Depends(auth.requiere("usuarios.gestionar"))]
                  ) -> dict[str, Any]:
    filas = query("""
        select id, usuario, nombre, permisos, activo, debe_cambiar_password,
               ultimo_acceso, created_at
        from public.cuentas order by id
    """)
    return {
        "cuentas": filas,
        "permisos": [{"clave": k, "descripcion": v} for k, v in auth.PERMISOS.items()],
        "roles": auth.ROLES,
    }


@router.post("/cuentas")
def crear_cuenta(payload: Annotated[dict, Body()], request: Request,
                 cuenta: Annotated[dict, Depends(auth.requiere("usuarios.gestionar"))]
                 ) -> dict[str, Any]:
    usuario = (payload.get("usuario") or "").strip().lower()
    if not USUARIO_RE.fullmatch(usuario):
        raise HTTPException(422, "Usuario inválido: 3-40 caracteres a-z, 0-9, punto, guion o guion bajo")
    if query("select 1 from public.cuentas where usuario = %s", (usuario,)):
        raise HTTPException(409, "Ese usuario ya existe")
    nombre = _texto(payload.get("nombre") or usuario, "nombre", 120) or usuario
    permisos = _permisos(payload.get("permisos"))
    temporal = payload.get("password") or secrets.token_urlsafe(9)
    if len(temporal) < 8:
        raise HTTPException(422, "La contraseña debe tener al menos 8 caracteres")
    fila = query("""
        insert into public.cuentas
          (usuario, nombre, hash_password, permisos, debe_cambiar_password)
        values (%s, %s, %s, %s, true) returning id
    """, (usuario, nombre, auth.hash_password(temporal), permisos))[0]
    auth.registrar_bitacora(cuenta, "crear", "cuenta", fila["id"],
                            despues={"usuario": usuario, "nombre": nombre,
                                     "permisos": permisos}, request=request)
    return {"ok": True, "id": fila["id"], "password_temporal": temporal}


@router.put("/cuentas/{cuenta_id}")
def actualizar_cuenta(cuenta_id: int, payload: Annotated[dict, Body()], request: Request,
                      cuenta: Annotated[dict, Depends(auth.requiere("usuarios.gestionar"))]
                      ) -> dict[str, Any]:
    filas = query("select id, usuario, nombre, permisos, activo from public.cuentas "
                  "where id = %s", (cuenta_id,))
    if not filas:
        raise HTTPException(404, "Cuenta no encontrada")
    antes = filas[0]
    nombre = _texto(payload.get("nombre", antes["nombre"]), "nombre", 120) or antes["nombre"]
    permisos = (_permisos(payload["permisos"]) if "permisos" in payload
                else antes["permisos"])
    activo = bool(payload.get("activo", antes["activo"]))
    if cuenta_id == cuenta["id"]:
        if not activo:
            raise HTTPException(400, "No puedes desactivar tu propia cuenta")
        if "usuarios.gestionar" not in permisos:
            raise HTTPException(400, "No puedes quitarte el permiso usuarios.gestionar")
    execute("""
        update public.cuentas set nombre = %s, permisos = %s, activo = %s
        where id = %s
    """, (nombre, permisos, activo, cuenta_id))
    if not activo:
        execute("delete from public.sesiones where cuenta_id = %s", (cuenta_id,))
    auth.registrar_bitacora(cuenta, "editar", "cuenta", cuenta_id,
                            antes=antes, despues={"nombre": nombre, "permisos": permisos,
                                                  "activo": activo}, request=request)
    return {"ok": True, "id": cuenta_id}


@router.post("/cuentas/{cuenta_id}/password")
def resetear_password(cuenta_id: int, payload: Annotated[dict, Body()], request: Request,
                      cuenta: Annotated[dict, Depends(auth.requiere("usuarios.gestionar"))]
                      ) -> dict[str, Any]:
    if cuenta_id == cuenta["id"]:
        raise HTTPException(400, "Para tu propia cuenta usa «Mi cuenta → Cambiar contraseña»")
    if not query("select 1 from public.cuentas where id = %s", (cuenta_id,)):
        raise HTTPException(404, "Cuenta no encontrada")
    temporal = payload.get("password") or secrets.token_urlsafe(9)
    if len(temporal) < 8:
        raise HTTPException(422, "La contraseña debe tener al menos 8 caracteres")
    execute("""
        update public.cuentas
        set hash_password = %s, debe_cambiar_password = true
        where id = %s
    """, (auth.hash_password(temporal), cuenta_id))
    execute("delete from public.sesiones where cuenta_id = %s", (cuenta_id,))
    auth.registrar_bitacora(cuenta, "reset_password", "cuenta", cuenta_id, request=request)
    return {"ok": True, "password_temporal": temporal}


# ---------------------------------------------------------------------------
# Bitácora
# ---------------------------------------------------------------------------
@router.get("/bitacora")
def ver_bitacora(
    cuenta: Annotated[dict, Depends(auth.requiere("bitacora.ver"))],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    entidad: str | None = None,
    entidad_id: str | None = None,
) -> dict[str, Any]:
    where, params = ["1 = 1"], []
    if entidad:
        where.append("b.entidad = %s")
        params.append(entidad)
    if entidad_id:
        where.append("b.entidad_id = %s")
        params.append(entidad_id)
    filtro = " and ".join(where)
    filas = query(f"""
        select b.id, b.usuario, b.accion, b.entidad, b.entidad_id,
               b.datos_antes, b.datos_despues, b.ip, b.created_at,
               c.nombre as cuenta_nombre
        from public.bitacora b
        left join public.cuentas c on c.id = b.cuenta_id
        where {filtro}
        order by b.id desc limit %s offset %s
    """, (*params, limit, offset))
    total = query(f"select count(*) as n from public.bitacora b where {filtro}", tuple(params))[0]["n"]
    return {"total": total, "filas": filas}


# ---------------------------------------------------------------------------
# Ajustes
# ---------------------------------------------------------------------------
VALIDADORES_AJUSTE = {
    "fotos.max_interno": lambda v: _entero(v, "fotos.max_interno", 1, 50),
    "fotos.max_publico": lambda v: _entero(v, "fotos.max_publico", 1, 10),
    "fotos.max_bytes": lambda v: _entero(v, "fotos.max_bytes", 100_000, 4_194_304),
    "reportes.requiere_contacto": bool,
    "reportes.captcha": lambda v: v if v in ("auto", "on", "off") else
    (_ for _ in ()).throw(HTTPException(422, "reportes.captcha debe ser auto, on u off")),
}


@router.get("/ajustes")
def ver_ajustes(cuenta: Annotated[dict, Depends(auth.requiere("eventos.ver"))]
                ) -> dict[str, Any]:
    filas = query("select clave, valor, descripcion, updated_at from public.ajustes order by clave")
    return {"ajustes": filas}


@router.put("/ajustes/{clave}")
def cambiar_ajuste(clave: str, payload: Annotated[dict, Body()], request: Request,
                   cuenta: Annotated[dict, Depends(auth.requiere("ajustes.gestionar"))]
                   ) -> dict[str, Any]:
    validador = VALIDADORES_AJUSTE.get(clave)
    if not validador:
        raise HTTPException(404, "Ajuste desconocido")
    valor = validador(payload.get("valor"))
    antes = query("select valor from public.ajustes where clave = %s", (clave,))
    execute("update public.ajustes set valor = %s::jsonb where clave = %s",
            (json.dumps(valor), clave))
    auth.registrar_bitacora(cuenta, "editar", "ajuste", clave,
                            antes=antes[0]["valor"] if antes else None,
                            despues=valor, request=request)
    return {"ok": True, "clave": clave, "valor": valor}


# ---------------------------------------------------------------------------
# Ingesta de noticias lanzada desde el geoportal
# ---------------------------------------------------------------------------
LOGS = Path('/tmp/geoderecho-logs') if os.environ.get('VERCEL') else (ROOT / "logs")
try:
    LOGS.mkdir(parents=True, exist_ok=True)
except OSError:
    pass


def _fecha_arg(valor: Any, campo: str) -> str | None:
    if valor in (None, ""):
        return None
    try:
        return date.fromisoformat(str(valor)).isoformat()
    except ValueError as exc:
        raise HTTPException(422, f"{campo} debe ser YYYY-MM-DD") from exc


def _proceso_vivo(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        salida = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                                capture_output=True, text=True, timeout=10)
        return str(pid) in (salida.stdout or "")
    except Exception:  # noqa: BLE001
        return False


def _resumen_salida(texto: str) -> dict:
    claves = {"hechos creados": "hecho", "fusionados": "fusionado",
              "sin evento": "sin_evento", "duplicados": "duplicado",
              "errores": "error", "fotos subidas": "fotos"}
    resumen: dict[str, int] = {}
    for linea in texto.splitlines():
        m = re.match(r"\s*(.+?)\s*:\s*(\d+)\s*$", linea)
        if m and m.group(1) in claves:
            resumen[claves[m.group(1)]] = int(m.group(2))
    return resumen


def _vigilar(job_id: int, proceso: subprocess.Popen, log_path) -> None:
    codigo = proceso.wait()
    try:
        salida = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        salida = ""
    try:
        execute("""
            update public.ingesta_trabajos
            set estado = %s, fin = now(), resumen = %s::jsonb
            where id = %s and estado = 'corriendo'
        """, ("ok" if codigo == 0 else "error",
              json.dumps(_resumen_salida(salida)), job_id))
    except Exception:  # noqa: BLE001 - el servidor pudo cerrarse mientras corría
        pass


@router.post("/ingesta")
def iniciar_ingesta(payload: Annotated[dict, Body()], request: Request,
                    cuenta: Annotated[dict, Depends(auth.requiere("ingesta.ejecutar"))]
                    ) -> dict[str, Any]:
    if query("select 1 from public.ingesta_trabajos "
             "where estado in ('pendiente', 'corriendo') limit 1"):
        raise HTTPException(409, "Ya hay una ingesta en curso")

    desde = _fecha_arg(payload.get("desde"), "desde")
    hasta = _fecha_arg(payload.get("hasta"), "hasta")
    if hasta and not desde:
        raise HTTPException(422, "Indica la fecha inicial si usas la final")
    limite = _entero(payload.get("limite"), "limite", 0, 100_000)
    horas = _entero(payload.get("horas") or 48, "horas", 1, 24 * 365)
    reprocesar = bool(payload.get("reprocesar"))
    dry_run = bool(payload.get("dry_run"))

    args = [sys.executable, "-m", "pipeline.cli", "run"]
    if desde:
        args += ["--desde", desde]
        if hasta:
            args += ["--hasta", hasta]
        if limite:
            args += ["--limite", str(limite)]
    else:
        args += ["--horas", str(horas)]
        if limite is not None:
            args += ["--limite", str(limite)]
    if reprocesar:
        args += ["--reprocesar"]
    if dry_run:
        args += ["--dry-run"]

    fila = query("""
        insert into public.ingesta_trabajos
          (estado, desde, hasta, horas, limite, reprocesar, dry_run, creado_por)
        values ('corriendo', %s::date, %s::date, %s, %s, %s, %s, %s)
        returning id
    """, (desde, hasta, horas if not desde else None, limite, reprocesar,
          dry_run, cuenta["id"]))[0]
    job_id = fila["id"]
    log_path = LOGS / f"ingesta_{job_id}.log"
    entorno = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    with open(log_path, "w", encoding="utf-8") as log:
        proceso = subprocess.Popen(args, cwd=str(ROOT), stdout=log,
                                   stderr=subprocess.STDOUT, env=entorno,
                                   creationflags=flags)
    execute("update public.ingesta_trabajos set pid = %s where id = %s",
            (proceso.pid, job_id))
    threading.Thread(target=_vigilar, args=(job_id, proceso, log_path),
                     daemon=True).start()
    auth.registrar_bitacora(cuenta, "iniciar_ingesta", "ingesta", job_id,
                            despues={"desde": desde, "hasta": hasta,
                                     "limite": limite, "dry_run": dry_run},
                            request=request)
    return {"ok": True, "id": job_id}


@router.get("/ingesta")
def listar_ingesta(
    cuenta: Annotated[dict, Depends(auth.requiere("ingesta.ejecutar"))],
) -> dict[str, Any]:
    filas = query("""
        select t.id, t.estado, t.desde, t.hasta, t.horas, t.limite, t.reprocesar,
               t.dry_run, t.inicio, t.fin, t.resumen, c.nombre as creado_por
        from public.ingesta_trabajos t
        left join public.cuentas c on c.id = t.creado_por
        order by t.id desc limit 20
    """)
    return {"trabajos": filas}


@router.get("/ingesta/{job_id}")
def ver_ingesta(job_id: int,
                cuenta: Annotated[dict, Depends(auth.requiere("ingesta.ejecutar"))]
                ) -> dict[str, Any]:
    filas = query("""
        select t.*, c.nombre as creado_por_nombre
        from public.ingesta_trabajos t
        left join public.cuentas c on c.id = t.creado_por
        where t.id = %s
    """, (job_id,))
    if not filas:
        raise HTTPException(404, "Ingesta no encontrada")
    fila = filas[0]
    try:
        salida = (LOGS / f"ingesta_{job_id}.log").read_text(
            encoding="utf-8", errors="replace")[-12000:]
    except OSError:
        salida = ""

    # Si el servidor se reinició, el hilo vigía pudo perderse: reconciliar.
    if fila["estado"] == "corriendo" and not _proceso_vivo(fila["pid"]):
        estado = "ok" if ("=== Resumen ===" in salida and "Traceback" not in salida) else "error"
        resumen = _resumen_salida(salida)
        execute("""
            update public.ingesta_trabajos
            set estado = %s, fin = now(), resumen = %s::jsonb
            where id = %s and estado = 'corriendo'
        """, (estado, json.dumps(resumen), job_id))
        fila.update({"estado": estado, "resumen": resumen})
    return {**fila, "salida": salida}


@router.post("/ingesta/{job_id}/cancelar")
def cancelar_ingesta(job_id: int, request: Request,
                     cuenta: Annotated[dict, Depends(auth.requiere("ingesta.ejecutar"))]
                     ) -> dict[str, Any]:
    filas = query("select id, estado, pid from public.ingesta_trabajos where id = %s",
                  (job_id,))
    if not filas:
        raise HTTPException(404, "Ingesta no encontrada")
    fila = filas[0]
    if fila["estado"] != "corriendo":
        raise HTTPException(409, "Esa ingesta ya terminó")
    if fila["pid"]:
        subprocess.run(["taskkill", "/PID", str(fila["pid"]), "/T", "/F"],
                       capture_output=True, text=True)
    execute("update public.ingesta_trabajos set estado = 'cancelado', fin = now() "
            "where id = %s and estado = 'corriendo'", (job_id,))
    auth.registrar_bitacora(cuenta, "cancelar_ingesta", "ingesta", job_id,
                            request=request)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Moderación de reportes públicos
# ---------------------------------------------------------------------------
@router.get("/reportes")
def listar_reportes(
    cuenta: Annotated[dict, Depends(auth.requiere("reportes.moderar"))],
    estado: str = "pendiente",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    filas = query("""
        select r.*, e.titulo as evento_titulo, c.nombre as revisor
        from public.reportes_publicos r
        left join public.eventos e on e.id = r.evento_id
        left join public.cuentas c on c.id = r.revisado_por
        where (%s = '' or r.estado = %s)
        order by r.id desc limit %s offset %s
    """, (estado, estado, limit, offset))
    conteos = query("""
        select estado, count(*) as n from public.reportes_publicos group by 1
    """)
    return {"filas": filas, "conteos": {r["estado"]: r["n"] for r in conteos}}


@router.get("/reportes/{reporte_id}/foto/{indice}")
def foto_reporte(
    reporte_id: int,
    indice: int,
    cuenta: Annotated[dict, Depends(auth.requiere("reportes.moderar"))],
) -> Response:
    filas = query("select fotos from public.reportes_publicos where id = %s", (reporte_id,))
    if not filas:
        raise HTTPException(404, "Reporte no encontrado")
    fotos = filas[0]["fotos"] or []
    if indice < 0 or indice >= len(fotos):
        raise HTTPException(404, "Foto no encontrada")
    foto = fotos[indice]
    try:
        data = storage.descargar(foto["storage_path"])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"No se pudo leer la foto: {exc}") from exc
    return Response(content=data, media_type=foto.get("mime") or "image/webp",
                    headers={"Cache-Control": "private, max-age=86400"})


@router.get("/eventos-eliminados")
def eventos_eliminados(
    cuenta: Annotated[dict, Depends(auth.requiere("eventos.eliminar"))],
) -> dict[str, Any]:
    filas = query("""
        select e.id, e.titulo, e.tipo_suceso, e.fecha_evento, e.direccion_texto,
               e.municipio, e.departamento, e.eliminado_en,
               (select count(*) from public.evento_medios m where m.evento_id = e.id) as n_fotos
        from public.eventos e
        where e.eliminado_en is not null
        order by e.eliminado_en desc limit 200
    """)
    return {"filas": filas}


@router.post("/reportes/{reporte_id}/aprobar")
def aprobar_reporte(reporte_id: int, payload: Annotated[dict, Body()], request: Request,
                    cuenta: Annotated[dict, Depends(auth.requiere("reportes.moderar"))]
                    ) -> dict[str, Any]:
    filas = query("select * from public.reportes_publicos where id = %s", (reporte_id,))
    if not filas:
        raise HTTPException(404, "Reporte no encontrado")
    rep = filas[0]
    if rep["estado"] != "pendiente":
        raise HTTPException(409, f"El reporte ya está {rep['estado']}")

    datos = {
        "titulo": payload.get("titulo", rep["titulo"]),
        "tipo_suceso": payload.get("tipo_suceso", rep["tipo_suceso"]),
        "fecha_evento": payload.get("fecha_evento", rep["fecha_evento"]),
        "detalle": payload.get("detalle", rep["detalle"]),
        "direccion_texto": payload.get("direccion_texto", rep["direccion_texto"]),
        "departamento": payload.get("departamento", rep["departamento"]),
        "municipio": payload.get("municipio", rep["municipio"]),
        "barrio": payload.get("barrio", rep["barrio"]),
        "lat": payload.get("lat", rep["lat"]),
        "lon": payload.get("lon", rep["lon"]),
        "victimas": payload.get("victimas"),
        "muertes": payload.get("muertes"),
        "heridos": payload.get("heridos"),
        "fuente_url": payload.get("fuente_url"),
    }
    normal = _validar_evento(datos)
    normal.setdefault("pais", "Nicaragua")
    normal.setdefault("fecha_precision",
                      "dia" if normal.get("fecha_evento") else "desconocida")
    tiene_punto = normal.get("lat") is not None and normal.get("lon") is not None

    if query("select 1 from public.eventos where origen = 'publico' and origen_id = %s",
             (f"reporte:{reporte_id}",)):
        raise HTTPException(409, "Ya existe un hecho creado desde este reporte")

    columnas = list(CAMPOS_EVENTO)
    valores = {c: normal.get(c) for c in columnas}
    valores.update({
        "origen_id": f"reporte:{reporte_id}",
        "capturado_por": cuenta["id"],
        "tiene_punto": tiene_punto,
    })
    ev = query(f"""
        insert into public.eventos
          (origen, origen_id, capturado_por, geocode_status, geocode_fuente,
           publicado_en, {', '.join(columnas)})
        values
          ('publico', %(origen_id)s, %(capturado_por)s,
           case when %(tiene_punto)s then 'revisado' else 'pendiente' end,
           'manual',
           case when %(tiene_punto)s then now() end,
           {', '.join(f'%({c})s' for c in columnas)})
        returning id
    """, valores)[0]

    marca = query("""
        update public.reportes_publicos
        set estado = 'aprobado', evento_id = %s, revisado_por = %s, revisado_en = now()
        where id = %s and estado = 'pendiente'
        returning id
    """, (ev["id"], cuenta["id"], reporte_id))
    if not marca:
        execute("delete from public.eventos where id = %s", (ev["id"],))
        raise HTTPException(409, "El reporte cambió de estado mientras se aprobaba")

    for i, foto in enumerate(rep["fotos"] or []):
        execute("""
            insert into public.evento_medios
              (evento_id, origen_id, orden, storage_path, tipo, mime, bytes, hash,
               descripcion)
            values (%s, %s, %s, %s, 'imagen', %s, %s, %s, 'Reporte público')
            on conflict (evento_id, origen_id) do nothing
        """, (ev["id"], f"reporte:{reporte_id}:{i}", i + 1,
              foto.get("storage_path"), foto.get("mime"), foto.get("bytes"),
              foto.get("hash")))

    auth.registrar_bitacora(cuenta, "aprobar", "reporte", reporte_id,
                            antes={"estado": "pendiente"},
                            despues={"estado": "aprobado", "evento_id": ev["id"]},
                            request=request)
    cache.clear()
    return {"ok": True, "reporte_id": reporte_id, "evento_id": ev["id"],
            "publicado": tiene_punto}


@router.post("/reportes/{reporte_id}/rechazar")
def rechazar_reporte(reporte_id: int, payload: Annotated[dict, Body()], request: Request,
                     cuenta: Annotated[dict, Depends(auth.requiere("reportes.moderar"))]
                     ) -> dict[str, Any]:
    motivo = _texto(payload.get("motivo"), "motivo", 500)
    if not motivo:
        raise HTTPException(422, "Indica el motivo del rechazo")
    filas = query("""
        update public.reportes_publicos
        set estado = 'rechazado', motivo = %s, revisado_por = %s, revisado_en = now()
        where id = %s and estado = 'pendiente'
        returning id
    """, (motivo, cuenta["id"], reporte_id))
    if not filas:
        raise HTTPException(409, "El reporte no existe o ya fue revisado")
    auth.registrar_bitacora(cuenta, "rechazar", "reporte", reporte_id,
                            despues={"motivo": motivo}, request=request)
    return {"ok": True, "reporte_id": reporte_id}


# ---------------------------------------------------------------------------
# Utilidad para el formulario público
# ---------------------------------------------------------------------------
def captcha_activo() -> bool:
    modo = _ajuste("reportes.captcha", "auto")
    if modo == "off":
        return False
    if modo == "on":
        return True
    return bool(TURNSTILE_SITE_KEY and TURNSTILE_SECRET_KEY)



