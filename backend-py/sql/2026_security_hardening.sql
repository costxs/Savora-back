-- Aplicar no SQL Editor do Supabase ANTES de publicar o backend blindado.
-- Faça um backup primeiro. O script pode ser executado mais de uma vez.

BEGIN;

ALTER TABLE pdv."Expense" ADD COLUMN IF NOT EXISTS "restaurantId" INTEGER;
CREATE INDEX IF NOT EXISTS "Expense_restaurantId_idx" ON pdv."Expense" ("restaurantId");

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'Expense_restaurantId_fkey') THEN
        ALTER TABLE pdv."Expense"
            ADD CONSTRAINT "Expense_restaurantId_fkey"
            FOREIGN KEY ("restaurantId") REFERENCES pdv."Restaurant"(id)
            ON DELETE SET NULL ON UPDATE CASCADE;
    END IF;
END $$;

-- A chave pública do Supabase vai dentro do app. Ela não pode acessar estas tabelas.
REVOKE ALL ON
    pdv."User", pdv."Restaurant", pdv."Cashier", pdv."OrderItem", pdv."Product",
    pdv."Category", pdv."Kitchen", pdv."PaymentMethod", pdv."Expense", pdv."Shift", pdv."Table",
    pdv."CashierMovement", pdv."_prisma_migrations"
FROM anon, authenticated;

-- "Order" e "PrintRequest" mantêm só leitura porque o Realtime do app depende disso.
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON pdv."Order", pdv."PrintRequest" FROM anon, authenticated;

COMMIT;

-- Registros antigos sem restaurante deixam de aparecer. Confira quantos existem:
-- SELECT 'Order' AS tabela, count(*) FROM pdv."Order" WHERE "restaurantId" IS NULL
-- UNION ALL SELECT 'Cashier', count(*) FROM pdv."Cashier" WHERE "restaurantId" IS NULL
-- UNION ALL SELECT 'Product', count(*) FROM pdv."Product" WHERE "restaurantId" IS NULL
-- UNION ALL SELECT 'Category', count(*) FROM pdv."Category" WHERE "restaurantId" IS NULL
-- UNION ALL SELECT 'PaymentMethod', count(*) FROM pdv."PaymentMethod" WHERE "restaurantId" IS NULL
-- UNION ALL SELECT 'Shift', count(*) FROM pdv."Shift" WHERE "restaurantId" IS NULL
-- UNION ALL SELECT 'Expense', count(*) FROM pdv."Expense" WHERE "restaurantId" IS NULL;

-- Se todos pertencem a um único restaurante, troque 1 pelo id correto e execute:
-- UPDATE pdv."Order" SET "restaurantId" = 1 WHERE "restaurantId" IS NULL;
-- UPDATE pdv."Cashier" SET "restaurantId" = 1 WHERE "restaurantId" IS NULL;
-- UPDATE pdv."Product" SET "restaurantId" = 1 WHERE "restaurantId" IS NULL;
-- UPDATE pdv."Category" SET "restaurantId" = 1 WHERE "restaurantId" IS NULL;
-- UPDATE pdv."PaymentMethod" SET "restaurantId" = 1 WHERE "restaurantId" IS NULL;
-- UPDATE pdv."Shift" SET "restaurantId" = 1 WHERE "restaurantId" IS NULL;
-- UPDATE pdv."Expense" SET "restaurantId" = 1 WHERE "restaurantId" IS NULL;
