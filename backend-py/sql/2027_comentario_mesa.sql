-- Sálvia 1.9.5: comentário da mesa.
-- Rode no SQL Editor do Supabase ANTES de publicar o servidor novo. Pode rodar mais de uma vez.

ALTER TABLE pdv."Order" ADD COLUMN IF NOT EXISTS "note" VARCHAR(140);

-- Tem que aparecer uma linha: note | character varying
SELECT column_name, data_type FROM information_schema.columns
WHERE table_schema = 'pdv' AND table_name = 'Order' AND column_name = 'note';
