-- Email dos usuários (login por email ou por @restaurante + usuário).
-- Rode no SQL Editor do Supabase ANTES de publicar o backend que usa a coluna.
-- Pode rodar mais de uma vez.
ALTER TABLE pdv."User" ADD COLUMN IF NOT EXISTS "email" VARCHAR(254);

-- Um email só pode pertencer a uma conta, sem diferenciar maiúsculas.
CREATE UNIQUE INDEX IF NOT EXISTS "User_email_lower_key" ON pdv."User" (lower("email"));
