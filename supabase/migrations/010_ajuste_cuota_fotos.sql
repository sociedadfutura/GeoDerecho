-- ============================================================================
-- 010 · Ajuste del tope de almacenamiento para fotos de noticias
-- ============================================================================

insert into public.ajustes (clave, valor, descripcion) values
  ('fotos.cuota_mb', '850'::jsonb,
   'Tope de uso del bucket para fotos de noticias, en MB. Al alcanzarlo se dejan de subir fotos.')
on conflict (clave) do nothing;

-- ============================================================================
-- FIN 010
-- ============================================================================
