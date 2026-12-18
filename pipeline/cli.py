"""
CLI del pipeline de ingesta (Fase 3).

Uso:
  python -m pipeline.cli sincronizar
  python -m pipeline.cli feed --horas 48
  python -m pipeline.cli ingest "https://..."
  python -m pipeline.cli run --horas 48 --limite 30 --dry-run
  python -m pipeline.cli geocode --limite 50
  python -m pipeline.cli stats
"""
from __future__ import annotations

import argparse
import json
import re
import time
from typing import Any

from pipeline import descubrir, fuentes, personas
from pipeline.db import conexion
from pipeline.geocodificar import Lugares, geocodificar
from pipeline.procesar import pendientes, procesar, reprocesables
from pipeline.texto import jaccard


# ---------------------------------------------------------------------------
# Corridas (observabilidad en scrape_runs)
# ---------------------------------------------------------------------------
def _abrir_run(conn) -> int:
    with conn.cursor() as cur:
        cur.execute("insert into public.scrape_runs (estado) values ('corriendo') returning id")
        run_id = cur.fetchone()["id"]
    conn.commit()
    return run_id


def _cerrar_run(conn, run_id: int, estado: str, articulos_nuevos: int,
                eventos_nuevos: int, errores: int, log: list[Any]) -> None:
    with conn.cursor() as cur:
        cur.execute("""
            update public.scrape_runs
            set fin = now(), estado = %s, articulos_nuevos = %s,
                eventos_nuevos = %s, errores = %s, log = %s::jsonb
            where id = %s
        """, (estado, articulos_nuevos, eventos_nuevos, errores,
              json.dumps(log, ensure_ascii=False, default=str), run_id))
    conn.commit()


# ---------------------------------------------------------------------------
# Presentación
# ---------------------------------------------------------------------------
ICONOS = {"hecho": "●", "fusionado": "⇄", "sin_evento": "○", "duplicado": "=", "error": "✗"}


def _punto(res: dict) -> str:
    if res.get("lat") is None:
        return "sin punto"
    return (f"{res['lat']:.4f},{res['lon']:.4f} "
            f"({res.get('geocode_precision') or res.get('geocode_fuente') or '?'})")


def imprimir(res: dict, i: int, total: int) -> None:
    icono = ICONOS.get(res["resultado"], "?")
    tipo = res.get("tipo") or "-"
    lugar = " / ".join(x for x in (res.get("departamento"), res.get("municipio"),
                                  res.get("barrio")) if x) or "-"
    foto = ""
    if res.get("foto"):
        foto = " · foto ✓"
    elif res.get("foto_error"):
        foto = " · foto ✗"
    if res.get("personas"):
        foto += f" · {res['personas']} pers."
    print(f"[{i:>2}/{total}] {icono} {tipo:<10} · {lugar} · {_punto(res)}{foto}")
    print(f"         {res.get('titulo') or res.get('url')}")
    print(f"         {res.get('url')}")
    if res.get("motivo"):
        print(f"         motivo: {res['motivo']}")


def _resumen(resultados: list[dict]) -> dict[str, int]:
    cuenta = {"hecho": 0, "fusionado": 0, "sin_evento": 0, "duplicado": 0,
              "error": 0, "fotos": 0}
    for r in resultados:
        cuenta[r["resultado"]] = cuenta.get(r["resultado"], 0) + 1
        if r.get("foto"):
            cuenta["fotos"] += r["foto"].get("guardadas", 0)
    return cuenta


def _imprimir_resumen(c: dict[str, int]) -> None:
    print("\n=== Resumen ===")
    print(f"  hechos creados : {c['hecho']}")
    print(f"  fusionados     : {c['fusionado']}")
    print(f"  sin evento     : {c['sin_evento']}")
    print(f"  duplicados     : {c['duplicado']}")
    print(f"  errores        : {c['error']}")
    print(f"  fotos subidas  : {c['fotos']}")


