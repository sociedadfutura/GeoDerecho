# GeoDerecho · Hechos

Pipeline para **descubrir hechos noticiosos, extraer sus datos, descargar imágenes, georreferenciarlos de forma aproximada y someterlos a control de calidad** en el proyecto Supabase `GeoDerecho`.

## Estado actual de la base (verificado)

El proyecto **ya contiene** información geoespacial que este módulo debe respetar e integrar:

| Tabla | Registros | Contenido |
|---|---:|---|
| `NIC_SITU_FOTO` | 99.780 | Situaciones con imágenes (EPSG:32616) |
| `gd_mv_situ` | 99.632 | Vista materializada de situaciones |
| `NIC_REGIMEN_ESPECIAL` | 13.296 | Polígonos de régimen especial (32616) |
| `NIC_BARRIO_COM` | 10.607 | Barrios/comarcas (32616) |
| `gd_mv_regimen` + `gd_mv_regimen_lo` | 10.565 c/u | Vistas de régimen |
| `gd_mv_barrio` + `gd_mv_barrio_lo` | 8.241 c/u | Barrios (EPSG:3857) |
| `gd_mv_fallas` / `NIC_FALLAS_SISMICAS` | 3.146 | Fallas sísmicas |
| `gd_stats_cache` | 1 | Caché de estadísticas |
| RPC | — | `gd_stats`, `gd_mvt`, `gd_refresh_stats`, `rls_auto_enable` |

Esto permite un geocodificador **propio**: cruzar el barrio/municipio mencionado en la noticia con `gd_mv_barrio` / `NIC_BARRIO_COM` y obtener un punto aproximado dentro del polígono, sin depender solo de servicios externos.

## Arquitectura

```
 Fuentes                Ingesta                 Extracción              Geocodificación
 ───────                ───────                 ──────────              ───────────────
 RSS / sitemaps  ──►  descarga HTML  ──►  trafilatura (texto)  ──►  diccionario barrios
 APIs (YouTube,        (requests/httpx)      reglas + LLM opcional      (gd_mv_barrio)
 Telegram, X)                                  ↓ JSON estructurado       + Nominatim/ArcGIS
 Entrada manual                                                          ↓
                                                                    confianza + estado
        │                                                                  │
        ▼                                                                  ▼
 Supabase Storage  ◄── imágenes (hash, dedupe, créditos)          Postgres: eventos,
 (bucket hechos-medios)                                            artículos, medios,
        │                                                          geocode_cache
        ▼                                                          │
   Web QA (MapLibre + Supabase Auth): mover punto, aprobar/rechazar ◄┘
        │
        ▼
   eventos_mapa (solo revisados) → visor público / dashboard
```

## Modelo de datos nuevo

- `fuentes` — medios y cuentas de origen (RSS, X, Facebook, Telegram, YouTube).
- `articulos` — una fila por URL; texto extraído y hash para no reprocesar.
- `eventos` — el hecho: tipo, fecha, dirección original, departamento/municipio/barrio, punto 4326 y 32616, estado de geocodificación, víctimas/muertes/heridos, nombres (sensibles) y `datos` JSONB.
- `evento_medios` — imágenes en Storage con hash único para deduplicar.
- `geocode_cache` — evita repetir consultas y costos.
- `scrape_runs` — observabilidad de cada corrida.
- `qa_reviews` — historial de tu revisión (quién, cuándo, punto anterior/nuevo).
- `eventos_mapa` — vista pública: solo eventos con `geocode_status = 'revisado'`.

## Flujo de calidad

```
pendiente → sin_direccion
          → automatico → (tu revisión) → revisado  → visible en el mapa
                                       → rechazado
```

La dirección textual **nunca se sobrescribe**; el punto es una interpretación con proveedor, precisión y puntaje. Cada corrección queda auditada en `qa_reviews`.

## Fuentes: qué sí y qué no

**Sí (estable y legal):**
- RSS y sitemaps de medios nicaragüenses.
- APIs oficiales: YouTube Data API, X API, Telegram (canales públicos vía preview/web), Facebook Graph API para páginas propias o autorizadas.
- Carga manual de URLs.

**Con cuidado:**
- Facebook/Instagram: el scraping directo viola sus términos y se bloquea con facilidad. Usar Graph API, herramientas de monitoreo autorizadas o entrada manual.
- X/Twitter: API de pago; sin ella, solo embeds públicos.

Cada nota debe guardar **URL, medio, fecha y crédito de la imagen**. Para uso público, revisar derechos de autor de las fotos.

## Privacidad

