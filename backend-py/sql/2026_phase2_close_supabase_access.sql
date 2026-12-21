-- Aplicar no SQL Editor do Supabase DEPOIS que o backend Python e o novo app
-- estiverem no ar. O app deixou de usar o Realtime e a chave pública do Supabase.
-- Pode ser executado mais de uma vez.

BEGIN;

REVOKE ALL ON ALL TABLES IN SCHEMA pdv FROM anon, authenticated;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA pdv FROM anon, authenticated;
REVOKE USAGE ON SCHEMA pdv FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES IN SCHEMA pdv REVOKE ALL ON TABLES FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES IN SCHEMA pdv REVOKE ALL ON SEQUENCES FROM anon, authenticated;

-- Tira as tabelas do Realtime, que transmitia pedidos de todos os restaurantes.
DO $$
DECLARE
    t record;
BEGIN
    FOR t IN
        SELECT schemaname, tablename FROM pg_publication_tables
        WHERE pubname = 'supabase_realtime' AND schemaname = 'pdv'
    LOOP
        EXECUTE format('ALTER PUBLICATION supabase_realtime DROP TABLE %I.%I', t.schemaname, t.tablename);
    END LOOP;
END $$;

COMMIT;
