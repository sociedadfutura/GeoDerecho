-- ============================================================================
-- 003 · Optimización de medios
-- Guarda el tamaño/formato original para auditar la recompresión.
-- ============================================================================

alter table public.evento_medios
  add column if not exists bytes_original bigint,
  add column if not exists mime_original text,
  add column if not exists optimizado boolean not null default false,
  add column if not exists optimizado_at timestamptz;

create index if not exists evento_medios_optimizado_idx
  on public.evento_medios (optimizado);

comment on column public.evento_medios.bytes_original is
  'Tamaño del archivo original antes de recomprimir (solo la primera vez).';
comment on column public.evento_medios.mime_original is
  'MIME original antes de recomprimir.';
comment on column public.evento_medios.optimizado is
  'true cuando el archivo ya fue evaluado/recomprimido por scripts/optimize_media.py.';
