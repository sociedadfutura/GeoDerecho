# Geoportal de hechos

Aplicación local para explorar los hechos migrados, corregir su ubicación,
capturar hechos nuevos y moderar reportes del público.

```powershell
.\scripts\run_portal.ps1
```

Abre **http://127.0.0.1:8000**. El servidor escucha solo en `127.0.0.1` y usa la
secret key desde `.env`; el navegador nunca la recibe.

## Primer uso y cuentas

La primera vez el portal pide **crear la cuenta administradora** (solo se
permite desde el propio equipo). No hay registro abierto: después, un
administrador crea las demás cuentas en **Usuarios** y entrega una contraseña
temporal que debe cambiarse al entrar.

- Contraseñas con `scrypt` y sal; nunca se guardan en claro.
- Sesión en cookie `httpOnly` de 24 h; en la base solo vive el hash del token.
- Bloqueo tras 5 intentos fallidos en 15 minutos.
- Cada cuenta tiene una lista de permisos; los «roles» son combinaciones
  predefinidas (Administrador, Editor, Revisor, Solo lectura).

| Permiso | Permite |
|---|---|
| `eventos.ver` | Ver mapa, lista, ficha y fotos |
| `eventos.crear` | Capturar hechos nuevos |
| `eventos.editar` | Modificar hechos y sus fotos |
| `eventos.eliminar` | Eliminar (borrado reversible) y restaurar |
| `eventos.publicar` | Aprobar, reubicar y publicar |
| `eventos.ver_reservado` | Ver nombres de víctimas/victimarios |
| `reportes.moderar` | Aprobar o rechazar reportes públicos |
| `bitacora.ver` | Ver la bitácora |
| `usuarios.gestionar` | Cuentas, permisos y ajustes |
| `ajustes.gestionar` | Cambiar ajustes del portal |
| `ingesta.ejecutar` | Lanzar y cancelar la ingesta de noticias |

## Qué muestra

- **Mapa** con clustering: al acercar, los grupos se separan en puntos.
- **Color por tipo**: tránsito, accidental, asesinato, robo, tráfico, violencia,
  violación, ambiental y otro.
- **Buscador** por título, dirección, municipio o barrio.
- **Filtros** por tipo, gravedad, departamento y estado de QA.
- **Lista lateral** sincronizada con el mapa; al pulsar un hecho se centra y
  abre su ficha.
- **Ficha** con fecha, lugar, dirección registrada, muertes, heridos, subtipo,
  víctimas, detalle, **enlace a la nota** y **galería de fotos**.
- **QA**: aprobar, reubicar o rechazar.

## Formulario de hechos

**+ Nuevo hecho** abre un asistente de 4 pasos:

1. **Datos**: título, tipo, gravedad, subtipo, fecha y precisión, detalle,
   muertes/heridos/víctimas, enlace de la fuente y datos reservados (nombres).
2. **Ubicación**: clic en el mapa o coordenadas; departamento, municipio, barrio
   y dirección textual (que nunca se sobrescribe).
3. **Fotos**: se comprimen en el navegador y el servidor las revalida
   (magic bytes + WebP/JPEG 1600 px) antes de subirlas al bucket.
4. **Resumen**: guardar como pendiente o, con permiso, publicar de una vez.

Desde la ficha: **Editar**, **Agregar foto**, **Publicar** y **Eliminar**.
Eliminar es lógico: el hecho va a la **papelera** (dentro de Bitácora) y se
puede restaurar.

### Personas del hecho

En el bloque reservado del formulario se registran las personas una por una:
nombre, rol (víctima, agresor, accidentado, desaparecido, testigo, otro),
condición (fallecido, herido, ileso, desaparecido, desconocido), edad, sexo,
marca de menor de edad y notas.

- Viven en la tabla `evento_personas` (una fila por persona).
- La **edad es obligatoria** al marcar «Menor»; si hay edad, la marca se deriva
  de ella (`edad < 18`) y la API rechaza una marca contradictoria.
- Son **dato reservado**: la API solo las devuelve con
  `eventos.ver_reservado`; nunca aparecen en `eventos_mapa`.