# ---------------------------------------------------------------------------
# Comandos
# ---------------------------------------------------------------------------
def cmd_feeds(conn, args) -> int:
    dry = getattr(args, "dry_run", False)
    desde = getattr(args, "desde", None)
    hasta = getattr(args, "hasta", None)
    rango = bool(desde or hasta)
    horas = args.horas if args.horas is not None else 48
    limite_arg = getattr(args, "limite", None)
    if dry:
        # Un dry-run de un rango largo no debe descargar cientos de notas.
        limite = limite_arg if limite_arg is not None else (10 if rango else 30)
    else:
        limite = limite_arg if limite_arg is not None else (0 if rango else 30)
    tope = limite or None
    run_id = None if dry else _abrir_run(conn)

    entradas, errores_feed = descubrir.entradas_nuevas(conn, horas, desde, hasta)
    for error in errores_feed:
        print("⚠ feed:", error)

    reprocesar = bool(getattr(args, "reprocesar", False))
    inicio = fin = None
    if rango or reprocesar:
        inicio, fin = descubrir.ventana(horas, desde, hasta)
    # Con un rango explícito solo se procesan notas de ese rango.
    filtro_inicio = inicio if rango else None
    filtro_fin = fin if rango else None

    if dry:
        articulos = entradas + pendientes(conn, tope, filtro_inicio, filtro_fin)
        if reprocesar:
            articulos += reprocesables(conn, inicio, fin, tope)
        articulos = articulos[:tope] if tope else articulos
        ventana_txt = f"{desde} a {hasta}" if rango else f"últimas {horas} h"
        print(f"→ {len(entradas)} entradas en {ventana_txt}; "
              f"probando {len(articulos)} (dry-run: no se escribe nada)")
    else:
        guardadas = descubrir.guardar_entradas(conn, entradas)
        print(f"→ {len(entradas)} entradas nuevas · guardadas {guardadas}")
        if args.cmd == "feed":
            _cerrar_run(conn, run_id, "ok" if not errores_feed else "parcial",
                        guardadas, 0, len(errores_feed), errores_feed)
            return 0
        articulos = pendientes(conn, tope, filtro_inicio, filtro_fin)
        if reprocesar:
            vistos = {a["id"] for a in articulos}
            articulos += [a for a in reprocesables(conn, inicio, fin, tope)
                          if a["id"] not in vistos]

    lugares = Lugares(conn)
    resultados = []
    for i, articulo in enumerate(articulos, 1):
        res = procesar(conn, articulo, lugares, dry=dry,
                       con_foto=not getattr(args, "sin_fotos", False))
        resultados.append(res)
        imprimir(res, i, len(articulos))
        if i < len(articulos):
            time.sleep(0.8)  # cortesía con los servidores de los medios

    cuenta = _resumen(resultados)
    _imprimir_resumen(cuenta)
    if not dry:
        errores = cuenta["error"]
        estado = "ok" if not errores and not errores_feed else (
            "parcial" if cuenta["hecho"] else "error")
        _cerrar_run(conn, run_id, estado, 0, cuenta["hecho"], errores,
                    [r.get("motivo") for r in resultados if r["resultado"] == "error"]
                    + errores_feed)
    return 0 if cuenta["error"] == 0 else 1


def cmd_ingest(conn, args) -> int:
    url = args.url.strip()
    fuente = fuentes.por_url(conn, url)
    canonica = descubrir.url_canonica(url)
    with conn.cursor() as cur:
        cur.execute("""
            select a.*, f.nombre as fuente_nombre
            from public.articulos a left join public.fuentes f on f.id = a.fuente_id
            where a.url = %s or a.url_canonica = %s
            order by a.id limit 1
        """, (url, canonica))
        articulo = cur.fetchone()
        if not articulo:
            cur.execute("""
                insert into public.articulos (fuente_id, url, url_canonica, estado)
                values (%s, %s, %s, 'nuevo') returning *
            """, (fuente["id"] if fuente else None, url, canonica))
            articulo = cur.fetchone()
            articulo["fuente_nombre"] = fuente["nombre"] if fuente else None
    conn.commit()

    lugares = Lugares(conn)
    res = procesar(conn, articulo, lugares, dry=False, con_foto=not args.sin_foto)
    imprimir(res, 1, 1)
    return 0 if res["resultado"] != "error" else 1


