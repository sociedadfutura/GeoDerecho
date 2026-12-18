"""Clasificación por reglas: ¿es un hecho noticioso? tipo, cifras y lugar."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from dateutil import parser as dateparser
from psycopg import Connection

from pipeline.geocodificar import Lugares, PAISES_AJENOS, _menciona
from pipeline.texto import normalizar

# Palabras ya normalizadas (sin acentos ni mayúsculas).
REGLAS_TIPO: dict[str, list[str]] = {
    "asesinato": ["asesin", "homicid", "femicid", "feminicid", "parricid",
                  "infanticid", "acribillad", "ultimad", "mataron", "mato",
                  "dio muerte", "cadav", "muerte violenta", "sin vida"],
    "transito": ["accidente de transito", "choque", "colision", "volcamiento",
                 "atropell", "motocicleta", "vehiculo", "camion", "pickup",
                 "transito", "automovil", "autobus", "conductor", "carretera",
                 "peaton", "via publica", "accidente", "taxista", "motociclista"],
    "robo": ["robo", "asalto", "atraco", "hurto", "robaron", "sustrajeron",
             "banda criminal"],
    "violacion": ["violacion sexual", "violada", "violador", "abuso sexual",
                  "abus sexual", "agredida sexualmente", "explotacion sexual"],
    "violencia": ["agresion", "golpiza", "rina", "pelea", "apunal", "disparo",
                  "balaz", "arma blanca", "violencia", "agredid", "secuestr",
                  "desaparecid", "desaparicion"],
    "trafico": ["trafico", "droga", "cocaina", "narcotrafico", "narco",
                "dealers", "estupefaciente"],
    "ambiental": ["incendio forestal", "derrumbe", "deslizamiento", "inundacion",
                  "contaminacion", "tala ilegal", "sequia", "erupcion", "volcan"],
    "accidental": ["accidente laboral", "electrocutad", "ahog", "explosion",
                   "quemadura", "accidente domestico", "cayo de", "desmayo"],
}

SENALES = ["murio", "murieron", "muert", "fallecid", "herid", "victima", "cadav",
           "detenid", "capturad", "atropell", "dispar", "arma", "delito", "crimen",
           "policia", "accidente", "denuncia", "sin vida"]

EXCLUIR = ["futbol", "beisbol", "baloncesto", "deporte", "concierto", "farandula",
           "economia", "eleccion", "candidato", "diputado", "alcalde", "iglesia",
           "celebridad", "telenovela"]

# Secciones del medio que no son sucesos (por URL).
SECCIONES_NO_SUCESOS = ("/opinion/", "/revista-niu/", "/pxmolina/", "/farandula/",
                        "/deportes", "/ocio/", "/espectaculos/", "/cultura/")
# Titulares de informes o de región, no de un hecho concreto.
TITULO_NO_SUCESO = ("america latina", "centroamerica", "ranking", "informe",
                    "balance", "anuario", "no registra", "sin incidencias",
                    "anuncia", "inaugur", "promete", "convenio", "acuerdo")

NUM = (r"\d{1,3}|un[oa]?|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|"
       r"once|doce|trece|catorce|quince|varios|varias")
VALOR_NUM = {"un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4,
             "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9,
             "diez": 10, "once": 11, "doce": 12, "trece": 13, "catorce": 14,
             "quince": 15, "varios": 2, "varias": 2}

_PATRONES_MUERTES = [
    rf"\b({NUM})\s+(?:personas?\s+|ciudadanos?\s+|hombres?\s+|mujeres?\s+|ninos?\s+|ninas?\s+)?(?:muert[oa]s?|fallecid[oa]s?)\b",
    rf"\b(?:murieron|fallecieron|perdieron la vida)\s+({NUM})\b",
    rf"\b({NUM})\s+victimas? mortales?\b",
]
_PATRONES_HERIDOS = [
    rf"\b({NUM})\s+(?:personas?\s+)?herid[oa]s?\b",
    rf"\b(?:resultaron|quedaron)\s+herid[oa]s?\s+({NUM})\b",
]
_PATRONES_VICTIMAS = [
    rf"\b({NUM})\s+(?:personas?\s+)?(?:victimas?|afectad[oa]s?)\b",
]


def _valor(token: str) -> int:
    token = token.lower()
    if token.isdigit():
        return int(token)
    return VALOR_NUM.get(token, 0)


def _contar(texto: str, patrones: list[str]) -> int | None:
    total = 0
    for patron in patrones:
        for m in re.finditer(patron, texto):
            total = max(total, _valor(m.group(1)))
    return total or None


def _tipo(texto: str) -> tuple[str | None, dict[str, int]]:
    puntajes = {
        tipo: sum(1 for p in palabras if re.search(rf"\b{re.escape(p)}", texto))
        for tipo, palabras in REGLAS_TIPO.items()
    }
    mejor = max(puntajes, key=puntajes.get)
    return (mejor if puntajes[mejor] else None), {k: v for k, v in puntajes.items() if v}


def _subtipo(tipo: str | None, texto: str) -> str | None:
    if tipo == "asesinato":
        if "femicid" in texto or "feminicid" in texto:
            return "femicidio"
        if "parricid" in texto:
            return "parricidio"
        if "infanticid" in texto:
            return "infanticidio"
        return "homicidio"
    if tipo == "transito":
        if "atropell" in texto:
            return "atropello"
        if "volcamiento" in texto or "volco" in texto:
            return "volcamiento"
        if "moto" in texto:
            return "motocicleta"
        return "choque"
    if tipo == "violacion":
        return "abuso sexual"
    if tipo == "robo":
        return "asalto" if "asalto" in texto or "atraco" in texto else "robo"
    return None


def _gravedad(muertes: int | None, heridos: int | None, texto: str) -> str:
    if muertes:
        return "muerte"
    if heridos:
        return "alta"
    if any(p in texto for p in ("grave", "gravedad", "hospitalizad", "critico")):
        return "media"
    return "baja"


def _fecha(texto: str, fecha_articulo: datetime | None) -> tuple[datetime | None, str]:
    base = fecha_articulo or datetime.now()
    if re.search(r"\bayer\b", texto, re.I):
        return base - timedelta(days=1), "dia"
    m = re.search(
        r"(\d{1,2})\s+de\s+(enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
        r"septiembre|setiembre|octubre|noviembre|diciembre)(\s+de\s+\d{4})?",
        texto, re.I)
    if m:
        try:
            return dateparser.parse(m.group(0), default=base), "dia"
        except (ValueError, OverflowError):
            pass
    if fecha_articulo:
        return fecha_articulo, "dia"
    m = re.search(r"\b(20\d{2})\b", texto)
    if m:
        return datetime(int(m.group(1)), 1, 1), "anio"
    return None, "desconocida"

def _barrio(conn: Connection, lugares: Lugares, texto: str, texto_norm: str,
            municipio: str | None) -> str | None:
    conocidos = lugares.barrios_conocidos(conn, municipio)
    for nombre in sorted(conocidos, key=len, reverse=True):
        if normalizar(nombre) and re.search(
                rf"\b{re.escape(normalizar(nombre))}\b", texto_norm):
            return nombre
    m = re.search(r"\bbarrio\s+([A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9 .'-]{3,60})", texto, re.I)
    if m:
        return " ".join(m.group(1).split()[:5]).strip(" .,-") or None
    return None


def _direccion(texto: str, claves: list[str]) -> str | None:
    if not texto:
        return None
    oraciones = re.split(r"(?<=[.!?])\s+", texto)
    for clave in [c for c in claves if c]:
        objetivo = normalizar(clave)
        if not objetivo:
            continue
        for oracion in oraciones:
            if objetivo in normalizar(oracion):
                return oracion.strip()[:500]
    return None


def clasificar(conn: Connection, articulo: dict, lugares: Lugares) -> dict[str, Any]:
    texto = articulo.get("texto") or ""
    titulo = articulo.get("titulo") or ""
    completo = f"{titulo}. {texto}"
    norm = normalizar(completo)
    titulo_norm = normalizar(titulo)

    tipo, puntajes = _tipo(norm)
    if ("asesin" in norm or "homicid" in norm or "femicid" in norm
            or "feminicid" in norm or "sin vida" in norm):
        tipo = "asesinato"
        puntajes["asesinato"] = max(puntajes.get("asesinato", 0), 2)
    senales = sum(1 for p in SENALES if p in norm)
    excluir = sum(1 for p in EXCLUIR if p in norm)
    judicial = any(p in norm for p in ("condenad", "condena", "carcel",
                                      "prision", "juicio", "sentencia"))
    es_hecho = bool(tipo) and puntajes.get(tipo, 0) >= 2 and senales >= 1
    if (not es_hecho and tipo and puntajes.get(tipo, 0) >= 1
            and senales >= 1 and judicial and excluir < 2):
        es_hecho = True
    motivo = None
    if not es_hecho:
        if not tipo:
            motivo = "sin tipo de suceso reconocible"
        elif puntajes.get(tipo, 0) < 2:
            motivo = "tipo con una sola coincidencia débil"
        elif senales < 1:
            motivo = "sin señales de hecho"
        elif excluir >= 2:
            motivo = "tema no policial"
    if excluir >= 3 and senales < 2:
        es_hecho, motivo = False, "tema no policial"

    url = (articulo.get("url") or "").lower()
    seccion = next((s for s in SECCIONES_NO_SUCESOS if s in url), None)
    if seccion:
        es_hecho, motivo = False, f"sección {seccion.strip('/')} (no es de sucesos)"
    elif (any(p in titulo_norm for p in TITULO_NO_SUCESO)
          and not any(p in titulo_norm for p in ("muert", "asesin", "accident",
                                                "robo", "violaci", "desaparec"))):
        es_hecho, motivo = False, "titular de informe o región, no de un hecho"

    muertes = _contar(norm, _PATRONES_MUERTES)
    heridos = _contar(norm, _PATRONES_HERIDOS)
    victimas = _contar(norm, _PATRONES_VICTIMAS)
    suma = (muertes or 0) + (heridos or 0)
    if suma and (victimas is None or victimas < suma):
        victimas = suma

    # El titular primero: suele decir dónde ocurrió; el cuerpo puede mencionar
    # otros lugares (origen de la víctima, sepelio, etc.).
    lugar = lugares.identificar(titulo_norm, titulo_norm)
    if not lugar["departamento"] and not lugar["municipio"]:
        lugar = lugares.identificar(norm, titulo_norm)
    barrio = _barrio(conn, lugares, completo, norm, lugar["municipio"])
    if barrio and _menciona(titulo_norm, PAISES_AJENOS):
        barrio = None
    if barrio and not lugar["municipio"]:
        with conn.cursor() as cur:
            cur.execute("""
                select municipio, departamento from public.eventos
                where barrio = %s limit 1
            """, (barrio,))
            fila = cur.fetchone()
        if fila:
            lugar["municipio"] = fila["municipio"]
            lugar["departamento"] = fila["departamento"]

    fecha, precision = _fecha(texto, articulo.get("fecha_publicacion"))
    if fecha is not None and fecha.tzinfo is None:
        fecha = fecha.replace(tzinfo=timezone.utc)
    claves = [barrio, lugar["municipio"], lugar["departamento"]]
    return {
        "es_hecho": es_hecho,
        "motivo": motivo,
        "tipo_suceso": tipo,
        "subtipo": _subtipo(tipo, norm),
        "gravedad": _gravedad(muertes, heridos, norm),
        "muertes": muertes,
        "heridos": heridos,
        "victimas": victimas,
        "departamento": lugar["departamento"],
        "municipio": lugar["municipio"],
        "barrio": barrio,
        "direccion_texto": _direccion(completo, claves),
        "fecha_evento": fecha,
        "fecha_precision": precision,
        "puntajes": puntajes,
        "senales": senales,
    }
