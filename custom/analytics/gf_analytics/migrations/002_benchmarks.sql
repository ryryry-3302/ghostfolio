-- Benchmarks and their cached market data.

CREATE TABLE IF NOT EXISTS analytics.benchmark (
  id                text PRIMARY KEY,               -- short id, e.g. 'swrd'
  name              text    NOT NULL,               -- e.g. 'MSCI World'
  symbol            text    NOT NULL,               -- provider symbol, e.g. 'SWRD.L'
  provider          text    NOT NULL DEFAULT 'yahoo',
  currency          char(3) NOT NULL,               -- trading-line currency
  withholding_tax   numeric(5, 4) NOT NULL DEFAULT 0, -- applied to distributions received
  accumulating      boolean NOT NULL DEFAULT false,
  description       text,
  sort_order        int     NOT NULL DEFAULT 0,
  enabled           boolean NOT NULL DEFAULT true
);

INSERT INTO analytics.benchmark (id, name, symbol, currency, withholding_tax, accumulating, description, sort_order) VALUES
  ('swrd', 'MSCI World',          'SWRD.L', 'USD', 0.00, true,  'SPDR MSCI World UCITS ETF (Acc), LSE USD line; Irish-domiciled, no distributions', 1),
  ('voo',  'S&P 500',             'VOO',    'USD', 0.30, false, 'Vanguard S&P 500 ETF; US-domiciled, 30% US withholding on dividends for SG residents', 2),
  ('qqq',  'Nasdaq-100',          'QQQ',    'USD', 0.30, false, 'Invesco QQQ Trust; US-domiciled, 30% withholding', 3),
  ('es3',  'Straits Times Index', 'ES3.SI', 'SGD', 0.00, false, 'SPDR STI ETF (SGX); SG distributions, no withholding', 4),
  ('vwra', 'FTSE All-World',      'VWRA.L', 'USD', 0.00, true,  'Vanguard FTSE All-World UCITS ETF (Acc), LSE USD line; Irish-domiciled', 5),
  ('vt',   'Vanguard Total World','VT',     'USD', 0.30, false, 'Vanguard Total World Stock ETF; US-domiciled, 30% withholding', 6)
ON CONFLICT (id) DO NOTHING;

-- Daily closes. close = provider close adjusted for splits only (NOT for dividends).
-- adj_close (provider's dividend-adjusted close) is stored for validation only and is never
-- combined with dividend events, to avoid double counting. Manual rows (provider 'manual')
-- override provider rows for the same symbol and date.
CREATE TABLE IF NOT EXISTS analytics.price_observation (
  provider      text          NOT NULL,
  symbol        text          NOT NULL,
  date          date          NOT NULL,
  close         numeric(20, 8) NOT NULL CHECK (close > 0),
  adj_close     numeric(20, 8),
  currency      char(3)       NOT NULL,
  retrieved_at  timestamptz   NOT NULL DEFAULT now(),
  note          text,
  PRIMARY KEY (provider, symbol, date)
);

CREATE TABLE IF NOT EXISTS analytics.dividend_event (
  provider      text          NOT NULL,
  symbol        text          NOT NULL,
  ex_date       date          NOT NULL,
  amount        numeric(20, 10) NOT NULL CHECK (amount >= 0),  -- gross, per share, trading currency
  currency      char(3)       NOT NULL,
  retrieved_at  timestamptz   NOT NULL DEFAULT now(),
  note          text,
  PRIMARY KEY (provider, symbol, ex_date)
);

CREATE TABLE IF NOT EXISTS analytics.split_event (
  provider      text          NOT NULL,
  symbol        text          NOT NULL,
  date          date          NOT NULL,
  ratio         numeric(20, 10) NOT NULL CHECK (ratio > 0),     -- new shares per old share
  retrieved_at  timestamptz   NOT NULL DEFAULT now(),
  PRIMARY KEY (provider, symbol, date)
);
