# Migración Survey123 → Supabase

Migra la geodatabase `a84aa9ec-….gdb` (proyecto `_Hechos`) al módulo `hechos` de Supabase:
**2.868 eventos + 6.246 fotos (702,7 MB)**.

## Comandos

```powershell
# 1. Exportar la gdb a staging local (una vez)
.\.venv\Scripts\python.exe migration\export_gdb.py

# 2. Cargar eventos (idempotente)
.\.venv\Scripts\python.exe migration\load_supabase.py --skip-upload

# 3. Subir fotos y registrar medios (idempotente, reanudable)
.\.venv\Scripts\python.exe migration\load_supabase.py --skip-events

# 4. Verificar
.\.venv\Scripts\python.exe migration\load_supabase.py --verify-only
```

## Archivos generados

| Archivo | Contenido |
|---|---|
| `data/staging/eventos.ndjson` | 2.868 eventos normalizados |
| `data/staging/attachments/<guid>/<id>.jpg` | 6.246 fotos |
| `data/staging/attachments.ndjson` | Manifiesto con hash, mime, tamaño y orden |
| `data/staging/resumen.json` | Totales y controles |
| `data/staging/upload_failures.ndjson` | Solo si alguna subida falla |

## Mapeo de campos

| Survey123 | Destino |
|---|---|
| `globalid` | `eventos.origen_id` (clave de idempotencia) |
| `suceso` | `tipo_suceso` (`transito`, `accidental`, `asesinato`…) |
| `categoria_asesinato` / `categoria_robo` / `causa` | `subtipo` |
| `gravedad_` | `gravedad` (`muerte`, `alta`, `media`, `baja`) |
| `fecha_y_hora_aprox_del_incident` | `fecha_evento` (zona horaria UTC-6) |
| `direcci_n` | `direccion_texto` (nunca se sobrescribe) |
| `ciudad` | `municipio` |
| `departamento` | `departamento` |
| `total_de_muertes_*` | `muertes` (suma) |
| `nombre_de_v_ctima` | `victimas_nombres` |
| `nombre_de_victimario` | `victimarios_nombres` |
| `direcci_n_1_url` / `direcci_n_2_url_` | `fuente_url` |
| Todos los 62 campos | `datos` (JSONB, sin pérdida) |
| `SHAPE@XY` | `lat` / `lon` (la geometría se genera sola) |

## Criterios aplicados

- **Geometría derivada:** `geom` (4326) y `geom_utm` (32616) son columnas generadas desde `lat`/`lon`. No se pueden desincronizar.
- **Estado inicial:** todo entra como `geocode_status = 'pendiente'`, `geocode_fuente = 'survey123'`, para tu revisión.
- **Coordenadas dudosas:** `(0,0)` se descarta (`lat/lon = null`, `geo_valida = false`). Las coordenadas fuera de Nicaragua se conservan y se marca `_fuera_nicaragua` en `datos`.
- **País:** se deduce por coordenada y por `departamento_other`; 52 registros quedan fuera de Nicaragua (Costa Rica, México, EE. UU., etc.).
- **Fotos:** se guardan en `hechos-medios/eventos/{evento_id}/{attachment_id}.{ext}`, con SHA-256 para deduplicar y el nombre original en `descripcion`.
- **Idempotencia:** eventos por `(origen, origen_id)`; medios por `(evento_id, origen_id)`. Se puede repetir sin duplicar.

## Resultado de la exportación

```
eventos:                    2.868
eventos sin coordenada:         2
eventos fuera de Nicaragua:    52
muertes totales (suma):     2.653
adjuntos:                   6.246
tamaño:                   702,7 MB
eventos con foto:           2.730
máx. fotos por evento:          8
adjuntos huérfanos:             0
```

## Después de migrar

Los eventos **no aparecen en el mapa público** hasta que cambies `geocode_status` a `revisado`. Puedes revisarlos por SQL o, en la Fase 2, con la web de control de calidad (MapLibre).

Consulta rápida para ver pendientes con foto:

```sql
select e.id, e.titulo, e.direccion_texto, e.municipio, e.departamento,
       count(m.id) as fotos
from public.eventos e
left join public.evento_medios m on m.evento_id = e.id
where e.geocode_status = 'pendiente'
group by e.id
order by e.created_at
limit 50;
```
