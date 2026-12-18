-- ============================================================================
-- 006 · La vista pública no muestra hechos eliminados (borrado lógico)
-- ============================================================================

create or replace view public.eventos_mapa as
select id,
       coalesce(tipo_suceso, 'otro') as tipo_suceso,
       subtipo,
       gravedad,
       ((case tipo_suceso
           when 'transito'  then 'Tránsito'
           when 'trafico'   then 'Tráfico'
           when 'violacion' then 'Violación'
           when 'asesinato' then 'Asesinato'
           when 'accidental' then 'Accidental'
           when 'robo'      then 'Robo'
           when 'violencia' then 'Violencia'
           when 'ambiental' then 'Ambiental'
           else 'Hecho'
         end) || ' · ' ||
        coalesce(municipio, departamento, 'Sin ubicación')) as titulo_publico,
       fecha_evento,
       departamento,
       municipio,
       barrio,
       round(lat::numeric, 2)::float8 as lat,
       round(lon::numeric, 2)::float8 as lon,
       extensions.st_setsrid(
         extensions.st_makepoint(round(lon::numeric, 2)::float8,
                                 round(lat::numeric, 2)::float8), 4326) as geom,
       'aproximado'::text as geocode_precision,
       muertes,
       heridos,
       (select count(*) from public.evento_medios m where m.evento_id = e.id) as n_medios
from public.eventos e
where geom is not null
  and geocode_status = 'revisado'
  and eliminado_en is null;

grant select on public.eventos_mapa to anon, authenticated;

-- ============================================================================
-- FIN 006
-- ============================================================================
