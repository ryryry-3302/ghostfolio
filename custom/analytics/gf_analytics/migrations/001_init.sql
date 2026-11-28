-- Analytics schema (owned by the gf_analytics role). Ghostfolio's own tables are read-only.

CREATE TABLE IF NOT EXISTS analytics.external_cash_flow (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id            text        NOT NULL,
  account_id         text,
  date               date        NOT NULL,
  amount             numeric(18, 4) NOT NULL CHECK (amount > 0),
  currency           char(3)     NOT NULL,
  kind               text        NOT NULL CHECK (kind IN ('DEPOSIT', 'WITHDRAWAL', 'TRANSFER_IN', 'TRANSFER_OUT')),
  transfer_group     uuid,
  date_is_estimated  boolean     NOT NULL DEFAULT false,
  source             text,
  note               text,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS external_cash_flow_user_date ON analytics.external_cash_flow (user_id, date);

-- Reference FX rates, stored as provider-native quotes (ECB: base EUR). Never overwritten by
-- refreshes once stored unless is_manual = false and the provider revises (upsert keeps history
-- of retrieval time only).
CREATE TABLE IF NOT EXISTS analytics.fx_observation (
  provider      text          NOT NULL,
  base          char(3)       NOT NULL,
  quote         char(3)       NOT NULL,
  date          date          NOT NULL,
  rate          numeric(20, 10) NOT NULL CHECK (rate > 0),
  retrieved_at  timestamptz   NOT NULL DEFAULT now(),
  is_manual     boolean       NOT NULL DEFAULT false,
  PRIMARY KEY (provider, base, quote, date)
);
