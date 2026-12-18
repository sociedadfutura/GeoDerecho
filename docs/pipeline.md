# Pipeline de ingesta de noticias (Fase 3)

Descubre notas en feeds RSS, extrae sus datos, las clasifica, las ubica de forma
aproximada, guarda una foto y las deja en el geoportal como **automático** para
tu revisión.

```
RSS → articulos → extraer (trafilatura) → clasificar (reglas)
    → geocodificar (barrio/municipio/departamento/Nominatim)
    → eventos (automatico) → foto en Storage
```

## Comandos

```powershell
# Activa/actualiza los feeds verificados en public.fuentes
.\.venv\Scripts\python.exe -m pipeline.cli sincronizar

# Solo descubre notas (no crea hechos)
.\.venv\Scripts\python.exe -m pipeline.cli feed --horas 48

# Ensayo: no escribe nada en la base
.\.venv\Scripts\python.exe -m pipeline.cli run --horas 48 --limite 10 --dry-run

# Corrida real: últimas 48 h, máximo 30 notas
.\.venv\Scripts\python.exe -m pipeline.cli run --horas 48 --limite 30

# Por rango de fechas (America/Managua, ambas inclusive; procesa todo el rango)
.\.venv\Scripts\python.exe -m pipeline.cli run --desde 2026-12-01 --hasta 2026-12-10

# Rango + reintentar notas ya clasificadas como sin_evento o error
.\.venv\Scripts\python.exe -m pipeline.cli run --desde 2026-12-01 --hasta 2026-12-10 --reprocesar

# Listar posibles hechos duplicados (solo lectura)
.\.venv\Scripts\python.exe -m pipeline.cli duplicados --limite 50

# Procesa una URL concreta (útil para una nota que el pipeline no vio)
.\.venv\Scripts\python.exe -m pipeline.cli ingest "https://..."

# Reintenta ubicar hechos del scraping que quedaron sin punto
.\.venv\Scripts\python.exe -m pipeline.cli geocode --limite 50

# Estado de artículos, hechos y corridas
.\.venv\Scripts\python.exe -m pipeline.cli stats
```

Desde el Programador de tareas:

```powershell
schtasks /create /tn "GeoDerecho ingesta" /sc daily /st 07:00 /tr "powershell -NoProfile -ExecutionPolicy Bypass -File D:\_Hechos\GeoDerecho\scripts\ingestar.ps1"
```

## Rangos de fecha

- `--desde YYYY-MM-DD` y `--hasta YYYY-MM-DD` (inclusive, día completo en
  America/Managua, UTC−6). No se mezclan con `--horas`.
- Con rango, `--limite` pasa a 0 (todo) por defecto; un dry-run se limita a 10
  para no descargar cientos de notas.
- El RSS solo conserva lo reciente: para fechas antiguas se intenta **WP REST**
  (`/wp-json/wp/v2/posts`) y, si falla, el **sitemap**. Si el medio no expone
  ninguno, su histórico no se puede recuperar.
- Repetir un rango no duplica: la clave única es la URL del artículo.
- Con un rango explícito solo se procesan notas de ese rango; la cola de otros
  días queda para otra corrida.
- `--reprocesar` reintenta las notas en estado `sin_evento` o `error` dentro de
  la ventana (no toca las descartadas por duplicado).

## Qué llena cada nota

| Campo | Regla |
|---|---|
| `tipo_suceso` | Diccionario de palabras por tipo; asesinato tiene prioridad si aparece «asesin/homicid/femicid» |
| `subtipo` | femicidio, atropello, volcamiento, motocicleta, abuso sexual… |
| `gravedad` | `muerte` si hay fallecidos; `alta` si hay heridos; `media` o `baja` según el texto |
| `muertes`, `heridos`, `victimas` | Regex con números («3 heridos», «dos fallecidos») |
| `departamento`, `municipio`, `barrio` | Gazetteer de los hechos existentes + alias (Caribe Sur → RACCS) |
| `direccion_texto` | Oración donde aparece el lugar, tal cual |
| `fecha_evento` | Fecha del artículo; «ayer» o una fecha escrita en el texto |
| `fuente_url` | URL de la nota |
| Foto | `og:image` o primera imagen, comprimida a WebP/JPEG 1600 px |
| Nombres y edades | Reglas sobre el texto («Juan Pérez (35 años)», «identificada como…») → `evento_personas`, marcados para revisar |

Se descarta como `sin_evento` lo que no parece un hecho: opinión, deportes,
farándula, caricaturas, notas de otro país sin relación local, informes
regionales. Las notas de una sola coincidencia débil tampoco entran.

