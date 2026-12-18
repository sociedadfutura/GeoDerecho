"""
API pública: formulario de reportes ciudadanos.

No expone datos de la base: solo recibe un reporte y lo deja en
`reportes_publicos` para moderación. Todas las salidas son genéricas.
"""
from __future__ import annotations

import hashlib
import json
import secrets
from typing import Annotated, Any

import requests
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool

from pipeline.media import extension_para
from portal import storage
from portal.api_gestion import (_ajuste, _decimal, _fecha, _mime_por_magic,
                                _texto, captcha_activo)
from portal.config import SECRET, TURNSTILE_SECRET_KEY, TURNSTILE_SITE_KEY
from portal.constantes import TIPOS
from portal.db import execute, query

router = APIRouter(prefix="/api", tags=["público"])


@router.get("/publico/catalogos")
def catalogos_publicos() -> dict[str, Any]:
    deptos = query("""
        select departamento,
               array_agg(distinct municipio order by municipio)
                 filter (where municipio is not null) as municipios
        from public.eventos
        where departamento is not null
        group by departamento order by departamento
    """)
    return {
        "tipos": [{"valor": k, "etiqueta": v} for k, v in TIPOS.items()],
        "departamentos": [{"nombre": r["departamento"], "municipios": r["municipios"] or []}
                          for r in deptos],
        "captcha_site_key": TURNSTILE_SITE_KEY if captcha_activo() else None,
        "max_fotos": int(_ajuste("fotos.max_publico", 3)),
        "max_bytes": int(_ajuste("fotos.max_bytes", 4_194_304)),
        "requiere_contacto": bool(_ajuste("reportes.requiere_contacto", False)),
    }


def _ip_hash(request: Request) -> str:
    ip = request.client.host if request.client else "desconocida"
    return hashlib.sha256(f"{ip}|{SECRET[:16]}".encode()).hexdigest()[:32]


def _verificar_captcha(token: str, request: Request) -> None:
    if not captcha_activo():
        return
    if not token:
        raise HTTPException(422, "Falta completar el captcha")
    if not TURNSTILE_SECRET_KEY:
        raise HTTPException(503, "El captcha está activado pero no hay clave secreta configurada")
    try:
        r = requests.post(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
            data={"secret": TURNSTILE_SECRET_KEY, "response": token,
                  "remoteip": request.client.host if request.client else ""},
            timeout=15,
        )
        ok = r.json().get("success", False)
    except requests.RequestException as exc:
        raise HTTPException(502, f"No se pudo verificar el captcha: {exc}") from exc
    if not ok:
        raise HTTPException(422, "Captcha no válido; inténtalo de nuevo")


