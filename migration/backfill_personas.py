r"""
Rellena evento_personas desde los datos originales del Survey123 y sincroniza
los campos de legado (victimas_nombres / victimarios_nombres).

Uso:
  .\.venv\Scripts\python.exe migration\backfill_personas.py --dry-run
  .\.venv\Scripts\python.exe migration\backfill_personas.py
  .\.venv\Scripts\python.exe migration\backfill_personas.py --actualizar
"""
from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

RE_DETALLE = re.compile(r"^(?P<nombre>.+?)\s*\(\s*(?P<detalle>[^)]*)\)\s*$")
RE_EDAD = re.compile(r"(\d{1,3})\s*(?:años|anos)", re.I)
RE_EDAD_EN_NOMBRE = re.compile(
    r"\(?\s*\d{1,3}(?:\s*-\s*\d{1,3})?\s*\)?\s*(?:años|anos)?\)?", re.I)
RE_RELACION = re.compile(
    r"^(?:hija|hijo|esposa|esposo|pareja|madre|padre|hermano|hermana|sobrina|sobrino)"
    r"\s+de\s+", re.I)
RE_NO_NOMBRE = re.compile(
    r"\b(agentes?|policias?|electrocutad[oa]|desconocid[oa]|muert[oa]|"
    r"herid[oa]|fallecid[oa]|menores?|bebe|bebé|persona)\b", re.I)
CONDICIONES = (("herid", "herido"), ("fallecid", "fallecido"),
               ("muert", "fallecido"), ("desaparecid", "desaparecido"))
IGNORAR = {"desconocido", "desconocida", "sin dato", "sin datos", "n/a", "na",
           "no aplica", "-", ""}


def limpiar(nombre) -> str:
    if not nombre:
        return ""
    texto = str(nombre)
    texto = re.sub(r"\([^)]*\)", " ", texto)
    texto = re.sub(r"\bde de edad\b", " ", texto, flags=re.I)
    texto = RE_EDAD_EN_NOMBRE.sub(" ", texto)
    texto = re.sub(r"[()]", " ", texto)
    texto = re.sub(r"\s+(?:años?|anos?)$", "", texto, flags=re.I)
    texto = re.sub(r"\s+", " ", texto).strip(" .-,")
    texto = re.sub(r"\s+(?:de|del|y|a)$", "", texto, flags=re.I).strip(" .-,")
    if texto.lower() in IGNORAR or len(texto) < 3 or len(texto) > 120:
        return ""
    if not re.search(r"[A-Za-zÁÉÍÓÚÑ]{2}", texto):
        return ""
    if RE_NO_NOMBRE.search(texto):
        return ""
    if re.fullmatch(r"(?:de\s+)?(?:\d+|un|una|uno|dos|tres|cuatro|cinco|seis|siete|"
                    r"ocho|nueve|diez|once|doce)\s+(?:años?|anos?|meses?|dias?|días?|"
                    r"horas?)(?:\s+de\s+edad)?", texto, re.I):
        return ""
    return texto


def dividir(nombre) -> list[str]:
    """Separa una cadena con varias personas y limpia cada parte."""
    texto = re.sub(r"\([^)]*\)", " ", str(nombre or ""))
    texto = re.sub(r"\bde de edad\b", " ", texto, flags=re.I)
    partes = re.split(r"\s*(?:,|\by\b)\s*", texto)
    salida: list[str] = []
    for parte in partes:
        limpio = limpiar(parte)
        if not limpio:
            continue
        for prefijo in ("a los nica ", "los nica ", "y a ", "y "):
            if limpio.lower().startswith(prefijo):
                limpio = limpio[len(prefijo):].strip()
        if len(limpio.split()) > 8:
            continue
        salida.append(limpio)
    return salida


def a_entero(valor) -> int | None:
    try:
        numero = int(float(valor))
    except (TypeError, ValueError):
        return None
    return numero if 0 <= numero <= 120 else None


def condicion_de(texto: str | None) -> str:
    t = (texto or "").lower()
    for raiz, condicion in CONDICIONES:
        if raiz in t:
            return condicion
    return "desconocido"


def condiciones_de_menor(datos: dict) -> bool:
    """¿La fuente dice explícitamente que hay un menor? (sin edad a veces)."""
    marcas = ("NIÑO", "NIÑA", "ADOLESCENTE", "MENOR")
    for clave in ("field_28_0", "edad_del_menor_10_a_15_a_os"):
        if str(datos.get(clave) or "").upper().strip() in marcas:
            return True
    return "INFANTICIDIO" in str(datos.get("categoria_asesinato") or "").upper()


def es_menor(p: dict) -> bool:
    if p["edad"] is not None:
        return p["edad"] < 18
    return bool(p.get("marca_menor"))


def notas_de(p: dict) -> str | None:
    if p.get("marca_menor") and p["edad"] is None:
        return "Menor según Survey123 (sin edad)"
    return None


