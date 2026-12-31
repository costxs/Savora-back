-- Sálvia 1.8: assinatura do restaurante, sangria/suprimento e desconto na mesa.
-- Rode no SQL Editor do Supabase ANTES de publicar o backend novo.
-- Pode rodar mais de uma vez: não muda prazos já criados nem descontos já dados.

BEGIN;

-- ------------------------------------------------------------ desconto na mesa
-- "total" continua sendo o valor a cobrar (já com o desconto abatido).
ALTER TABLE pdv."Order" ADD COLUMN IF NOT EXISTS "discount" DOUBLE PRECISION NOT NULL DEFAULT 0;
ALTER TABLE pdv."Order" ADD COLUMN IF NOT EXISTS "discountBy" VARCHAR(120);
ALTER TABLE pdv."Order" ADD COLUMN IF NOT EXISTS "discountReason" VARCHAR(140);

-- ------------------------------------------------------------ sangria e suprimento
CREATE TABLE IF NOT EXISTS pdv."CashMovement" (
  "id"           SERIAL PRIMARY KEY,
  "cashierId"    INTEGER NOT NULL REFERENCES pdv."Cashier"("id"),
  "restaurantId" INTEGER NOT NULL REFERENCES pdv."Restaurant"("id"),
  "type"         VARCHAR(12) NOT NULL CHECK ("type" IN ('SANGRIA', 'SUPRIMENTO')),
  "amount"       DOUBLE PRECISION NOT NULL CHECK ("amount" > 0),
  "reason"       VARCHAR(140),
  "userId"       INTEGER,
  "userName"     VARCHAR(120) NOT NULL,
  "createdAt"    TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS "CashMovement_cashierId_idx" ON pdv."CashMovement" ("cashierId");

-- ------------------------------------------------------------ assinatura
-- validUntil: último dia pago (ou grátis). Depois dele há 5 dias de carência.
CREATE TABLE IF NOT EXISTS pdv."Subscription" (
  "restaurantId" INTEGER PRIMARY KEY REFERENCES pdv."Restaurant"("id") ON DELETE CASCADE,
  "validUntil"   DATE NOT NULL,
  "customerId"   VARCHAR(60),
  "createdAt"    TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS pdv."SubscriptionPayment" (
  "id"           SERIAL PRIMARY KEY,
  "restaurantId" INTEGER NOT NULL REFERENCES pdv."Restaurant"("id") ON DELETE CASCADE,
  "externalId"   VARCHAR(80) UNIQUE,
  "value"        DOUBLE PRECISION NOT NULL,
  "status"       VARCHAR(12) NOT NULL DEFAULT 'PENDING',
  "method"       VARCHAR(30),
  "url"          VARCHAR(400),
  "createdAt"    TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
  "paidAt"       TIMESTAMP(3),
  "validUntil"   DATE
);
CREATE INDEX IF NOT EXISTS "SubscriptionPayment_restaurantId_idx" ON pdv."SubscriptionPayment" ("restaurantId");

-- Restaurantes que já usam o sistema ganham 30 dias a partir de hoje.
INSERT INTO pdv."Subscription" ("restaurantId", "validUntil")
SELECT "id", (now() AT TIME ZONE 'America/Sao_Paulo')::date + 30 FROM pdv."Restaurant"
ON CONFLICT ("restaurantId") DO NOTHING;

-- Liberação manual (pagou em dinheiro, cortesia, etc.). Ex.: SELECT pdv.liberar_restaurante('meu_bar', 30);
CREATE OR REPLACE FUNCTION pdv.liberar_restaurante(arroba TEXT, dias INTEGER) RETURNS DATE
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
  rid  INTEGER;
  hoje DATE := (now() AT TIME ZONE 'America/Sao_Paulo')::date;
  novo DATE;
BEGIN
  SELECT "id" INTO rid FROM pdv."Restaurant" WHERE "slug" = lower(trim(LEADING '@' FROM arroba));
  IF rid IS NULL THEN RAISE EXCEPTION 'Restaurante @% não encontrado', arroba; END IF;
  INSERT INTO pdv."Subscription" AS s ("restaurantId", "validUntil") VALUES (rid, hoje + dias)
  ON CONFLICT ("restaurantId") DO UPDATE SET "validUntil" = GREATEST(s."validUntil", hoje) + dias
  RETURNING s."validUntil" INTO novo;
  RETURN novo;
END $$;

-- Ninguém além do backend lê estas tabelas.
ALTER TABLE pdv."CashMovement" ENABLE ROW LEVEL SECURITY;
ALTER TABLE pdv."Subscription" ENABLE ROW LEVEL SECURITY;
ALTER TABLE pdv."SubscriptionPayment" ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON pdv."CashMovement", pdv."Subscription", pdv."SubscriptionPayment" FROM anon, authenticated;
REVOKE EXECUTE ON FUNCTION pdv.liberar_restaurante(TEXT, INTEGER) FROM PUBLIC, anon, authenticated;

COMMIT;

-- Confira: deve listar todos os restaurantes com o último dia de acesso.
SELECT r."slug", s."validUntil" FROM pdv."Subscription" s JOIN pdv."Restaurant" r ON r."id" = s."restaurantId" ORDER BY 1;
