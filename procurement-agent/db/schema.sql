-- Procurement contact agent: Postgres schema (Neon). Idempotent: safe to re-run.

CREATE TABLE IF NOT EXISTS companies (
  id                TEXT PRIMARY KEY,               -- e.g. SA-001 from the outreach workbook
  name              TEXT NOT NULL,
  domain            TEXT NOT NULL,
  website           TEXT,
  country           TEXT,
  segment           TEXT,
  industry          TEXT,
  description       TEXT,
  fit               INTEGER,
  employees         INTEGER,
  status            TEXT NOT NULL DEFAULT 'new',    -- new | queued | running | done | no_contacts | failed | skipped
  contacts_found    INTEGER NOT NULL DEFAULT 0,
  agent_notes       TEXT,
  last_error        TEXT,
  last_enriched_at  TIMESTAMPTZ,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS companies_domain_idx ON companies (domain);
CREATE INDEX IF NOT EXISTS companies_status_idx ON companies (status);

CREATE TABLE IF NOT EXISTS contacts (
  id                     BIGSERIAL PRIMARY KEY,
  company_id             TEXT NOT NULL REFERENCES companies (id) ON DELETE CASCADE,
  full_name              TEXT,
  first_name             TEXT,
  last_name              TEXT,
  title                  TEXT,
  seniority              TEXT,
  department             TEXT,
  role_tier              SMALLINT,          -- 1 procurement, 2 technical/product, 3 owner/executive, 9 other
  role_reason            TEXT,
  email                  TEXT NOT NULL,
  email_source           TEXT NOT NULL,     -- apollo | prospeo | hunter | website
  source_url             TEXT,
  provider_person_id     TEXT,
  provider_email_status  TEXT,
  verification_status    TEXT NOT NULL DEFAULT 'not_checked',  -- valid | accept_all | unknown | invalid | webmail | disposable | not_checked
  verification_score     INTEGER,
  verified_at            TIMESTAMPTZ,
  linkedin_url           TEXT,
  email_allowed          BOOLEAN NOT NULL DEFAULT TRUE,        -- false where cold email needs prior consent (DE, CA)
  compliance_note        TEXT,
  lawful_basis           TEXT NOT NULL DEFAULT 'legitimate_interest',
  suppressed             BOOLEAN NOT NULL DEFAULT FALSE,
  job_id                 BIGINT,
  collected_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (company_id, email)
);
CREATE INDEX IF NOT EXISTS contacts_company_idx ON contacts (company_id);
CREATE INDEX IF NOT EXISTS contacts_updated_idx ON contacts (updated_at);

CREATE TABLE IF NOT EXISTS jobs (
  id               BIGSERIAL PRIMARY KEY,
  status           TEXT NOT NULL DEFAULT 'queued',   -- queued | running | done | failed | cancelled
  workflow_run_id  TEXT,
  created_by       TEXT NOT NULL,
  options          JSONB NOT NULL DEFAULT '{}'::jsonb,
  total            INTEGER NOT NULL DEFAULT 0,
  error            TEXT,
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  started_at       TIMESTAMPTZ,
  finished_at      TIMESTAMPTZ
);
-- At most one active job: two users pressing Start at the same moment can't both get one.
CREATE UNIQUE INDEX IF NOT EXISTS jobs_one_active_idx ON jobs ((true)) WHERE status IN ('queued', 'running');

CREATE TABLE IF NOT EXISTS job_items (
  job_id          BIGINT NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
  company_id      TEXT NOT NULL REFERENCES companies (id) ON DELETE CASCADE,
  status          TEXT NOT NULL DEFAULT 'pending',   -- pending | running | done | no_contacts | failed | skipped
  attempts        INTEGER NOT NULL DEFAULT 0,
  contacts_saved  INTEGER NOT NULL DEFAULT 0,
  credits_used    NUMERIC(10, 2) NOT NULL DEFAULT 0,
  input_tokens    INTEGER NOT NULL DEFAULT 0,
  output_tokens   INTEGER NOT NULL DEFAULT 0,
  summary         TEXT,
  error           TEXT,
  started_at      TIMESTAMPTZ,
  finished_at     TIMESTAMPTZ,
  PRIMARY KEY (job_id, company_id)
);
CREATE INDEX IF NOT EXISTS job_items_status_idx ON job_items (job_id, status);

-- Every paid provider call, so spend is auditable and capped per job.
CREATE TABLE IF NOT EXISTS credit_ledger (
  id          BIGSERIAL PRIMARY KEY,
  job_id      BIGINT,
  company_id  TEXT,
  provider    TEXT NOT NULL,
  operation   TEXT NOT NULL,
  credits     NUMERIC(10, 2) NOT NULL,
  cache_key   TEXT,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS credit_ledger_job_idx ON credit_ledger (job_id);

-- Provider responses reused for 90 days: retries and re-runs never pay twice.
CREATE TABLE IF NOT EXISTS provider_cache (
  cache_key   TEXT PRIMARY KEY,
  provider    TEXT NOT NULL,
  operation   TEXT NOT NULL,
  response    JSONB NOT NULL,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Permanent do-not-contact list (sha256 of lowercased email or domain). Never purged.
CREATE TABLE IF NOT EXISTS suppression (
  value_hash  TEXT PRIMARY KEY,
  kind        TEXT NOT NULL CHECK (kind IN ('email', 'domain')),
  reason      TEXT,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit_log (
  id          BIGSERIAL PRIMARY KEY,
  actor       TEXT NOT NULL,
  action      TEXT NOT NULL,
  details     JSONB,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