Los datos incluyen nombres de víctimas y presuntos victimarios, edades, direcciones y fotos. Para productos públicos:
- El público **no** accede a las tablas base ni al bucket: solo a la vista saneada `eventos_mapa` (sin nombres, sin detalle, sin dirección exacta y con el punto redondeado a ~1 km).
- Las fotos están en el bucket **privado** `hechos-medios`; requieren sesión autenticada o URL firmada.
- Publicar solo agregados o eventos sin datos personales.
- Valorar pseudonimización antes de abrir cualquier capa al público.

## Puesta en marcha

1. **Aplicar el esquema** (una vez): copiar `supabase/migrations/001_hechos_schema.sql` en el SQL Editor de Supabase y ejecutar.
   - La contraseña de Postgres proporcionada **no autenticó**; si prefieres que las migraciones se apliquen por código, hay que resetearla o usar un Personal Access Token.
2. **Configurar entorno**:
   ```powershell
   copy .env.example .env   # y completar
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
3. **Probar conexión**:
   ```powershell
   .\.venv\Scripts\python.exe scripts\check_connection.py
   ```
4. **Procesar una URL de prueba** (cuando el pipeline esté instalado):
   ```powershell
   .\.venv\Scripts\python.exe -m pipeline.cli ingest "https://..."
   ```

## Fase 1 · Migración de la geodatabase (ejecutada)

Se migró la Survey123 `a84aa9ec-….gdb` al módulo `hechos`:

| Dato | Cantidad |
|---|---:|
| Eventos | 2.868 |
| Con geometría | 2.866 |
| Fotos | 6.246 (702,7 MB) |
| Eventos con foto | 2.730 |
| Muertes registradas (suma) | 2.653 |

- Los 62 campos originales se conservan en `eventos.datos` (JSONB).
- La geometría se genera desde `lat/lon` en 4326 y 32616.
- Todo entra como `geocode_status = 'pendiente'` para tu revisión.
- Las fotos viven en el bucket **privado** `hechos-medios`.
- Proceso idempotente y reanudable: `scripts/migrar_todo.ps1`.

## Fase 2 · Geoportal y control de calidad (ejecutada)

Geoportal local en **http://127.0.0.1:8000** con:

- Mapa MapLibre con las 2.866 coordenadas, agrupadas por tipo y zoom.
- Filtros por tipo, gravedad, departamento, estado de QA y texto libre.
- Ficha de cada hecho: fecha, lugar, dirección, muertes/heridos, subtipo,
  víctimas, detalle, **enlace a la nota original** y **galería de fotos**.
- Fotos servidas por el backend desde el bucket privado (la secret key nunca
  llega al navegador).
- QA en la misma ficha: **Aprobar**, **Rechazar** o **Reubicar** el punto en el
  mapa. Cada decisión queda auditada en `qa_reviews`.
- Al aprobar, el hecho pasa a `revisado` y aparece en la vista pública
  `eventos_mapa` con el punto redondeado a ~1 km.

```powershell
.\scripts\run_portal.ps1
# → http://127.0.0.1:8000
```

Detalle de la API y atajos en [`docs/portal.md`](docs/portal.md).

## Fase 2b · Gestión, formulario y reportes públicos (ejecutada)

El portal pasó de visor a herramienta de gestión, adaptando la «Guía B» al
stack existente (FastAPI + Supabase/PostGIS, sin reescribir en Next.js).

- **Cuentas y sesiones**: contraseñas con `scrypt`, cookie `httpOnly`, bloqueo
  tras 5 fallos en 15 minutos, permisos sueltos por cuenta (roles como
  combinaciones en la interfaz).
- **Formulario de hechos** en 4 pasos: datos, ubicación (clic en mapa),
  fotos y resumen. Permite crear y editar, y con permiso publicar.
- **Fotos del formulario**: se comprimen en el navegador y el servidor las
  revalida (magic bytes + WebP/JPEG 1600 px) antes de subirlas al bucket.
- **Eliminar es reversible**: borrado lógico y papelera con «Restaurar».
- **Reportes públicos** en `/reportar`: el ciudadano envía un hecho y queda en
  `reportes_publicos`; un moderador lo aprueba (se crea el evento) o lo rechaza
  con motivo. Captcha Turnstile opcional y límite por IP.
- **Bitácora**: cada alta, edición, foto, publicación, aprobación y cambio de
  cuentas queda registrada con quién y cuándo.
- **Ajustes en la base**: máximo de fotos, tamaño, contacto obligatorio y
  captcha se cambian sin publicar código.

La primera vez, el portal pide **crear la cuenta administradora** (solo desde
el propio equipo). No hay registro abierto: las demás cuentas las crea un
administrador.

### Optimización de consumo (aplicada)

Para no agotar el plan gratuito de Supabase:

| Medida | Antes | Después |
|---|---:|---:|
| Fotos (WebP/JPEG q80, máx. 1.600 px) | 703 MB | ~350 MB |
| `GET /api/eventos` en la red | 1,8 MB | ~224 KB (gzip) |
| Puntos por carga | 2.866 | solo el `bbox` visible (~608 en Managua) |
| Miniaturas de listado | foto original | WebP 400 px (~20 KB) |

- `scripts/optimize_media.py` recomprime en lote de forma idempotente y
  conserva `bytes_original` para auditar. No gasta egress: usa la copia local.
- El backend cachea 60 s `/api/eventos`, `/api/filtros` y `/api/stats`.
- La ficha carga `?w=1200` y la imagen completa solo al abrirla.

## Fase 3 · Ingesta automática de noticias (ejecutada)

Pipeline en `pipeline/` que llena los hechos desde feeds RSS y los deja para
revisión:

- Descubrimiento de feeds verificados (Artículo 66, Nicaragua Investiga, TN8,
  Nuevaya, Confidencial) y dedupe por URL canónica.
- Extracción con trafilatura y clasificación por reglas (tipo, gravedad,
  muertes/heridos, lugar, fecha).
- Geocodificación aproximada: polígono de barrio → centro del municipio →
  centroide del departamento → Nominatim con caché.
- Foto de la nota comprimida y guardada en Storage.
- Todo entra como `geocode_status = 'automatico'`; nada se publica solo.

```powershell
.\.venv\Scripts\python.exe -m pipeline.cli run --horas 48 --limite 30 --dry-run
.\.venv\Scripts\python.exe -m pipeline.cli run --horas 48 --limite 30
.\scripts\ingestar.ps1    # tarea diaria
```

Detalle de comandos, reglas y límites en [`docs/pipeline.md`](docs/pipeline.md).

## Hoja de ruta

| Fase | Entregable | Estado |
|---|---|---|
| 0 | Esquema SQL + bucket + repositorio | ✅ |
| 1 | Migración Survey123 (2.868 hechos + 6.246 fotos) | ✅ |
| 2 | Geoportal con mapa, fichas, fotos, fuente y QA | ✅ |
| 2b | Gestión: cuentas, formulario, reportes públicos y bitácora | ✅ |
| 3 | Ingesta automática de noticias (RSS/sitemap) + extracción + geocodificación | ✅ |
| 4 | Redes sociales vía APIs + programación + alertas | siguiente |
| 5 | Dashboard público, análisis temporal/espacial y exportables | |

## Estructura

```
GeoDerecho/
├─ .env.example
├─ requirements.txt
├─ supabase/migrations/   # 001 esquema · 003 medios · 004 gestión · 005 reportes · 006 vista
├─ migration/            # exportación gdb → Supabase
├─ pipeline/             # compresión de imágenes e ingesta de noticias (Fase 3)
│  ├─ cli.py             # sincronizar · feed · ingest · run · geocode · stats
│  ├─ descubrir.py · fuentes.py
│  ├─ extraer.py · clasificar.py · geocodificar.py
│  ├─ imagenes.py · insertar.py · procesar.py
│  └─ media.py · db.py · http.py · texto.py
├─ portal/               # geoportal + QA + gestión (FastAPI + MapLibre)
│  ├─ app.py             # mapa, fichas, fotos y QA
│  ├─ auth.py            # cuentas, sesiones y permisos
│  ├─ api_gestion.py     # formulario, cuentas, bitácora y moderación
│  ├─ api_publico.py     # reportes ciudadanos
│  ├─ db.py · config.py · cache.py · constantes.py · storage.py
│  └─ static/            # index, gestion.js, reportar.html/js, estilos
├─ scripts/
│  ├─ check_connection.py
│  ├─ apply_migrations.py
│  ├─ optimize_media.py
│  ├─ migrar_todo.ps1
│  ├─ ingestar.ps1
│  └─ run_portal.ps1
└─ docs/
   ├─ consultas_qa.sql
   ├─ pipeline.md
   └─ portal.md
```

## Seguridad

- La **secret key** tiene acceso total a la base: solo en el backend, nunca en el navegador.
- La **publishable key** es la única que puede ir en la web.
- Las claves compartidas por chat deben **rotarse** y guardarse solo en `.env` (ignorado por git).
- Las contraseñas se guardan con `scrypt` y sal; del token de sesión solo vive su hash.
- El formulario público nunca escribe en `eventos`: entra a `reportes_publicos` y pasa por moderación.
- Antes de publicar, revisar RLS y derechos de imagen.
