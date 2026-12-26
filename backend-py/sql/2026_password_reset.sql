-- Códigos de "esqueci minha senha". Só o hash do código fica gravado.
-- Rode no SQL Editor do Supabase ANTES de publicar o backend que usa a tabela.
-- Pode rodar mais de uma vez.
CREATE TABLE IF NOT EXISTS pdv."PasswordReset" (
  "id"        SERIAL PRIMARY KEY,
  "userId"    INTEGER NOT NULL REFERENCES pdv."User"("id") ON DELETE CASCADE,
  "codeHash"  VARCHAR(64) NOT NULL,
  "expiresAt" TIMESTAMP(3) NOT NULL,
  "attempts"  INTEGER NOT NULL DEFAULT 0,
  "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS "PasswordReset_userId_idx" ON pdv."PasswordReset" ("userId");

-- Ninguém além do backend lê esta tabela (mesma regra do 2026_security_hardening.sql).
ALTER TABLE pdv."PasswordReset" ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON pdv."PasswordReset" FROM anon, authenticated;
