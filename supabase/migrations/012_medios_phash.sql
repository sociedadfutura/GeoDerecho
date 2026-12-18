-- ============================================================================
-- 012 · Huella perceptual de las fotos para no guardar duplicados visuales
-- ============================================================================

alter table public.evento_medios
  add column if not exists phash text;

create index if not exists evento_medios_phash_idx
  on public.evento_medios (evento_id, phash);

comment on column public.evento_medios.phash is
  'dHash perceptual en hex: detecta la misma imagen con otro tamaño o URL.';

-- ============================================================================
-- FIN 012
-- ============================================================================