- `victimas_nombres` / `victimarios_nombres` se regeneran desde las personas
  al guardar, para que los consumidores antiguos sigan funcionando.
- El relleno histórico desde el Survey123:
  `.\.venv\Scripts\python.exe migration\backfill_personas.py [--dry-run]`.
  Con `--actualizar` completa edad, marca de menor y condición en las filas
  existentes (sin duplicarlas).

## Reportes del público

La página `/reportar` no pide sesión. El visitante describe el hecho, marca un
punto opcional, adjunta hasta N fotos y puede dejar contacto (solo lo ve el
equipo).

- El reporte entra a `reportes_publicos` en estado `pendiente`; **nunca**
  escribe directo en `eventos`.
- Captcha Turnstile si están configuradas sus claves, límite de envíos por IP y
  una trampa para bots.
- En **Reportes**, un moderador revisa fotos y datos, ajusta el punto y
  **aprueba** (se crea el hecho) o **rechaza** con motivo.

## Control de calidad

| Acción | Efecto |
|---|---|
| **Aprobar** | `geocode_status = 'revisado'`. Aparece en `eventos_mapa`. |
| **Reubicar** → clic en el mapa → **Guardar y aprobar** | Actualiza `lat/lon`, marca `geocode_fuente = 'manual'` y aprueba. |
| **Rechazar** | `geocode_status = 'rechazado'`. No se publica. |

Cada acción inserta una fila en `qa_reviews` con el punto anterior y el nuevo,
y en `bitacora` con la cuenta que la hizo.

La vista pública no expone nombres, detalle ni dirección exacta, y redondea el
punto a 2 decimales (~1 km).

## Ingesta de noticias desde el portal

El botón **Ingesta** (permiso `ingesta.ejecutar`) lanza el pipeline desde la
web: fechas opcionales (rango), límite, reprocesar y dry-run. La ventana muestra
el progreso, el resumen y permite cancelar.

- Corre como un **subproceso** de `pipeline.cli`, no dentro del proceso del portal.
- El estado se guarda en `ingesta_trabajos` y la salida en `logs/ingesta_{id}.log`.
- Solo puede haber una ingesta activa a la vez.
- Sin fechas procesa las últimas 48 h; con rango, solo ese rango (America/Managua).

## Bitácora y ajustes

- **Bitácora**: quién, cuándo, acción, entidad y los datos antes/después.
  Incluye altas, ediciones, fotos, publicaciones, aprobaciones, cuentas,
  permisos y ajustes.
- **Papelera**: hechos eliminados, con botón de restaurar.
- **Ajustes** (en la base, `public.ajustes`): máximo de fotos interno/público,
  tamaño máximo, si el reporte exige contacto y el modo del captcha. Se
  cambian desde **Usuarios → ajustes** (o por SQL) sin publicar código.

## API

Todas las rutas `/api/*` exigen sesión salvo las públicas indicadas.
Las escrituras en formato JSON llevan `Content-Type: application/json`.

### Sesión

| Ruta | Uso |
|---|---|
| `GET /api/auth/estado` | ¿Hay cuentas? ¿Quién soy? Roles y permisos |
| `POST /api/auth/bootstrap` | Crea la primera cuenta (solo desde `127.0.0.1`) |
| `POST /api/auth/login` | `{"usuario","password"}` → cookie de sesión |
| `POST /api/auth/logout` | Cierra la sesión |
| `POST /api/auth/password` | `{"actual","nueva"}` |

### Hechos

| Ruta | Uso |
|---|---|
| `GET /api/eventos` | GeoJSON filtrable (mismos filtros que la web) |
| `GET /api/eventos?bbox=oeste,sur,este,norte` | Solo el área visible |
| `GET /api/eventos/{id}` | Ficha completa + medios |
| `POST /api/eventos` | Crear (`publicar: true` opcional; `personas` opcional) |
| `PUT /api/eventos/{id}` | Editar campos enviados (`personas` reemplaza la lista) |
| `DELETE /api/eventos/{id}` | Borrado lógico |
| `POST /api/eventos/{id}/restaurar` | Deshacer el borrado |
| `POST /api/eventos/{id}/publicar` | Pasar a `revisado` |
| `POST /api/eventos/{id}/medios` | Subir foto (multipart `archivo`) |
| `DELETE /api/eventos/{id}/medios/{media_id}` | Borrar foto |
| `POST /api/eventos/{id}/revisar` | `{"decision":"aprobado\|corregido\|rechazado"}` |
| `GET /api/catalogos` | Tipos, gravedad, departamentos, barrios y ajustes |

