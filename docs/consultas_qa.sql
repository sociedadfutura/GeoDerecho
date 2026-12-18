-- ============================================================================
-- Consultas de control de calidad · módulo Hechos
-- Ejecutar en Supabase → SQL Editor
-- ============================================================================

-- 1. Resumen general
select
  count(*)                                              as eventos,
  count(geom)                                           as con_geometria,
  count(*) filter (where geo_valida is false)           as geo_invalida,
  count(*) filter (where geocode_status = 'pendiente')  as pendientes,
  count(*) filter (where geocode_status = 'revisado')   as revisados,
  coalesce(sum(muertes), 0)                             as muertes
from public.eventos;

-- 2. Pendientes con foto (para revisar en orden)
select e.id, e.titulo, e.direccion_texto, e.municipio, e.departamento,
       e.lat, e.lon, e.fecha_evento, count(m.id) as fotos
from public.eventos e
left join public.evento_medios m on m.evento_id = e.id
where e.geocode_status = 'pendiente'
group by e.id
order by e.created_at
limit 100;

-- 3. Coordenadas sospechosas (fuera de Nicaragua o sin punto)
select id, titulo, direccion_texto, pais, lat, lon,
       datos->>'_fuera_nicaragua' as fuera
from public.eventos
where geo_valida is false
   or datos->>'_fuera_nicaragua' = 'true'
order by id;

-- 4. Eventos sin ninguna foto
select e.id, e.titulo, e.direccion_texto
from public.eventos e
where not exists (select 1 from public.evento_medios m where m.evento_id = e.id)
order by e.id;

-- 5. Aprobar un evento (mover el punto y publicarlo)
--    La geometría se recalcula sola desde lat/lon.
update public.eventos
set lat = 12.1364,
    lon = -86.2514,
    geocode_status = 'revisado',
    geocode_fuente = 'manual',
    geocode_precision = 'calle',
    updated_at = now()
where id = 1;

-- 6. Rechazar un evento (no aparecerá en el mapa público)
update public.eventos
set geocode_status = 'rechazado', updated_at = now()
where id = 1;

-- 7. Dejar constancia de la revisión
insert into public.qa_reviews
  (evento_id, usuario, decision, lat_anterior, lon_anterior, lat_nueva, lon_nueva, comentario)
select id, 'elvis', 'corregido', lat, lon, 12.1364, -86.2514, 'Punto ajustado a la dirección'
from public.eventos where id = 1;

-- 8. Distribución por tipo y gravedad
select tipo_suceso, gravedad, count(*)
from public.eventos
group by 1, 2
order by 3 desc;

-- 9. Cobertura por departamento
select coalesce(departamento, '(sin departamento)') as departamento,
       count(*) as eventos,
       count(*) filter (where geocode_status = 'revisado') as revisados
from public.eventos
group by 1
order by 2 desc;

-- 10. Tamaño de las fotos en Storage
select count(*) as objetos,
       pg_size_pretty(sum((metadata->>'size')::bigint)) as tamano
from storage.objects
where bucket_id = 'hechos-medios';

-- 11. Posibles duplicados (misma fecha y dirección)
select fecha_evento::date, direccion_texto, count(*) as n
from public.eventos
where direccion_texto is not null
group by 1, 2
having count(*) > 1
order by n desc
limit 50;
