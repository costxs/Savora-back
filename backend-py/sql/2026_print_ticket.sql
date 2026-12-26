-- Guarda a comanda de cada pedido de impressão, para o computador imprimir depois
-- o que saiu enquanto ele estava desconectado. Rode ANTES de publicar o backend.
-- Pode rodar mais de uma vez.
ALTER TABLE pdv."PrintRequest" ADD COLUMN IF NOT EXISTS "ticket" TEXT;