def cmd_geocode(conn, limite: int) -> int:
    with conn.cursor() as cur:
        cur.execute("""
            select id, titulo, departamento, municipio, barrio, direccion_texto
            from public.eventos
            where origen = 'scraping' and lat is null and eliminado_en is null
            order by id desc limit %s
        """, (limite,))
        filas = cur.fetchall()
    if not filas:
        print("No hay hechos del scraping sin punto.")
        return 0
    lugares = Lugares(conn)
    ubicados = 0
    for fila in filas:
        geo = geocodificar(conn, lugares, {
            "departamento": fila["departamento"], "municipio": fila["municipio"],
            "barrio": fila["barrio"], "direccion_texto": fila["direccion_texto"],
        })
        if geo["lat"] is not None:
            with conn.cursor() as cur:
                cur.execute("""
                    update public.eventos
                    set lat = %s, lon = %s, geocode_status = 'automatico',
                        geocode_fuente = %s, geocode_precision = %s, geocode_score = %s
                    where id = %s
                """, (geo["lat"], geo["lon"], geo["fuente"], geo["precision"],
                      geo["score"], fila["id"]))
            conn.commit()
            ubicados += 1
            print(f"#{fila['id']}: {geo['fuente']} {geo['lat']:.4f},{geo['lon']:.4f}")
        else:
            print(f"#{fila['id']}: sin resultado")
    print(f"Ubicados {ubicados} de {len(filas)}")
    return 0


def cmd_duplicados(conn, limite: int = 100) -> int:
    """Lista posibles hechos duplicados. Solo lectura: no fusiona nada."""
    from pipeline.insertar import _nombre_util

    with conn.cursor() as cur:
        cur.execute("""
            select e.id, e.titulo, e.municipio, e.fecha_evento
            from public.eventos e
            where e.eliminado_en is null and e.titulo is not null
            order by e.municipio nulls last, e.fecha_evento nulls last, e.id
        """)
        filas = cur.fetchall()
        cur.execute("""
            select lower(p.nombre) as nombre,
                   array_agg(distinct p.evento_id) as ids
            from public.evento_personas p
            group by 1 having count(distinct p.evento_id) > 1
            order by count(distinct p.evento_id) desc limit 200
        """)
        por_persona = [r for r in cur.fetchall() if _nombre_util(r["nombre"])][:50]

    grupos: dict = {}
    for fila in filas:
        grupos.setdefault(fila["municipio"], []).append(fila)
    generico = re.compile(r"^[A-ZÁÉÍÓÚÜÑ ]+\s+—\s+")
    pares = []
    for grupo in grupos.values():
        for i, a in enumerate(grupo):
            for b in grupo[i + 1:]:
                if generico.match(a["titulo"] or "") or generico.match(b["titulo"] or ""):
                    continue  # títulos plantilla («ACCIDENTAL — Jinotepe»)
                if (a["fecha_evento"] and b["fecha_evento"]
                        and abs((a["fecha_evento"] - b["fecha_evento"]).days) > 60):
                    continue
                score = jaccard(a["titulo"], b["titulo"])
                if score >= 0.7:
                    pares.append((round(score, 3), a["id"], b["id"],
                                  a["titulo"], b["titulo"]))
    pares.sort(reverse=True)

    print(f"Personas que aparecen en varios hechos: {len(por_persona)}")
    for r in por_persona[:10]:
        print(f"  {r['nombre']}: eventos {r['ids']}")
    print(f"\nTítulos parecidos: {len(pares)} pares")
    for p in pares[:limite]:
        print(f"  {p[0]} · #{p[1]} vs #{p[2]}")
        print(f"      {p[3][:90]}")
        print(f"      {p[4][:90]}")
    print("\nSolo lectura: no se fusionó nada. Revisar en el portal.")
    return 0


def cmd_personas(conn, limite: int, dry: bool) -> int:
    """Extrae nombres y edades de hechos ya guardados que no tienen personas."""
    with conn.cursor() as cur:
        cur.execute("""
            select e.id, e.detalle from public.eventos e
            where e.origen = 'scraping' and e.detalle is not null
              and e.eliminado_en is null
              and not exists (select 1 from public.evento_personas p
                              where p.evento_id = e.id)
            order by e.id desc limit %s
        """, (limite,))
        filas = cur.fetchall()
    if not filas:
        print("No hay hechos sin personas.")
        return 0
    total = 0
    for fila in filas:
        lista = personas.extraer(fila["detalle"])
        total += len(lista)
        print(f"#{fila['id']}: {len(lista)} persona(s) " + ", ".join(
            f"{p['nombre']} ({p['rol']}/{p['condicion']}"
            + (f", {p['edad']} años" if p["edad"] is not None else "") + ")"
            for p in lista[:5]))
        if lista and not dry:
            personas.guardar(conn, fila["id"], lista)
    print(f"\n{len(filas)} hechos revisados · {total} personas detectadas"
          + (" (dry-run: no se escribió nada)" if dry else ""))
    return 0


