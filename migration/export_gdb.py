"""
Exporta la geodatabase Survey123 de Hechos a NDJSON + archivos de adjuntos.

Salida:
  data/staging/eventos.ndjson          (2.868 registros normalizados)
  data/staging/attachments/<guid>/...  (6.246 imágenes)
  data/staging/attachments.ndjson      (manifiesto con hash y ruta)
  data/staging/resumen.json
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import unicodedata
from datetime import datetime as dtclass
from datetime import timedelta, timezone
from pathlib import Path

import arcpy
from dateutil import parser as dateparser

ROOT = Path(__file__).resolve().parents[1]
GDB = Path(r"D:\_Hechos\a84aa9ec-5554-4660-9399-f30f48b9c9d0.gdb")
OUT = ROOT / "data" / "staging"
ATT_DIR = OUT / "attachments"

NIC_BBOX = (-88.0, 10.0, -82.0, 16.0)  # xmin, ymin, xmax, ymax
TZ_NI = timezone(timedelta(hours=-6))
PAISES = {
    "costa rica": "Costa Rica",
    "el salvador": "El Salvador",
    "honduras": "Honduras",
    "guatemala": "Guatemala",
    "mexico": "México",
    "méxico": "México",
    "panama": "Panamá",
    "panamá": "Panamá",
    "estados unidos": "Estados Unidos",
    "usa": "Estados Unidos",
}

# (lat_min, lat_max, lon_min, lon_max) aproximados, para deducir el país
# cuando la coordenada cae fuera de Nicaragua.
BBOX_PAISES = {
    "Costa Rica": (8.0, 11.3, -86.0, -82.5),
    "Panamá": (7.0, 9.8, -83.5, -77.0),
    "Honduras": (12.9, 16.6, -89.5, -83.0),
    "El Salvador": (13.0, 14.6, -90.2, -87.6),
    "Guatemala": (13.7, 17.9, -92.4, -88.1),
    "México": (14.5, 32.8, -118.0, -86.6),
    "Estados Unidos": (24.0, 49.5, -125.0, -66.0),
    "Colombia": (-4.3, 13.5, -79.0, -66.8),
}


def pais_por_coordenada(lat, lon):
    if lat is None or lon is None:
        return None
    if NIC_BBOX[0] <= lon <= NIC_BBOX[2] and NIC_BBOX[1] <= lat <= NIC_BBOX[3]:
        return "Nicaragua"
    for nombre, (la0, la1, lo0, lo1) in BBOX_PAISES.items():
        if la0 <= lat <= la1 and lo0 <= lon <= lo1:
            return nombre
    return "Otro"


def norm_guid(v):
    if not v:
        return None
    return str(v).strip().strip("{}").lower()


def s(v):
    if v is None:
        return None
    t = str(v).strip()
    return t if t else None


def sin_acentos(v) -> str:
    t = unicodedata.normalize("NFD", (v or "").upper())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


def map_suceso(v) -> str:
    return {
        "TRANSITO": "transito",
        "ACCIDENTAL": "accidental",
        "ASESINATO": "asesinato",
        "ROBO": "robo",
        "TRAFICO": "trafico",
        "VIOLENCIA": "violencia",
        "VIOLACION": "violacion",
        "AMBIENTAL": "ambiental",
    }.get(sin_acentos(v), "otro")


def map_gravedad(v):
    t = sin_acentos(v).replace("_", " ")
    if "MUERTE" in t:
        return "muerte"
    if "ALTA" in t:
        return "alta"
    if "MEDIA" in t:
        return "media"
    if "BAJA" in t:
        return "baja"
    return None


def map_subtipo(d: dict):
    tipo = map_suceso(d.get("suceso"))
    candidato = {
        "asesinato": d.get("categoria_asesinato"),
        "robo": d.get("categoria_robo"),
        "accidental": d.get("causa"),
        "trafico": d.get("tipo_de_t_r_fico"),
    }.get(tipo)
    return (s(candidato) or "").lower() or None


def parse_fecha(v):
    t = s(v)
    if not t:
        return None, "desconocida"
    try:
        dt = dateparser.parse(t, dayfirst=False)
    except Exception:
        return None, "desconocida"
    if dt is None:
        return None, "desconocida"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ_NI)
    return dt, "dia"


def parse_int(v):
    t = s(v)
    if not t:
        return None
    m = re.search(r"\d+", t)
    return int(m.group()) if m else None


def convertir(v):
    if isinstance(v, dtclass):
        return v.isoformat()
    return v


def main() -> int:
    if not GDB.exists():
        sys.exit(f"No existe la gdb: {GDB}")
    OUT.mkdir(parents=True, exist_ok=True)
    ATT_DIR.mkdir(parents=True, exist_ok=True)
    arcpy.env.workspace = str(GDB)

    campos = [f.name for f in arcpy.ListFields("survey")
              if not f.name.lower().startswith("shape")]
    print(f"Campos survey: {len(campos)}")

    eventos_path = OUT / "eventos.ndjson"
    n_eventos = 0
    guids = set()
    fuera = 0
    sin_geo = 0
    muertes_total = 0

    with open(eventos_path, "w", encoding="utf-8") as fh, \
         arcpy.da.SearchCursor("survey", campos + ["SHAPE@XY"]) as cur:
        for i, row in enumerate(cur, 1):
            raw = dict(zip(campos, row[:-1]))
            x, y = row[-1] if row[-1] else (None, None)
            gid = norm_guid(raw.get("globalid"))
            if gid:
                guids.add(gid)

            tipo = map_suceso(raw.get("suceso"))
            gravedad = map_gravedad(raw.get("gravedad_"))
            fecha, precision = parse_fecha(raw.get("fecha_y_hora_aprox_del_incident"))

            muertes = sum(filter(None, [
                parse_int(raw.get("total_de_muertes_menor_de_edad")),
                parse_int(raw.get("total_de_muertes_mediana_edad")),
                parse_int(raw.get("total_de_muertes_tercera_edad")),
            ]))
            muertes_total += muertes

            # Coordenadas
            lat = lon = None
            geo_valida = None
            if x is not None and y is not None:
                geo_valida = (not (abs(x) < 1e-6 and abs(y) < 1e-6)
                              and -180 <= x <= 180 and -90 <= y <= 90)
                if geo_valida:
                    lon, lat = float(x), float(y)
                else:
                    sin_geo += 1
            else:
                sin_geo += 1

            es_fuera = bool(lat is not None and not (
                NIC_BBOX[0] <= lon <= NIC_BBOX[2] and NIC_BBOX[1] <= lat <= NIC_BBOX[3]))
            if es_fuera:
                fuera += 1

            # Departamento / país
            depto = s(raw.get("departamento"))
            otro = s(raw.get("departamento_other"))
            pais = "Nicaragua"
            if depto and depto.lower().startswith("choice_"):
                depto = None
            if not depto and otro:
                if otro.lower() in PAISES:
                    pais = PAISES[otro.lower()]
                else:
                    depto = otro
            if pais == "Nicaragua" and lat is not None:
                pais = pais_por_coordenada(lat, lon) or pais

            direccion = s(raw.get("direcci_n"))
            victima = s(raw.get("nombre_de_v_ctima"))
            victimario = s(raw.get("nombre_de_victimario"))
            ciudad = s(raw.get("ciudad"))
            fuente = s(raw.get("direcci_n_1_url")) or s(raw.get("direcci_n_2_url_"))

            detalle = []
            if victima:
                detalle.append(f"Víctima: {victima}")
            if s(raw.get("edad_v_ctima")):
                detalle.append(f"Edad de la víctima: {s(raw.get('edad_v_ctima'))}")
            if victimario:
                detalle.append(f"Presunto victimario: {victimario}")
            if gravedad:
                detalle.append(f"Gravedad: {gravedad}")
            if s(raw.get("causa")):
                detalle.append(f"Causa: {s(raw.get('causa'))}")
            if s(raw.get("categoria_asesinato")):
                detalle.append(f"Categoría: {s(raw.get('categoria_asesinato'))}")
            if s(raw.get("medio_involucrados")):
                detalle.append(f"Medio involucrado: {s(raw.get('medio_involucrados'))}")

            titulo_base = s(raw.get("suceso")) or "Hecho"
            titulo = f"{titulo_base} — {ciudad or direccion or victima or 'sin ubicación'}"[:180]

            datos = {k: convertir(v) for k, v in raw.items() if v not in (None, "")}
            datos.update({
                "_origen": "survey123",
                "_objectid": raw.get("objectid"),
                "_globalid": gid,
                "_lat_original": x,
                "_lon_original": y,
                "_fuera_nicaragua": es_fuera,
            })

            evento = {
                "origen": "survey123",
                "origen_id": gid,
                "titulo": titulo,
                "tipo_suceso": tipo,
                "subtipo": map_subtipo(raw),
                "gravedad": gravedad,
                "detalle": "\n".join(detalle) or None,
                "fecha_evento": fecha.isoformat() if fecha else None,
                "fecha_precision": precision,
                "direccion_texto": direccion,
                "departamento": depto,
                "municipio": ciudad,
                "barrio": None,
                "pais": pais,
                "lat": lat,
                "lon": lon,
                "geo_valida": geo_valida,
                "geocode_status": "pendiente",
                "geocode_fuente": "survey123",
                "geocode_precision": "aproximado",
                "geocode_score": None,
                "geocode_raw": None,
                "victimas": None,
                "muertes": muertes or None,
                "heridos": None,
                "victimas_nombres": victima,
                "victimarios_nombres": victimario,
                "fuente_url": fuente,
                "datos": datos,
            }
            fh.write(json.dumps(evento, ensure_ascii=False, default=str) + "\n")
            n_eventos += 1
            if i % 500 == 0:
                print(f"  eventos: {i:,}")

    print(f"OK eventos.ndjson: {n_eventos:,} registros")

    # ---------------- Adjuntos ----------------
    att_path = OUT / "attachments.ndjson"
    n_att = 0
    bytes_total = 0
    hashes = {}
    huerfanos = 0
    errores = 0
    por_evento = {}

    campos_att = ["ATTACHMENTID", "REL_GLOBALID", "CONTENT_TYPE", "ATT_NAME", "DATA_SIZE", "DATA"]
    with open(att_path, "w", encoding="utf-8") as fh, \
         arcpy.da.SearchCursor("survey__ATTACH", campos_att) as cur:
        for i, (aid, rel, ctype, name, size, data) in enumerate(cur, 1):
            rel_n = norm_guid(rel)
            if rel_n not in guids:
                huerfanos += 1
            if not data:
                errores += 1
                continue
            data = bytes(data)
            h = hashlib.sha256(data).hexdigest()
            hashes[h] = hashes.get(h, 0) + 1
            ext = Path(name or "").suffix.lower()
            if not ext:
                ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif"}.get(ctype, ".bin")
            folder = ATT_DIR / (rel_n or "sin_relacion")
            folder.mkdir(parents=True, exist_ok=True)
            dest = folder / f"{aid}{ext}"
            if not dest.exists() or dest.stat().st_size != len(data):
                dest.write_bytes(data)
            por_evento[rel_n] = por_evento.get(rel_n, 0) + 1
            bytes_total += len(data)
            fh.write(json.dumps({
                "evento_origen_id": rel_n,
                "attachment_id": str(aid),
                "att_name": name,
                "mime": ctype,
                "bytes": len(data),
                "hash": h,
                "orden": por_evento[rel_n],
                "rel_path": str(dest.relative_to(OUT)).replace("\\", "/"),
            }, ensure_ascii=False) + "\n")
            n_att += 1
            if i % 500 == 0:
                print(f"  adjuntos: {i:,}  ({bytes_total/1024/1024:.0f} MB)")

    resumen = {
        "gdb": str(GDB),
        "eventos": n_eventos,
        "eventos_sin_coordenada": sin_geo,
        "eventos_fuera_nicaragua": fuera,
        "muertes_totales": muertes_total,
        "adjuntos": n_att,
        "adjuntos_bytes": bytes_total,
        "adjuntos_mb": round(bytes_total / 1024 / 1024, 1),
        "adjuntos_huerfanos": huerfanos,
        "adjuntos_sin_datos": errores,
        "hashes_unicos": len(hashes),
        "hashes_repetidos": sum(1 for v in hashes.values() if v > 1),
        "eventos_con_adjuntos": len(por_evento),
        "max_adjuntos_por_evento": max(por_evento.values()) if por_evento else 0,
        "generado": dtclass.now().isoformat(timespec="seconds"),
    }
    (OUT / "resumen.json").write_text(json.dumps(resumen, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + json.dumps(resumen, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
