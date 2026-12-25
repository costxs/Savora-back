-- Observação do item ("sem cebola"), mostrada no app, na comanda e na conta.
-- Rode no SQL Editor do Supabase ANTES de publicar o backend com esta coluna.
-- Pode ser executado mais de uma vez.
ALTER TABLE pdv."OrderItem" ADD COLUMN IF NOT EXISTS "observation" VARCHAR(140);