def personas_de(datos: dict) -> list[dict]:
    personas: list[dict] = []
    suceso = (datos.get("suceso") or "").upper()
    base = "fallecido" if any(p in suceso for p in
                             ("ASESINATO", "MUERTE", "HOMICIDIO", "FEMICIDIO")) else "desconocido"
    menor_fuente = condiciones_de_menor(datos)

    principal = limpiar(datos.get("nombre_de_v_ctima"))
    if RE_RELACION.match(str(datos.get("nombre_de_v_ctima") or "")):
        principal = ""
    if principal:
        personas.append({"nombre": principal, "rol": "victima",
                         "condicion": base, "edad": a_entero(datos.get("edad_v_ctima")),
                         "marca_menor": menor_fuente})

    for linea in str(datos.get("m_s_nombres") or "").splitlines():
        linea = linea.strip()
        if not linea or RE_RELACION.match(linea):
            # «Hija de …»: la persona no tiene nombre propio; la edad sería de otra.
            continue
        m = RE_DETALLE.match(linea)
        nombre = limpiar(m.group("nombre") if m else linea)
        detalle = m.group("detalle") if m else ""
        if not nombre:
            continue
        edad = RE_EDAD.search(detalle)
        detalle_min = detalle.lower()
        personas.append({"nombre": nombre, "rol": "victima",
                         "condicion": condicion_de(detalle),
                         "edad": int(edad.group(1)) if edad else None,
                         "marca_menor": any(x in detalle_min for x in
                                            ("niño", "niña", "menor", "adolescente"))})

    agresor = limpiar(datos.get("nombre_de_victimario"))
    if agresor:
        personas.append({"nombre": agresor, "rol": "agresor",
                         "condicion": "desconocido", "edad": None})

    # Dedupe por nombre + rol, conservando la condición/edad más informativa.
    vistos: dict[tuple[str, str], dict] = {}
    for p in personas:
        clave = (p["nombre"].lower(), p["rol"])
        if clave not in vistos:
            vistos[clave] = p
        else:
            previo = vistos[clave]
            if previo["condicion"] == "desconocido" and p["condicion"] != "desconocido":
                previo["condicion"] = p["condicion"]
            if previo["edad"] is None and p["edad"] is not None:
                previo["edad"] = p["edad"]
            if p.get("marca_menor"):
                previo["marca_menor"] = True
    return list(vistos.values())


def sincronizar_legado(cur, evento_id: int) -> None:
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


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--actualizar", action="store_true",
                    help="completa edad/menor/condición en las filas existentes")
    ap.add_argument("--lote", type=int, default=500)
    args = ap.parse_args()

    conninfo = dict(
        host=os.environ["SUPABASE_DB_HOST"], port=5432,
        user=os.environ["SUPABASE_DB_USER"],
        password=os.environ["SUPABASE_DB_PASSWORD"],
        dbname="postgres", sslmode="require",
    )
    stats = {"eventos": 0, "con_personas": 0, "personas": 0, "insertadas": 0}
    ejemplos: list[tuple[int, list[dict]]] = []

    with psycopg.connect(**conninfo, row_factory=dict_row) as conn:
        ultimo = 0
        while True:
            with conn.cursor() as cur:
                cur.execute("""
                    select id, datos from public.eventos
                    where origen = 'survey123' and datos <> '{}'::jsonb and id > %s
                    order by id limit %s
                """, (ultimo, args.lote))
                lote = cur.fetchall()
            if not lote:
                break
            for ev in lote:
                personas = personas_de(ev["datos"] or {})
                stats["eventos"] += 1
                if personas:
                    stats["con_personas"] += 1
                    stats["personas"] += len(personas)
                    if len(ejemplos) < 8:
                        ejemplos.append((ev["id"], personas))
                if args.dry_run or not personas:
                    continue
                with conn.cursor() as cur:
                    for p in personas:
                        edad = p["edad"]
                        conflicto = """
                            on conflict (evento_id, nombre, rol) do update
                            set edad = coalesce(evento_personas.edad, excluded.edad),
                                es_menor = case
                                  when coalesce(evento_personas.edad, excluded.edad) is not null
                                  then coalesce(evento_personas.edad, excluded.edad) < 18
                                  else evento_personas.es_menor or excluded.es_menor end,
                                condicion = case
                                  when evento_personas.condicion = 'desconocido'
                                  then excluded.condicion else evento_personas.condicion end,
                                notas = coalesce(evento_personas.notas, excluded.notas)
                        """ if args.actualizar else "on conflict (evento_id, nombre, rol) do nothing"
                        cur.execute(f"""
                            insert into public.evento_personas
                              (evento_id, nombre, rol, condicion, edad, es_menor, notas, fuente)
                            values (%s, %s, %s, %s, %s, %s, %s, 'survey123')
                            {conflicto}
                        """, (ev["id"], p["nombre"], p["rol"], p["condicion"],
                              edad, es_menor(p), notas_de(p)))
                        stats["insertadas"] += cur.rowcount
                    sincronizar_legado(cur, ev["id"])
            if not args.dry_run:
                conn.commit()
            ultimo = lote[-1]["id"]
            print(f"  … {stats['eventos']:,} eventos revisados", flush=True)

    print("\n=== RESUMEN ===")
    print(f"  eventos revisados : {stats['eventos']:,}")
    print(f"  con personas      : {stats['con_personas']:,}")
    print(f"  personas detectadas: {stats['personas']:,}")
    if not args.dry_run:
        print(f"  filas escritas    : {stats['insertadas']:,}")
    print("\nEjemplos:")
    for evento_id, personas in ejemplos:
        print(f"  #{evento_id}: " + " | ".join(
            f"{p['nombre']} ({p['rol']}, {p['condicion']}"
            + (f", {p['edad']} años" if p['edad'] is not None else "")
            + (", menor" if es_menor(p) else "") + ")"
            for p in personas[:5]))
    if args.dry_run:
        print("\nDry-run: no se escribió nada.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