### Gestión

| Ruta | Uso |
|---|---|
| `GET /api/cuentas` · `POST /api/cuentas` · `PUT /api/cuentas/{id}` | Cuentas y permisos |
| `POST /api/cuentas/{id}/password` | Contraseña temporal |
| `GET /api/bitacora` | Movimientos (filtros `entidad`, `entidad_id`, paginación) |
| `GET /api/eventos-eliminados` | Papelera |
| `GET /api/ajustes` · `PUT /api/ajustes/{clave}` | Ajustes |
| `POST /api/ingesta` | Lanzar una corrida (fechas, límite, reprocesar, dry-run) |
| `GET /api/ingesta` · `GET /api/ingesta/{id}` | Lista y estado con la salida |
| `POST /api/ingesta/{id}/cancelar` | Cancelar la corrida en curso |
| `GET /api/reportes?estado=` | Cola de moderación |
| `GET /api/reportes/{id}/foto/{n}` | Foto del reporte (solo moderadores) |
| `POST /api/reportes/{id}/aprobar` | Crea el hecho desde el reporte |
| `POST /api/reportes/{id}/rechazar` | `{"motivo"}` obligatorio |

### Públicas

| Ruta | Uso |
|---|---|
| `GET /reportar` | Página del formulario ciudadano |
| `GET /api/publico/catalogos` | Tipos, departamentos, límites y captcha |
| `POST /api/publico/reportes` | Enviar reporte (multipart) |
| `GET /api/health` | Salud (lee la base; sirve de keep-alive) |

### Rendimiento

- **Gzip** activo: `GET /api/eventos` pasa de ~1,8 MB a ~224 KB en la red.
- **Caché en memoria (60 s)** para `/api/eventos`, `/api/filtros` y
  `/api/stats`; se invalida al cambiar un hecho.
- **Solo área visible**: el frontend envía `bbox` en cada movimiento del mapa.
- **Miniaturas**: la lista usa `?w=400`; la galería usa `?w=1200` y la imagen
  completa solo al abrir la ficha.

## Optimización de fotos

`scripts/optimize_media.py` recomprime las fotos ya migradas sin gastar egress
(lee los originales de `data/staging/attachments`):

```powershell
# Ver el ahorro sin tocar nada
.\.venv\Scripts\python.exe scripts\optimize_media.py --dry-run --limit 200

# Aplicar a todas las pendientes
.\.venv\Scripts\python.exe scripts\optimize_media.py --workers 8
```

- Convierte a **WebP/JPEG calidad 80**, máximo **1.600 px**.
- Conserva el original si ya pesa menos (no empeora calidad ni tamaño).
- Genera miniaturas de **400 px** en `data/cache/thumbs/`.
- Actualiza `evento_medios` (`bytes`, `mime`, `hash`, `optimizado`) y guarda
  `bytes_original`/`mime_original` para auditar.
- Es **idempotente**: omite las fotos con `optimizado = true`.

## Atajos

- `Esc`: cerrar la ficha o el modal abierto.
- Rueda / doble clic: zoom.
- «Limpiar filtros»: vuelve a todos los hechos.

## Despliegue

El portal está pensado para uso **local o interno**. Para abrirlo al público:

1. Publicar el sitio y la API con HTTPS (Vercel, VPS o similar) y poner
   `Secure` en la cookie (se activa solo con HTTPS).
2. Configurar las claves de Turnstile antes de abrir `/reportar` al público.
3. Mantener la secret key solo en el servidor y RLS activo en todas las tablas.
4. Programar un ping diario a `/api/health` para que Supabase no pause el
   proyecto gratuito.
5. Revisar derechos de imagen antes de publicar fotos.
