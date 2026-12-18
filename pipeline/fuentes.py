"""Catálogo de fuentes: sincroniza los feeds verificados y lista los activos."""
from __future__ import annotations

from psycopg import Connection

# Feeds comprobados (2026-12). Los medios caídos siguen inactivos en la tabla.
FEEDS_VERIFICADOS: dict[str, tuple[str, str]] = {
    "Artículo 66": ("https://www.articulo66.com", "https://www.articulo66.com/feed/"),
    "Nicaragua Investiga": ("https://nicaraguainvestiga.com", "https://nicaraguainvestiga.com/feed/"),
    "TN8": ("https://www.tn8.tv", "https://www.tn8.tv/feed/"),
    "Nuevaya": ("https://nuevaya.com.ni", "https://nuevaya.com.ni/feed/"),
    "Confidencial": ("https://confidencial.digital", "https://confidencial.digital/feed/"),
}


def sincronizar(conn: Connection) -> list[str]:
    """Activa/actualiza los feeds verificados. Devuelve los nombres tocados."""
    tocadas: list[str] = []
    with conn.cursor() as cur:
        for nombre, (base, feed) in FEEDS_VERIFICADOS.items():
            cur.execute("""
                insert into public.fuentes
                  (nombre, tipo, url_base, feed_url, activo, confianza, notas)
                values (%s, 'rss', %s, %s, true, 4, 'Feed verificado')
                on conflict (nombre) do update
                set tipo = 'rss', url_base = excluded.url_base,
                    feed_url = excluded.feed_url, activo = true
            """, (nombre, base, feed))
            tocadas.append(nombre)
    conn.commit()
    return tocadas


def activas(conn: Connection) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute("""
            select id, nombre, feed_url, url_base, confianza, tipo
            from public.fuentes
            where activo and (feed_url is not null or url_base is not null)
            order by id
        """)
        return cur.fetchall()


def por_url(conn: Connection, url: str) -> dict | None:
    with conn.cursor() as cur:
        cur.execute("""
            select id, nombre, feed_url, url_base, confianza, tipo
            from public.fuentes
            where url_base is not null and %s like url_base || '%%'
            order by length(url_base) desc limit 1
        """, (url,))
        return cur.fetchone()


def url_api(fuente: dict) -> str | None:
    base = (fuente.get("url_base") or "").rstrip("/")
    return f"{base}/wp-json/wp/v2/posts" if base else None


def urls_sitemap(fuente: dict) -> list[str]:
    base = (fuente.get("url_base") or "").rstrip("/")
    if not base:
        return []
    return [f"{base}/wp-sitemap.xml", f"{base}/sitemap.xml", f"{base}/sitemap_index.xml"]
