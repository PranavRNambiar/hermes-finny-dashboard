-- Finny on WhatsApp: remember which WhatsApp message announced which transaction,
-- so replying to it ("split with Raj", "coffee", "skip") works like it does on Telegram.
-- Run once in the Supabase SQL Editor. Without it, WhatsApp still works; only reply-to-a-transaction doesn't.
CREATE TABLE IF NOT EXISTS whatsapp_messages (
  wamid           TEXT PRIMARY KEY,                       -- WhatsApp message id (wamid.…)
  transaction_id  TEXT NOT NULL REFERENCES transactions(id),
  created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_whatsapp_messages_txn ON whatsapp_messages(transaction_id);

ALTER TABLE whatsapp_messages ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE whatsapp_messages FROM anon, authenticated;
SELECT 'whatsapp_messages ready' AS status;