def cmd_stats(conn) -> int:
    with conn.cursor() as cur:
        cur.execute("select estado, count(*) as n from public.articulos group by 1 order by 1")
        print("Artículos:", {r["estado"]: r["n"] for r in cur.fetchall()})
        cur.execute("""
            select geocode_status, count(*) as n from public.eventos
            where origen = 'scraping' group by 1 order by 1
        """)
        print("Hechos de scraping:", {r["geocode_status"]: r["n"] for r in cur.fetchall()})
        cur.execute("""
            select id, inicio, fin, estado, articulos_nuevos, eventos_nuevos, errores
            from public.scrape_runs order by id desc limit 3
        """)
        for r in cur.fetchall():
            print("Corrida:", r)
    return 0


# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="pipeline.cli",
        description="Ingesta de noticias de GeoDerecho (RSS → hechos georreferenciados)",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("sincronizar", help="activa los feeds verificados en public.fuentes")

    p_feed = sub.add_parser("feed", help="descubre notas nuevas de los feeds")
    p_feed.add_argument("--horas", type=int, default=None,
                        help="ventana en horas (por defecto 48)")
    p_feed.add_argument("--desde", help="fecha inicial YYYY-MM-DD (America/Managua)")
    p_feed.add_argument("--hasta", help="fecha final YYYY-MM-DD inclusive")

    p_ing = sub.add_parser("ingest", help="procesa una URL concreta")
    p_ing.add_argument("url")
    p_ing.add_argument("--sin-foto", action="store_true")

    p_run = sub.add_parser("run", help="descubre y procesa notas")
    p_run.add_argument("--horas", type=int, default=None,
                       help="ventana en horas (por defecto 48)")
    p_run.add_argument("--desde", help="fecha inicial YYYY-MM-DD (America/Managua)")
    p_run.add_argument("--hasta", help="fecha final YYYY-MM-DD inclusive")
    p_run.add_argument("--limite", type=int, default=None,
                       help="máximo de notas (0 = todas; por defecto 30, o todas con rango)")
    p_run.add_argument("--reprocesar", action="store_true",
                       help="reintenta notas en estado sin_evento o error")
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--sin-fotos", action="store_true")

    p_dup = sub.add_parser("duplicados",
                           help="lista posibles hechos duplicados (solo lectura)")
    p_dup.add_argument("--limite", type=int, default=100)

    p_per = sub.add_parser("personas",
                           help="extrae nombres y edades de hechos ya guardados")
    p_per.add_argument("--limite", type=int, default=50)
    p_per.add_argument("--dry-run", action="store_true")

    p_geo = sub.add_parser("geocode", help="intenta ubicar hechos del scraping sin punto")
    p_geo.add_argument("--limite", type=int, default=50)

    sub.add_parser("stats", help="estado de artículos, hechos y corridas")

    args = ap.parse_args(argv)
    if args.cmd in ("feed", "run"):
        if args.hasta and not args.desde:
            ap.error("indica --desde si usas --hasta")
        if args.horas is not None and (args.desde or args.hasta):
            ap.error("usa --horas o --desde/--hasta, no ambos")
    with conexion() as conn:
        if args.cmd == "sincronizar":
            print("Fuentes activadas:", ", ".join(fuentes.sincronizar(conn)))
            return 0
        if args.cmd == "stats":
            return cmd_stats(conn)
        if args.cmd == "ingest":
            return cmd_ingest(conn, args)
        if args.cmd in ("feed", "run"):
            return cmd_feeds(conn, args)
        if args.cmd == "geocode":
            return cmd_geocode(conn, args.limite)
        if args.cmd == "duplicados":
            return cmd_duplicados(conn, args.limite)
        if args.cmd == "personas":
            return cmd_personas(conn, args.limite, args.dry_run)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