@router.post("/publico/reportes")
async def crear_reporte(
    request: Request,
    detalle: Annotated[str, Form()] = "",
    titulo: Annotated[str, Form()] = "",
    tipo_suceso: Annotated[str, Form()] = "",
    fecha_evento: Annotated[str, Form()] = "",
    direccion_texto: Annotated[str, Form()] = "",
    departamento: Annotated[str, Form()] = "",
    municipio: Annotated[str, Form()] = "",
    barrio: Annotated[str, Form()] = "",
    lat: Annotated[str, Form()] = "",
    lon: Annotated[str, Form()] = "",
    contacto_nombre: Annotated[str, Form()] = "",
    contacto_email: Annotated[str, Form()] = "",
    contacto_telefono: Annotated[str, Form()] = "",
    captcha_token: Annotated[str, Form()] = "",
    sitio_web: Annotated[str, Form()] = "",  # honeypot: debe quedar vacío
    fotos: Annotated[list[UploadFile] | None, File()] = None,
) -> dict[str, Any]:
    # Trampa para bots: se responde igual que un envío correcto, sin guardar nada.
    if sitio_web.strip():
        return {"ok": True}

    ip_hash = _ip_hash(request)
    recientes = query("""
        select count(*) as n from public.reportes_publicos
        where ip_hash = %s and created_at > now() - interval '1 hour'
    """, (ip_hash,))[0]["n"]
    if recientes >= 8:
        raise HTTPException(429, "Demasiados envíos desde esta conexión. Intenta más tarde.")

    _verificar_captcha(captcha_token, request)

    detalle = _texto(detalle, "detalle", 5000) or ""
    if len(detalle) < 10:
        raise HTTPException(422, "Cuéntanos qué pasó (al menos 10 caracteres)")
    titulo = _texto(titulo, "titulo", 300)
    direccion_texto = _texto(direccion_texto, "direccion_texto", 500)
    departamento = _texto(departamento, "departamento", 120)
    municipio = _texto(municipio, "municipio", 120)
    barrio = _texto(barrio, "barrio", 160)
    tipo = tipo_suceso if tipo_suceso in TIPOS else None
    fecha = _fecha(fecha_evento)
    lat_n = _decimal(lat, "lat", -90, 90)
    lon_n = _decimal(lon, "lon", -180, 180)
    if (lat_n is None) != (lon_n is None):
        raise HTTPException(422, "El punto necesita latitud y longitud")
    if not direccion_texto and lat_n is None:
        raise HTTPException(422, "Indica una dirección o marca el punto en el mapa")

    contacto_nombre = _texto(contacto_nombre, "contacto_nombre", 160)
    contacto_email = _texto(contacto_email, "contacto_email", 200)
    contacto_telefono = _texto(contacto_telefono, "contacto_telefono", 60)
    if contacto_email and ("@" not in contacto_email or "." not in contacto_email.split("@")[-1]):
        raise HTTPException(422, "El correo de contacto no parece válido")
    if _ajuste("reportes.requiere_contacto", False) and not (
            contacto_nombre or contacto_email or contacto_telefono):
        raise HTTPException(422, "Este formulario pide un dato de contacto")

    max_fotos = int(_ajuste("fotos.max_publico", 3))
    max_bytes = int(_ajuste("fotos.max_bytes", 4_194_304))
    if fotos and len(fotos) > max_fotos:
        raise HTTPException(422, f"Puedes adjuntar hasta {max_fotos} fotos")

    proceso = await run_in_threadpool(_validar_fotos, fotos or [], max_bytes)

    fila = query("""
        insert into public.reportes_publicos
          (titulo, tipo_suceso, fecha_evento, detalle, direccion_texto,
           departamento, municipio, barrio, lat, lon,
           contacto_nombre, contacto_email, contacto_telefono, ip_hash, user_agent)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        returning id
    """, (titulo, tipo, fecha, detalle, direccion_texto, departamento, municipio,
          barrio, lat_n, lon_n, contacto_nombre, contacto_email, contacto_telefono,
          ip_hash, (request.headers.get("user-agent") or "")[:300]))[0]

    guardadas: list[dict[str, Any]] = []
    for i, (contenido, mime, hash_) in enumerate(proceso):
        path = f"reportes/{fila['id']}/{i + 1}{extension_para(mime)}"
        try:
            await run_in_threadpool(storage.subir, path, contenido, mime)
        except Exception:  # noqa: BLE001 - una foto fallida no invalida el reporte
            continue
        guardadas.append({"storage_path": path, "mime": mime,
                          "bytes": len(contenido), "hash": hash_})

    if guardadas:
        execute("update public.reportes_publicos set fotos = %s::jsonb where id = %s",
                (json.dumps(guardadas), fila["id"]))

    return {"ok": True, "folio": fila["id"]}


def _validar_fotos(fotos: list[UploadFile], max_bytes: int) -> list[tuple[bytes, str, str]]:
    """Se ejecuta fuera del event loop: valida y recomprime cada foto."""
    from pipeline.media import optimizar

    salida: list[tuple[bytes, str, str]] = []
    for foto in fotos:
        datos = foto.file.read()
        if not datos:
            continue
        if len(datos) > max_bytes:
            raise HTTPException(413, f"«{foto.filename}» supera "
                                    f"{max_bytes // 1024 // 1024} MB")
        if not _mime_por_magic(datos):
            raise HTTPException(422, f"«{foto.filename}» no es una imagen válida")
        try:
            opt = optimizar(datos, max_px=1600, quality=80)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(422, f"No se pudo procesar «{foto.filename}»: {exc}") from exc
        salida.append((opt.data, opt.mime, hashlib.sha256(opt.data).hexdigest()))
    return salida