## Ubicación aproximada (en este orden)

1. **Barrio** mencionado → polígono de `gd_mv_barrio` / `NIC_BARRIO_COM`
   (se elige el más cercano al municipio) → `ST_PointOnSurface`.
2. **Municipio** → centroide de los hechos existentes de ese municipio.
3. **Departamento** → centroide del departamento.
4. **Nominatim** → solo si hay lugar o dirección; se guarda en `geocode_cache`
   (1 consulta por segundo como máximo).

Todo entra como `geocode_status = 'automatico'` (o `sin_direccion` /
`pendiente` si no hay punto). **Nunca se publica solo**: tú lo revisas en la
ficha, ajustas el punto y apruebas.

## Duplicados

- La URL canónica es única en `articulos`.
- Un hecho con título muy parecido (±7 días y mismo municipio/departamento) no
  se duplica: se liga la URL al hecho existente.
- Un seguimiento posterior se fusiona en el hecho original (ver abajo).
- `pipeline.cli duplicados` lista pares sospechosos (misma persona o título
  parecido) sin fusionar nada, para revisarlos en el portal.

## Fotos y espacio

- Se guardan **todas las imágenes válidas** del artículo (filtradas y deduplicadas por hash).
- Solo se leen imágenes del cuerpo de la nota: fuera logos, íconos, avatares,
  banners y redes sociales; mínimo 280×180 px y proporción razonable.
- Además del hash exacto (sha256) se guarda un **phash perceptual** (dHash) en
  `evento_medios`: la misma foto con otro tamaño o URL no se repite.
- Se comprime cada imagen (WebP/JPEG calidad 80, máx. 1600 px la principal
  y 1200 px las secundarias).
- Bucket privado `hechos-medios`; se sirve por el proxy `/media/{id}`.
- Tope de cuota configurable en `ajustes.fotos.cuota_mb` (850 MB por defecto): al
  alcanzarlo se dejan de subir fotos y el resto de la ingesta continúa.

## Personas

- `pipeline/personas.py` detecta nombres propios con edad («Juan Pérez (35 años)»,
  «identificada como …», «detenido …») y los guarda en `evento_personas` con rol
  y condición inferidos del contexto cercano.
- Es heurístico: se guarda `fuente='scraping'` y la nota
  «Extraído automáticamente; revisar». Nunca sale en la vista pública.
- Para hechos ya guardados:
  `.\.venv\Scripts\python.exe -m pipeline.cli personas --limite 50 [--dry-run]`.

## URLs relacionadas y continuidad

- `articulos.evento_id` liga cada URL (original, republicación o seguimiento) a su hecho.
  La ficha las muestra como «Fuentes de esta noticia» y la lista del mapa marca
  «🔗 N» cuando un hecho tiene más de una; hay un filtro «Varias fuentes».
- La plataforma de cada URL es `fuentes.tipo` (rss, facebook, x, telegram…); hoy
  solo hay fuentes RSS activas.
- Si una noticia posterior habla del mismo caso, **se fusiona en el evento original**
  (sin límite de tiempo) en vez de crear otro punto:
  - solo rellena campos vacíos y toma el mayor en muertes/heridos;
  - agrega el texto nuevo al detalle como «Actualización (fecha)»;
  - suma las fotos y vuelve el hecho a `automatico` para revisión;
  - cada fusión queda en `evento_historial` y se puede **revertir** desde la ficha
    (restaura los campos y quita las fotos agregadas).
- La detección automática combina nombres de personas del hecho original con el
  texto nuevo, similitud del título y coincidencia de municipio/departamento. Un
  puntaje bajo no fusiona; todo queda para revisión humana.

## Revisión

En el geoportal: filtro **Estado QA → Automático**, abres la ficha y usas
**Siguiente →** para ir en cadena. En la ficha puedes corregir el punto,
**Editar** el contenido, URL o foto, **Publicar** o **Eliminar**.

## Tablas

| Tabla | Uso en esta fase |
|---|---|
| `fuentes` | Medios y su feed |
| `articulos` | Una fila por URL: texto, hash, estado (`nuevo` → `extraido` / `sin_evento` / `descartado` / `error`) |
| `eventos` | El hecho (origen `scraping`, `origen_id` = URL canónica) |
| `evento_medios` | Foto en Storage |
| `geocode_cache` | Respuestas de Nominatim y resultados |
| `scrape_runs` | Cada corrida: inicio, fin, estado, nuevos, errores y log |
