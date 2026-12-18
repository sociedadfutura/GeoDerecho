-- ============================================================================
-- 008 · Coherencia entre la edad y la marca de menor en evento_personas
-- ============================================================================

-- Corrige cualquier fila heredada que contradiga la regla (edad < 18 => menor).
update public.evento_personas
set es_menor = (edad < 18)
where edad is not null and es_menor <> (edad < 18);

alter table public.evento_personas
  drop constraint if exists evento_personas_edad_menor_check;

alter table public.evento_personas
  add constraint evento_personas_edad_menor_check
  check (edad is null or es_menor = (edad < 18));

-- Listado interno de menores por hecho.
create index if not exists evento_personas_menores_idx
  on public.evento_personas (evento_id) where es_menor;

comment on constraint evento_personas_edad_menor_check on public.evento_personas is
  'Si hay edad, es_menor se deriva de ella (edad < 18).';

-- ============================================================================
-- FIN 008
-- ============================================================================
