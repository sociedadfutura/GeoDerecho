"""
Autenticación propia del geoportal.

- Contraseñas con scrypt y sal aleatoria (nunca se guarda la contraseña).
- Sesión con token aleatorio en cookie httpOnly; en la base solo vive su hash.
- Bloqueo tras 5 fallos en 15 minutos, guardado en la base.
- Permisos como lista suelta por cuenta; los «roles» son combinaciones.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Callable

from fastapi import Depends, HTTPException, Request, Response

from portal.db import execute, query

COOKIE = "gd_sesion"
DURACION = timedelta(hours=24)
MAX_INTENTOS = 5
VENTANA = timedelta(minutes=15)

PERMISOS: dict[str, str] = {
    "eventos.ver": "Ver hechos en mapa, lista y ficha",
    "eventos.crear": "Capturar hechos nuevos",
    "eventos.editar": "Modificar hechos y sus fotos",
    "eventos.eliminar": "Eliminar hechos (borrado reversible)",
    "eventos.publicar": "Aprobar, reubicar y publicar",
    "eventos.ver_reservado": "Ver nombres y datos reservados",
    "reportes.moderar": "Aprobar o rechazar reportes públicos",
    "bitacora.ver": "Ver la bitácora de cambios",
    "usuarios.gestionar": "Gestionar cuentas, permisos y ajustes",
    "ajustes.gestionar": "Cambiar los ajustes del portal",
    "ingesta.ejecutar": "Lanzar y cancelar la ingesta de noticias",
}
TODOS = list(PERMISOS)

ROLES: dict[str, list[str]] = {
    "Administrador": TODOS,
    "Editor": ["eventos.ver", "eventos.crear", "eventos.editar", "eventos.ver_reservado"],
    "Revisor": ["eventos.ver", "eventos.editar", "eventos.publicar",
                "eventos.ver_reservado", "reportes.moderar"],
    "Solo lectura": ["eventos.ver"],
}


# ---------------------------------------------------------------------------
# Contraseñas
# ---------------------------------------------------------------------------
def hash_password(password: str) -> str:
    sal = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=sal, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${sal.hex()}${dk.hex()}"


def verificar_password(password: str, guardado: str) -> bool:
    try:
        algo, n, r, p, sal_hex, hash_hex = guardado.split("$")
        if algo != "scrypt":
            return False
        esperado = bytes.fromhex(hash_hex)
        dk = hashlib.scrypt(
            password.encode("utf-8"), salt=bytes.fromhex(sal_hex),
            n=int(n), r=int(r), p=int(p), dklen=len(esperado),
        )
        return hmac.compare_digest(dk, esperado)
    except (ValueError, TypeError):
        return False


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Sesiones
# ---------------------------------------------------------------------------
def crear_sesion(cuenta_id: int, request: Request, response: Response) -> str:
    token = secrets.token_urlsafe(32)
    execute("""
        insert into public.sesiones (cuenta_id, token_hash, expira, ip, user_agent)
        values (%s, %s, now() + interval '24 hours', %s, %s)
    """, (cuenta_id, hash_token(token),
          request.client.host if request.client else None,
          (request.headers.get("user-agent") or "")[:300]))
    response.set_cookie(
        COOKIE, token, httponly=True, samesite="lax", path="/",
        secure=request.url.scheme == "https",
        max_age=int(DURACION.total_seconds()),
    )
    return token


def cerrar_sesion(request: Request, response: Response) -> None:
    """Cierra la sesión en la BD y borra la cookie con los mismos atributos.

    La cookie se crea con ``secure=True`` cuando la petición viene por HTTPS.
    Si al borrarla se omite ese atributo, el navegador puede conservarla y la
    página vuelve a entrar con la cuenta anterior tras recargar.
    """
    token = request.cookies.get(COOKIE)
    try:
        if token:
            execute("delete from public.sesiones where token_hash = %s", (hash_token(token),))
    finally:
        response.delete_cookie(
            COOKIE, path="/", httponly=True, samesite="lax",
            secure=request.url.scheme == "https",
        )


def cuenta_actual(request: Request) -> dict[str, Any] | None:
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    rows = query("""
        select c.id, c.usuario, c.nombre, c.permisos, c.debe_cambiar_password, s.expira
        from public.sesiones s
        join public.cuentas c on c.id = s.cuenta_id
        where s.token_hash = %s and s.expira > now() and c.activo
    """, (hash_token(token),))
    return rows[0] if rows else None


def cuenta_requerida(
    cuenta: Annotated[dict | None, Depends(cuenta_actual)],
) -> dict[str, Any]:
    """Exige sesión, sin exigir permisos ni contraseña ya cambiada."""
    if not cuenta:
        raise HTTPException(401, "Inicia sesión")
    return cuenta


def requiere(*permisos: str) -> Callable:
    """Dependencia: exige sesión y, si se indican, todos los permisos."""
    def dependencia(
        cuenta: Annotated[dict | None, Depends(cuenta_actual)],
    ) -> dict[str, Any]:
        if not cuenta:
            raise HTTPException(401, "Inicia sesión")
        if cuenta["debe_cambiar_password"]:
            raise HTTPException(403, {
                "codigo": "cambiar_password",
                "mensaje": "Debes cambiar tu contraseña antes de continuar.",
            })
        for permiso in permisos:
            if permiso not in (cuenta["permisos"] or []):
                raise HTTPException(403, f"Falta el permiso {permiso}")
        return cuenta
    return dependencia


# ---------------------------------------------------------------------------
# Intentos de inicio de sesión
# ---------------------------------------------------------------------------
def bloqueo_minutos(usuario: str) -> int:
    """Minutos que faltan para poder reintentar (0 si no está bloqueado)."""
    rows = query("""
        select count(*) as n, max(created_at) as ultimo
        from public.login_intentos
        where usuario = %s and not exito
          and created_at > now() - interval '15 minutes'
    """, (usuario,))
    n, ultimo = rows[0]["n"], rows[0]["ultimo"]
    if n < MAX_INTENTOS or ultimo is None:
        return 0
    fin = ultimo + VENTANA
    restante = (fin - datetime.now(timezone.utc)).total_seconds()
    return max(1, int(restante // 60) + 1)


def registrar_intento(usuario: str, request: Request, exito: bool) -> None:
    execute("""
        insert into public.login_intentos (usuario, ip, exito)
        values (%s, %s, %s)
    """, (usuario, request.client.host if request.client else None, exito))


# ---------------------------------------------------------------------------
# Bitácora
# ---------------------------------------------------------------------------
def registrar_bitacora(
    cuenta: dict[str, Any] | None,
    accion: str,
    entidad: str,
    entidad_id: Any = None,
    antes: Any = None,
    despues: Any = None,
    request: Request | None = None,
) -> None:
    execute("""
        insert into public.bitacora
          (cuenta_id, usuario, accion, entidad, entidad_id,
           datos_antes, datos_despues, ip)
        values (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)
    """, (
        cuenta["id"] if cuenta else None,
        cuenta["usuario"] if cuenta else None,
        accion, entidad,
        str(entidad_id) if entidad_id is not None else None,
        json.dumps(antes, ensure_ascii=False, default=str) if antes is not None else None,
        json.dumps(despues, ensure_ascii=False, default=str) if despues is not None else None,
        request.client.host if request and request.client else None,
    ))


def hay_cuentas() -> bool:
    return query("select count(*) as n from public.cuentas")[0]["n"] > 0
